"""Веб-обёртка над anonymizer/ (обезличивание юридических документов).

У анонимизатора своё окружение: зависимости Presidio конфликтуют с переводчиком,
поэтому он запускается подпроцессом через свой CLI. Документы и пароли не хранятся.
"""
import io
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Semaphore
from typing import Annotated
from urllib.parse import quote, urlsplit
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response

ROOT = Path(__file__).with_name("anonymizer")
MAX_FILE = 10 * 1024 * 1024
MAX_UNPACKED = 50 * 1024 * 1024
FORMATS = {".docx", ".txt", ".md"}
router = APIRouter()
slot = Semaphore(1)


def python_path():
    configured = os.environ.get("ANONYMIZER_PYTHON")
    candidate = Path(configured) if configured else ROOT / ".venv" / (
        "Scripts/python.exe" if os.name == "nt" else "bin/python")
    return candidate if candidate.is_file() and (ROOT / "src" / "cli.py").is_file() else None


def same_origin(request):
    """Чужая страница в браузере не должна управлять локальным сервисом."""
    origin = request.headers.get("origin")
    if origin and urlsplit(origin).netloc != request.headers.get("host"):
        raise HTTPException(403, "Запрос с другого сайта отклонён.")


def read(upload, limit=MAX_FILE):
    data = upload.file.read(limit + 1)
    if not data:
        raise HTTPException(422, "Файл пуст.")
    if len(data) > limit:
        raise HTTPException(413, "Файл больше 10 МиБ.")
    return data


def document(upload):
    extension = Path(upload.filename or "").suffix.lower()
    if extension not in FORMATS:
        raise HTTPException(415, "Нужен файл DOCX, TXT или MD.")
    data = read(upload)
    if extension == ".docx":
        try:
            with ZipFile(io.BytesIO(data)) as archive:
                if sum(item.file_size for item in archive.infolist()) > MAX_UNPACKED:
                    raise HTTPException(413, "Документ слишком велик после распаковки.")
        except BadZipFile as error:
            raise HTTPException(422, "Файл повреждён или это не DOCX.") from error
    return extension, data


def run_cli(arguments, password):
    python = python_path()
    if not python:
        raise HTTPException(503, "Анонимизатор не установлен. См. anonymizer/README.md.")
    if not slot.acquire(blocking=False):
        raise HTTPException(429, "Выполняется другое обезличивание. Попробуйте чуть позже.")
    try:
        process = subprocess.run(
            [str(python), "-B", "-m", "src.cli", *arguments], cwd=ROOT, capture_output=True,
            timeout=120, env={**os.environ, "LEGAL_ANON_PASSWORD": password, "PYTHONUTF8": "1"},
            encoding="utf-8", errors="replace",
        )
    except subprocess.TimeoutExpired as error:
        raise HTTPException(504, "Обработка заняла слишком много времени.") from error
    finally:
        slot.release()
    if process.returncode:
        lines = [line for line in process.stderr.splitlines() if line.startswith("Ошибка:")]
        raise HTTPException(422, lines[-1].removeprefix("Ошибка:").strip() if lines else
                            "Не удалось обработать документ.")
    return process.stdout.splitlines()


def attachment(data, name, media, notes=()):
    headers = {"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"}
    if notes:
        headers["X-Notes"] = quote("\n".join(notes))
    return Response(data, media_type=media, headers=headers)


@router.get("/anonymize/", include_in_schema=False)
def page():
    return FileResponse(Path(__file__).with_name("anonymize.html"), media_type="text/html")


@router.get("/anonymize/health")
def health():
    return {"available": bool(python_path())}


@router.post("/anonymize/v1/mask")
def mask(request: Request, file: Annotated[UploadFile, File()], password: Annotated[str, Form()],
         terms: Annotated[str, Form(max_length=20_000)] = ""):
    same_origin(request)
    if len(password) < 8:
        raise HTTPException(422, "Пароль vault должен быть не короче 8 знаков.")
    extension, data = document(file)
    with TemporaryDirectory() as directory:
        folder = Path(directory)
        source, masked, vault = folder / f"in{extension}", folder / f"out{extension}", folder / "map.vault"
        source.write_bytes(data)
        arguments = ["mask", str(source), "-o", str(masked), "--vault", str(vault)]
        if terms.strip():
            (folder / "terms.txt").write_text(terms, encoding="utf-8")
            arguments += ["--dict", str(folder / "terms.txt")]
        output = run_cli(arguments, password)
        result = io.BytesIO()
        with ZipFile(result, "w", ZIP_DEFLATED) as archive:
            archive.write(masked, f"document.masked{extension}")
            archive.write(vault, "document.vault")
    notes = [line for line in output if line.startswith(("Уникальных", "ВНИМАНИЕ"))]
    return attachment(result.getvalue(), "masked.zip", "application/zip", notes)


@router.post("/anonymize/v1/unmask")
def unmask(request: Request, file: Annotated[UploadFile, File()], vault: Annotated[UploadFile, File()],
           password: Annotated[str, Form()], restore_meta: Annotated[bool, Form()] = False):
    same_origin(request)
    if not password:
        raise HTTPException(422, "Введите пароль vault.")
    extension, data = document(file)
    if restore_meta and extension != ".docx":
        raise HTTPException(422, "Авторов и ссылки можно вернуть только в DOCX.")
    keys = read(vault)
    with TemporaryDirectory() as directory:
        folder = Path(directory)
        source, restored, store = folder / f"in{extension}", folder / f"out{extension}", folder / "map.vault"
        source.write_bytes(data)
        store.write_bytes(keys)
        arguments = ["unmask", str(source), "--vault", str(store), "-o", str(restored)]
        if restore_meta:
            arguments.append("--restore-meta")
        output = run_cli(arguments, password)
        result = restored.read_bytes()
    notes = [line for line in output if line.startswith(("Маркеров", "ВНИМАНИЕ"))]
    return attachment(result, f"document.restored{extension}", "application/octet-stream", notes)
