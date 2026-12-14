"""Recompose searchable PDF text inside its original layout coordinates."""

from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
import os
from pathlib import Path
import re

import pdfplumber
from fastapi import HTTPException
from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from document_translation import MAX_CHARACTERS, MAX_PAGES, fixed_form_text, list_item, party_spellings
from translation import number_pattern, protected_fields, translate_paragraphs


@dataclass
class Block:
    text: str
    left: float
    right: float
    font: str
    size: float
    color: tuple
    baselines: list[float]
    mixed: bool


def source_blocks(page):
    blocks = []
    for box in sorted(page.objects.get("textlinehorizontal", []), key=lambda item: (-item["y0"], item["x0"])):
        text = box["text"].strip()
        if not text:
            continue
        chars = [c for c in page.chars if c["text"].strip()
                 and box["x0"] - .1 <= (c["x0"] + c["x1"]) / 2 <= box["x1"] + .1
                 and box["y0"] - .1 <= (c["y0"] + c["y1"]) / 2 <= box["y1"] + .1]
        if not chars:
            raise HTTPException(422, "Не удалось сопоставить текст с координатами PDF.")
        styles = Counter((c["fontname"], round(c["size"], 2), tuple(c["non_stroking_color"] or (0,))) for c in chars)
        font, size, color = styles.most_common(1)[0][0]
        baseline = Counter(round(c["matrix"][5], 2) for c in chars).most_common(1)[0][0]
        current = Block(text, box["x0"], box["x1"], font, size, color, [baseline], len(styles) > 1)
        previous = blocks[-1] if blocks else None
        if (previous and abs(previous.left - current.left) < 1.5
                and (previous.font, previous.size, previous.color) == (font, size, color)
                and 0 < previous.baselines[-1] - baseline < size * 1.65
                and previous.right - previous.left > page.width * .4
                and not previous.text.endswith((".", "!", "?", ":"))
                and not list_item.match(text) and fixed_form_text(text) is None):
            previous.text += " " + text
            previous.right = max(previous.right, current.right)
            previous.baselines.append(baseline)
            previous.mixed |= current.mixed
        else:
            blocks.append(current)
    return blocks


FONT_GROUPS = {
    "dejavusans": ("DejaVuSans", ("", "-Bold", "-Oblique", "-BoldOblique")),
    "dejavuserif": ("DejaVuSerif", ("", "-Bold", "-Italic", "-BoldItalic")),
    "liberationsans": ("LiberationSans", ("-Regular", "-Bold", "-Italic", "-BoldItalic")),
    "liberationserif": ("LiberationSerif", ("-Regular", "-Bold", "-Italic", "-BoldItalic")),
    "arial": ("arial", ("", "bd", "i", "bi")),
    "times": ("times", ("", "bd", "i", "bi")),
    "calibri": ("calibri", ("", "b", "i", "z")),
    "courier": ("cour", ("", "bd", "i", "bi")),
}


@lru_cache(maxsize=1)
def font_paths():
    folders = [Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts",
               Path("/usr/share/fonts/truetype")]
    if configured := os.environ.get("TRANSLATOR_FONTS"):
        folders.insert(0, Path(configured))
    paths = {}
    for folder in folders:
        for path in folder.rglob("*.ttf"):
            paths.setdefault(path.stem.lower(), path)
    return paths


@lru_cache(maxsize=128)
def choose_font(name):
    key = name.lower().split("+")[-1]
    style = ("bold" in key) + 2 * any(word in key for word in ("italic", "oblique"))
    family = next((group for group in FONT_GROUPS if key.startswith(group)), None)
    serif = "serif" in key or "times" in key
    sans_fallbacks = ("arial", "liberationsans", "dejavusans")
    serif_fallbacks = ("times", "liberationserif", "dejavuserif")
    for group in [family, *(serif_fallbacks if serif else sans_fallbacks)]:
        if group is None:
            continue
        stem, variants = FONT_GROUPS[group]
        key = (stem + variants[style]).lower()
        if path := font_paths().get(key):
            font = "Layout-" + key
            if font not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont(font, str(path)))
            return font, group != family
    raise HTTPException(503, "Не найдены шрифты с поддержкой кириллицы для фиксированного PDF.")


def fit_text(text, font, size, width, line_count):
    text = number_pattern.sub(lambda match: match[0].replace(" ", "\u00a0"), text.strip())
    words = re.split(r"[ \t\r\n]+", text)
    minimum = min(size, max(6.0, size * .55))
    attempts = [size - step * .25 for step in range(int((size - minimum) / .25) + 1)]
    for fitted in [*attempts, minimum]:
        lines = []
        current = ""
        for word in words:
            trial = f"{current} {word}" if current else word
            if current and pdfmetrics.stringWidth(trial, font, fitted) > width:
                lines.append(current)
                current = word
            else:
                current = trial
        lines.append(current)
        if len(lines) <= line_count and all(pdfmetrics.stringWidth(line, font, fitted) <= width for line in lines):
            return fitted, lines
    return None


def translated_blocks(blocks, progress):
    originals = [block.text for block in blocks]
    fixed = {}
    pending = []
    prefixes = {}
    for index, source in enumerate(originals):
        item = list_item.fullmatch(source)
        content = item[2] if item else source
        prefixes[index] = f"{item[1]} " if item else ""
        if (value := fixed_form_text(content)) is not None:
            fixed[index] = value
        else:
            pending.append((index, content))
    model_reviews = {}
    outputs = translate_paragraphs([text for _, text in pending], progress, sentencewise=True, review=model_reviews)
    reviews = {pending[index][0]: value for index, value in model_reviews.items()}
    names = party_spellings(originals)
    for (index, _), value in zip(pending, outputs, strict=True):
        for alias, spelling in names:
            value = alias.sub(lambda _: spelling, value)
        fixed[index] = value
    return [prefixes[index] + fixed[index] for index in range(len(originals))], reviews


def translate_fixed_pdf(data, progress):
    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted or reader.get_fields():
            raise HTTPException(422, "Фиксированный режим недоступен для защищённых PDF и форм.")
        if not 1 <= len(reader.pages) <= MAX_PAGES:
            raise HTTPException(422, f"PDF должен содержать от 1 до {MAX_PAGES} страниц.")
        with pdfplumber.open(BytesIO(data), laparams={}) as source:
            page_blocks = []
            for page in source.pages:
                if not page.chars or any(not char["upright"] for char in page.chars) or page.rotation:
                    raise HTTPException(422, "Фиксированный режим требует текстовый PDF без повёрнутых страниц и текста.")
                if any(abs(a - b) > .02 for a, b in zip(page.cropbox, page.mediabox, strict=True)) or any(page.mediabox[:2]):
                    raise HTTPException(422, "Фиксированный режим не поддерживает обрезанные или смещённые страницы.")
                blocks = source_blocks(page)
                parsed = Counter(char for block in blocks for char in block.text if not char.isspace())
                original = Counter(char for item in page.chars for char in item["text"] if not char.isspace())
                if not blocks or parsed != original or "\ufffd" in original:
                    raise HTTPException(422, "Не весь текст PDF удалось извлечь с координатами.")
                page_blocks.append(blocks)
    except PdfReadError as error:
        raise HTTPException(422, "Не удалось открыть PDF.") from error

    all_blocks = [block for blocks in page_blocks for block in blocks]
    if sum(len(block.text) for block in all_blocks) > MAX_CHARACTERS:
        raise HTTPException(413, "Разделите документ на части до 60 000 символов.")
    translated, reviews = translated_blocks(all_blocks, progress)
    writer = PdfWriter(clone_from=reader)
    writer.remove_text()
    warnings = []
    shrunk = 0
    index = 0
    for number, (page, blocks) in enumerate(zip(writer.pages, page_blocks, strict=True), 1):
        width, height = float(page.mediabox.width), float(page.mediabox.height)
        overlay = BytesIO()
        canvas = Canvas(overlay, pagesize=(width, height))
        for block in blocks:
            result = translated[index]
            identifier = index + 1
            changed, terms = reviews.get(index, (False, []))
            index += 1
            if terms:
                warnings.append({"page": number, "block": identifier, "reason": "terminology"})
            if changed or protected_fields(block.text) != protected_fields(result):
                warnings.append({"page": number, "block": identifier, "reason": "fields"})
                result = block.text
            font, fallback = choose_font(block.font)
            if fallback or block.mixed:
                warnings.append({"page": number, "block": identifier, "reason": "font"})
            fitted = fit_text(result, font, block.size, block.right - block.left + .15, len(block.baselines))
            if fitted is None:
                warnings.append({"page": number, "block": identifier, "reason": "overflow"})
                fitted = fit_text(block.text, font, block.size, block.right - block.left + .15, len(block.baselines))
            if fitted is None:
                raise HTTPException(422, f"Страница {number}, блок {identifier}: не удалось вписать даже исходный текст.")
            size, lines = fitted
            shrunk += int(size < block.size - .01)
            canvas.setFont(font, size)
            if len(block.color) == 3:
                canvas.setFillColorRGB(*block.color)
            elif len(block.color) == 4:
                canvas.setFillColorCMYK(*block.color)
            else:
                canvas.setFillGray(block.color[0])
            for baseline, line in zip(block.baselines, lines):
                if len(block.baselines) == 1 and abs((block.left + block.right - width) / 2) < 1.5:
                    canvas.drawCentredString((block.left + block.right) / 2, baseline, line)
                else:
                    canvas.drawString(block.left, baseline, line)
        canvas.showPage()
        canvas.save()
        page.merge_page(PdfReader(BytesIO(overlay.getvalue())).pages[0])
    output = BytesIO()
    writer.write(output)
    return output.getvalue(), warnings, shrunk
