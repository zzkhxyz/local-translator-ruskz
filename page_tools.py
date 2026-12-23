"""Операции со страницами PDF: объединение, разделение, водяной знак, пароль и т.п."""
import io
import os
from pathlib import Path
from zipfile import ZipFile

from fastapi import HTTPException
from pypdf import PdfReader, PdfWriter
from reportlab.lib.colors import Color
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

MAX_TOTAL_PAGES = 200
OPERATIONS = ("merge", "split", "extract", "delete", "reorder", "rotate",
              "watermark", "numbers", "protect", "unlock")


def fail(detail, status=422):
    raise HTTPException(status, detail)


def open_pdf(data, password="", max_pages=40):
    """Открытый (при необходимости расшифрованный) PdfReader."""
    if not data.startswith(b"%PDF-"):
        fail("Нужен файл PDF.", 415)
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(password):
        fail("PDF защищён паролем: сначала снимите защиту." if not password else "Неверный пароль PDF.")
    if not 1 <= len(reader.pages) <= max_pages:
        fail(f"В PDF должно быть от 1 до {max_pages} страниц.")
    return reader


def parse_ranges(text, total):
    """«1-3, 5» -> [[1, 2, 3], [5]]. Нумерация с единицы, порядок сохраняется."""
    groups = []
    for part in text.replace(" ", "").split(","):
        if not part:
            continue
        first, dash, last = part.partition("-")
        try:
            start = int(first)
            end = int(last) if dash else start
        except ValueError:
            fail(f"Не понимаю диапазон «{part}». Пример: 1-3, 5")
        if not (1 <= start <= total and 1 <= end <= total):
            fail(f"Страница вне диапазона: в документе {total} стр.")
        step = 1 if end >= start else -1
        groups.append(list(range(start, end + step, step)))
    if not groups:
        fail("Укажите номера страниц, например: 1-3, 5")
    return groups


def save(writer):
    result = io.BytesIO()
    writer.write(result)
    return result.getvalue()


def pick(reader, numbers):
    # Ссылка на выброшенную страницу тянет её в результат вместе с текстом,
    # поэтому в отдельной копии такие объекты сначала очищаются.
    source = PdfReader(io.BytesIO(reader.stream.getvalue()))
    if source.is_encrypted:
        source.decrypt("")
    keep = set(numbers)
    for index, page in enumerate(source.pages, 1):
        if index not in keep:
            page.indirect_reference.get_object().clear()
    writer = PdfWriter()
    for number in numbers:
        writer.add_page(source.pages[number - 1])
    return save(writer)


def font_name():
    name = "TilSans"
    if name not in pdfmetrics.getRegisteredFontNames():
        folders = [os.environ.get("TRANSLATOR_FONTS"), Path(__file__).with_name("fonts"),
                   "/usr/share/fonts/truetype/dejavu", "C:/Windows/Fonts"]
        for folder in filter(None, folders):
            for file in ("DejaVuSans.ttf", "arial.ttf"):
                path = Path(folder) / file
                if path.is_file():
                    pdfmetrics.registerFont(TTFont(name, str(path)))
                    return name
        fail("Не найден шрифт с кириллицей.", 503)
    return name


def stamp(reader, draw):
    """Накладывает на каждую страницу слой, нарисованный draw(canvas, ширина, высота, номер)."""
    writer = PdfWriter(clone_from=reader)
    for index, page in enumerate(writer.pages, 1):
        page.transfer_rotation_to_content()  # иначе слой лёг бы боком на повёрнутой странице
        box = page.mediabox
        width, height = float(box.width), float(box.height)
        layer = io.BytesIO()
        canvas = Canvas(layer, pagesize=(float(box.right), float(box.top)))
        canvas.translate(float(box.left), float(box.bottom))
        draw(canvas, width, height, index)
        canvas.save()
        page.merge_page(PdfReader(layer).pages[0])
    return save(writer)


def run(operation, files, *, pages="", angle=90, text="", password=""):
    """files: список байтов PDF. Возвращает (данные, расширение)."""
    if operation == "merge":
        if len(files) < 2:
            fail("Выберите минимум два PDF.")
        writer = PdfWriter()
        for data in files:
            for page in open_pdf(data).pages:
                writer.add_page(page)
        if len(writer.pages) > MAX_TOTAL_PAGES:
            fail(f"Всего не более {MAX_TOTAL_PAGES} страниц.", 413)
        return save(writer), "pdf"

    if len(files) != 1:
        fail("Выберите один PDF.")
    if operation == "unlock":
        if not password:
            fail("Введите пароль PDF.")
        reader = open_pdf(files[0], password)
        if not reader.is_encrypted:
            fail("Этот PDF не защищён паролем.")
        return save(PdfWriter(clone_from=reader)), "pdf"

    reader = open_pdf(files[0])
    total = len(reader.pages)
    if operation == "protect":
        if len(password) < 4:
            fail("Пароль должен быть не короче 4 знаков.")
        writer = PdfWriter(clone_from=reader)
        writer.encrypt(password, algorithm="AES-256")
        return save(writer), "pdf"
    if operation == "split":
        groups = parse_ranges(pages, total) if pages.strip() else [[n] for n in range(1, total + 1)]
        result = io.BytesIO()
        with ZipFile(result, "w") as archive:
            for index, group in enumerate(groups, 1):
                archive.writestr(f"part-{index:03}.pdf", pick(reader, group))
                if result.tell() > 64 * 1024 * 1024:
                    fail("Результат больше 64 МиБ.", 413)
        return result.getvalue(), "zip"
    if operation in {"extract", "delete", "reorder", "rotate"}:
        if operation == "rotate" and not pages.strip():
            selected = list(range(1, total + 1))
        else:
            selected = [n for group in parse_ranges(pages, total) for n in group]
        if operation == "rotate":
            if angle not in (90, 180, 270):
                fail("Угол: 90, 180 или 270.")
            writer = PdfWriter(clone_from=reader)
            for number in set(selected):
                writer.pages[number - 1].rotate(angle)
            return save(writer), "pdf"
        if operation == "delete":
            selected = [n for n in range(1, total + 1) if n not in set(selected)]
            if not selected:
                fail("Нельзя удалить все страницы.")
        elif operation == "reorder" and sorted(selected) != list(range(1, total + 1)):
            fail(f"Перечислите все {total} стр. в новом порядке, каждую один раз.")
        elif len(selected) > MAX_TOTAL_PAGES:
            fail(f"Не более {MAX_TOTAL_PAGES} страниц.", 413)
        return pick(reader, selected), "pdf"

    font = font_name()
    if operation == "watermark":
        mark = text.strip()
        if not 1 <= len(mark) <= 60:
            fail("Текст водяного знака: от 1 до 60 знаков.")

        def draw(canvas, width, height, _):
            diagonal = (width**2 + height**2) ** .5
            size = min(96, diagonal * .7 / max(pdfmetrics.stringWidth(mark, font, 1), 1))
            canvas.setFont(font, size)
            canvas.setFillColor(Color(.08, .13, .24, alpha=.18))
            canvas.translate(width / 2, height / 2)
            canvas.rotate(45)
            canvas.drawCentredString(0, -size / 3, mark)

        return stamp(reader, draw), "pdf"
    if operation == "numbers":
        def draw(canvas, width, height, number):
            canvas.setFont(font, 10)
            canvas.drawCentredString(width / 2, 20, f"{number} / {total}")

        return stamp(reader, draw), "pdf"
    fail("Неизвестная операция.")
