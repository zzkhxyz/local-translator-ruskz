import io
from contextlib import closing
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Semaphore
from typing import Annotated, Literal
from zipfile import ZipFile

from docx import Document
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response
from PIL import Image, ImageOps, UnidentifiedImageError
from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError
import pypdfium2 as pdfium

import page_tools

app = FastAPI(title="Portal PDF Converter", version="1.0.0")
job_slot = Semaphore(1)
max_upload = 25 * 1024 * 1024
max_output = 64 * 1024 * 1024
max_pages = 40
Image.MAX_IMAGE_PIXELS = 12_000_000
office_formats = {".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp"}
image_formats = {"JPEG", "PNG", "WEBP"}
mime_types = {
    "pdf": "application/pdf",
    "txt": "text/plain",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "png": "image/png",
    "jpg": "image/jpeg",
    "zip": "application/zip",
}


@app.get("/health")
def health():
    return {"status": "ok", "office_available": bool(office_command())}


@app.get("/", include_in_schema=False)
def interface():
    return FileResponse(Path(__file__).with_name("converter.html"), media_type="text/html")


def office_command():
    configured = os.environ.get("SOFFICE")
    if configured:
        return shutil.which(configured)
    command = shutil.which("soffice.com") or shutil.which("soffice")
    if command or os.name != "nt":
        return command
    for key in ("ProgramFiles", "ProgramFiles(x86)"):
        if folder := os.environ.get(key):
            candidate = Path(folder) / "LibreOffice" / "program" / "soffice.com"
            if candidate.is_file():
                return str(candidate)
    return None


def output(data, extension):
    if len(data) > max_output:
        raise HTTPException(413, "Result exceeds 64 MiB.")
    return Response(
        data,
        media_type=mime_types[extension],
        headers={"Content-Disposition": f'attachment; filename="result.{extension}"'},
    )


def read_uploads(files):
    if len(files) > 20:
        raise HTTPException(413, "Upload at most 20 files.")
    remaining = max_upload
    uploads = []
    for file in files:
        data = file.file.read(remaining + 1)
        remaining -= len(data)
        if remaining < 0:
            raise HTTPException(413, "Uploads exceed 25 MiB in total.")
        if not data:
            raise HTTPException(400, "Empty upload.")
        uploads.append((Path(file.filename or "").suffix.lower(), data))
    return uploads


def checked_pdf(data):
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        raise HTTPException(422, "Password-protected PDFs are unsupported.")
    if not 1 <= len(reader.pages) <= max_pages:
        raise HTTPException(422, "PDF must have 1–40 pages.")
    return reader


def images_to_pdf(uploads):
    pages = []
    total_pixels = 0
    try:
        for _, data in uploads:
            with Image.open(io.BytesIO(data)) as source:
                if source.format not in image_formats or getattr(source, "n_frames", 1) != 1:
                    raise HTTPException(415, "Use single-frame JPEG, PNG or WebP images.")
                total_pixels += source.width * source.height
                if source.width * source.height > Image.MAX_IMAGE_PIXELS or total_pixels > 20_000_000:
                    raise HTTPException(413, "Image pixel limit exceeded.")
                with ImageOps.exif_transpose(source).convert("RGBA") as rgba:
                    page = Image.new("RGB", rgba.size, "white")
                    page.paste(rgba, mask=rgba.getchannel("A"))
                    pages.append(page)
        result = io.BytesIO()
        pages[0].save(result, "PDF", save_all=True, append_images=pages[1:], resolution=144)
        return output(result.getvalue(), "pdf")
    finally:
        for page in pages:
            page.close()


def office_to_pdf(extension, data):
    command = office_command()
    if not command:
        raise HTTPException(503, "LibreOffice is unavailable.")
    with TemporaryDirectory() as directory:
        folder = Path(directory)
        source = folder / f"input{extension}"
        source.write_bytes(data)
        try:
            process = subprocess.run(
                [
                    command, f"-env:UserInstallation={(folder / 'profile').as_uri()}",
                    "--headless", "--convert-to", "pdf", "--outdir", str(folder), str(source),
                ],
                capture_output=True,
                timeout=60,
            )
        except subprocess.TimeoutExpired as error:
            raise HTTPException(504, "Office conversion timed out.") from error
        result = folder / "input.pdf"
        if process.returncode or not result.is_file():
            raise HTTPException(422, "LibreOffice could not convert this document.")
        if result.stat().st_size > max_output:
            raise HTTPException(413, "Result exceeds 64 MiB.")
        data = result.read_bytes()
        checked_pdf(data)
        return output(data, "pdf")


def render_pdf(data, target, dpi):
    result = io.BytesIO()
    with pdfium.PdfDocument(data) as document:
        with ZipFile(result, "w") as archive:
            total = 0
            for index in range(len(document)):
                with closing(document[index]) as page:
                    width, height = page.get_size()
                    scale = dpi / 72
                    if min(width, height) <= 0 or width * height * scale**2 > 12_000_000:
                        raise HTTPException(422, "Page too large at this DPI. Lower the DPI.")
                    bitmap = page.render(scale=scale)
                    try:
                        with bitmap.to_pil() as image:
                            encoded = io.BytesIO()
                            if target == "jpg":
                                with image.convert("RGB") as rgb:
                                    rgb.save(encoded, format="JPEG", quality=85)
                            else:
                                image.save(encoded, format="PNG")
                    finally:
                        bitmap.close()
                total += encoded.tell()
                if total > max_output:
                    raise HTTPException(413, "Result exceeds 64 MiB. Lower the DPI.")
                archive.writestr(f"page-{index + 1:03}.{target}", encoded.getvalue())
    return output(result.getvalue(), "zip")


def extract_text(reader, target):
    texts = [page.extract_text().strip() for page in reader.pages]
    if not any(texts):
        raise HTTPException(422, "No text layer found. Scans require OCR.")
    if target == "txt":
        return output("\n\n".join(texts).encode(), "txt")
    document = Document()
    for index, text in enumerate(texts):
        if index:
            document.add_page_break()
        for line in text.splitlines():
            document.add_paragraph(line)
    result = io.BytesIO()
    document.save(result)
    return output(result.getvalue(), "docx")


@app.post("/v1/convert")
def convert(
    files: Annotated[list[UploadFile], File()],
    target: Annotated[Literal["pdf", "png", "jpg", "txt", "docx"], Form()],
    dpi: Annotated[int, Form(ge=72, le=200)] = 144,
):
    if not job_slot.acquire(blocking=False):
        raise HTTPException(429, "Converter is busy. Try again shortly.")
    try:
        uploads = read_uploads(files)
        extension, data = uploads[0]
        if target == "pdf":
            if extension in office_formats and len(uploads) == 1:
                return office_to_pdf(extension, data)
            return images_to_pdf(uploads)
        if len(uploads) != 1 or not data.startswith(b"%PDF-"):
            raise HTTPException(415, "Upload one PDF for this conversion.")
        reader = checked_pdf(data)
        if target in {"png", "jpg"}:
            return render_pdf(data, target, dpi)
        return extract_text(reader, target)
    except (UnidentifiedImageError, PdfReadError, Image.DecompressionBombError, pdfium.PdfiumError) as error:
        raise HTTPException(422, "Invalid or unsupported input file.") from error
    finally:
        job_slot.release()


@app.post("/v1/pages")
def edit_pages(
    files: Annotated[list[UploadFile], File()],
    operation: Annotated[Literal[page_tools.OPERATIONS], Form()],
    pages: Annotated[str, Form(max_length=1000)] = "",
    angle: Annotated[int, Form()] = 90,
    text: Annotated[str, Form(max_length=60)] = "",
    password: Annotated[str, Form(max_length=128)] = "",
):
    if not job_slot.acquire(blocking=False):
        raise HTTPException(429, "Converter is busy. Try again shortly.")
    try:
        data = [content for _, content in read_uploads(files)]
        return output(*page_tools.run(operation, data, pages=pages, angle=angle, text=text, password=password))
    except (PdfReadError, ValueError) as error:
        raise HTTPException(422, "Не удалось прочитать PDF.") from error
    finally:
        job_slot.release()


@app.post("/v1/compress")
def compress(file: Annotated[UploadFile, File()]):
    if not job_slot.acquire(blocking=False):
        raise HTTPException(429, "Converter is busy. Try again shortly.")
    try:
        _, data = read_uploads([file])[0]
        if not data.startswith(b"%PDF-"):
            raise HTTPException(415, "Upload one PDF.")
        writer = PdfWriter(clone_from=checked_pdf(data))
        for page in writer.pages:
            page.compress_content_streams()
        writer.compress_identical_objects()
        result = io.BytesIO()
        writer.write(result)
        compressed = result.getvalue()
        return output(min((data, compressed), key=len), "pdf")
    except PdfReadError as error:
        raise HTTPException(422, "Invalid or unsupported PDF.") from error
    finally:
        job_slot.release()
