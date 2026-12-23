from pathlib import Path
import os
import re
from typing import Annotated, Literal
from threading import Lock, Thread
from time import monotonic, perf_counter
from uuid import uuid4

from fastapi import FastAPI, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

import anonymizer_service
import pdf_converter
from translation import available_modes, default_mode, translation_mode, load_engine, missing_legal_terms, model_path, protected_fields, translate_paragraphs

app = FastAPI(title="Russian–Kazakh Translator")
job = Lock()
last_activity = monotonic()
documents = {}
docx_media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


class TranslationRequest(BaseModel):
    mode: Literal["fast", "strict"] | None = None
    text: str = Field(min_length=1, max_length=60_000)


@app.middleware("http")
async def track_activity(request, call_next):
    global last_activity
    if request.url.path == "/health" and request.query_params.get("activate") != "1":
        return await call_next(request)
    last_activity = monotonic()
    try:
        return await call_next(request)
    finally:
        last_activity = monotonic()


@app.get("/", include_in_schema=False)
def home():
    return FileResponse(Path(__file__).with_name("index.html"), media_type="text/html")


@app.get("/ui.css", include_in_schema=False)
def styles():
    return FileResponse(Path(__file__).with_name("ui.css"), media_type="text/css")


@app.get("/health")
def health():
    ct2 = os.environ.get("TRANSLATOR_CT2_MODEL")
    present = (Path(ct2) / "model.bin").is_file() if ct2 else (model_path / "model.safetensors").is_file()
    return {"service": "local-translator-ruskz",
            "model_files_present": present, "backend": "ctranslate2" if ct2 else "pytorch",
            "modes": available_modes(), "default_mode": default_mode(),
            "model_loaded": bool(load_engine.cache_info().currsize)}


@app.post("/v1/translate")
def translate(request: TranslationRequest):
    if not request.text.strip():
        raise HTTPException(422, "Введите текст для перевода.")
    if not job.acquire(blocking=False):
        raise HTTPException(429, "Выполняется другой перевод. Попробуйте чуть позже.")
    started = perf_counter()
    try:
        parts = re.split(r"(\r\n|\n|\r)", request.text)
        reviews = {}
        with translation_mode(request.mode) as selected:
            result = translate_paragraphs(parts, sentencewise=True, review=reviews)
        return {"mode": selected, "translation": "".join(result),
                "check_numbers": any(changed for changed, _ in reviews.values())
                or any(protected_fields(a) != protected_fields(b) for a, b in zip(parts, result)),
                "review_lines": [index for index, (source, translated) in enumerate(
                    zip(parts[::2], result[::2], strict=True), 1)
                    if (index - 1) * 2 in reviews or protected_fields(source) != protected_fields(translated)
                    or missing_legal_terms(source, translated)],
                "elapsed_ms": round((perf_counter() - started) * 1000)}
    finally:
        job.release()


def process_document(record, extension, data, layout):
    global last_activity
    started = perf_counter()
    try:
        def progress(done, total):
            record.update(completed=done, total=total)

        with translation_mode(record.get("mode")):
            if layout == "fixed":
                from fixed_pdf import translate_fixed_pdf

                output, layout_warnings, shrunk = translate_fixed_pdf(data, progress)
                warnings, skipped, terminology_warnings = [], 0, []
                record.update(format="pdf", layout_warnings=layout_warnings, shrunk_blocks=shrunk)
            else:
                from document_translation import translate_document

                output, warnings, skipped, terminology_warnings = translate_document(extension, data, progress)
                record.update(format="docx")
        record.update(result=output, numeric_warnings=warnings, skipped=skipped,
                      terminology_warnings=terminology_warnings,
                      status="done", elapsed_ms=round((perf_counter() - started) * 1000))
    except HTTPException as error:
        record.update(status="error", detail=error.detail)
    except Exception:
        import logging
        logging.getLogger(__name__).exception("Document translation failed")
        record.update(status="error", detail="Не удалось обработать документ.")
    finally:
        last_activity = record["finished_at"] = monotonic()
        job.release()


@app.post("/v1/documents", status_code=202)
def submit_document(file: UploadFile, layout: Annotated[Literal["editable", "fixed"], Form()] = "editable",
                    mode: Annotated[Literal["fast", "strict"] | None, Form()] = None):
    from document_translation import MAX_FILE

    extension = Path(file.filename or "").suffix.lower()
    if extension not in {".docx", ".pdf"}:
        raise HTTPException(415, "Выберите DOCX или PDF.")
    if layout == "fixed" and extension != ".pdf":
        raise HTTPException(415, "Фиксированное расположение доступно для PDF.")
    if not job.acquire(blocking=False):
        raise HTTPException(429, "Выполняется другой перевод. Попробуйте чуть позже.")
    try:
        data = file.file.read(MAX_FILE + 1)
        if not data:
            raise HTTPException(422, "Файл пуст.")
        if len(data) > MAX_FILE:
            raise HTTPException(413, "Загрузите файл размером до 10 МиБ.")
        for key in list(documents):
            if monotonic() - documents[key].get("finished_at", 0) > 600:
                del documents[key]
        while len(documents) >= 3:
            del documents[next(iter(documents))]
        key = uuid4().hex
        with translation_mode(mode) as selected:
            record = {"mode": selected, "status": "running", "completed": 0, "total": 0}
        documents[key] = record
        Thread(target=process_document, args=(record, extension, data, layout), daemon=True).start()
    except Exception:
        job.release()
        raise
    return {"id": key}


def get_document(key):
    record = documents.get(key)
    if record is None or monotonic() - record.get("finished_at", monotonic()) > 600:
        raise HTTPException(404, "Задание не найдено или срок хранения истёк.")
    return record


@app.get("/v1/documents/{key}")
def document_status(key: str):
    return {name: value for name, value in get_document(key).copy().items()
            if name not in {"result", "finished_at"}}


@app.get("/v1/documents/{key}/download")
def download_document(key: str):
    record = get_document(key)
    if record["status"] != "done":
        raise HTTPException(409, "Готового перевода пока нет.")
    if record["format"] == "pdf":
        return Response(record["result"], media_type="application/pdf",
                        headers={"Content-Disposition": 'attachment; filename="translation-kk-layout.pdf"'})
    return Response(record["result"], media_type=docx_media_type,
                    headers={"Content-Disposition": 'attachment; filename="translation-kk-draft.docx"'})


pdf_converter.job_slot = job
app.include_router(anonymizer_service.router)
app.mount("/pdf", pdf_converter.app, name="pdf")
