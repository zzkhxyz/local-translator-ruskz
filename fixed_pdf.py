"""Recompose searchable PDF text inside its original layout coordinates."""

from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from itertools import groupby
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

from document_translation import MAX_CHARACTERS, MAX_PAGES, fixed_form_text, party_spellings
from legal_forms import TABLE_LABELS
from technical_text import fixed_technical_label, numbered_line, split_numbered_line, technical_fields, technical_term_issues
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
    emphasis: list[tuple[str, str, tuple]]
    row_context: str = ""
    available_right: float | None = None
    cell_floor: float | None = None


def char_style(char):
    return char["fontname"], round(char["size"], 2), tuple(char["non_stroking_color"] or (0,))


def source_blocks(page):
    blocks = []
    def pdf_edge(edge):
        # pdfplumber exposes curve segments with top-origin bounds only.
        if "y0" in edge and "y1" in edge:
            return edge
        return dict(edge, y0=page.height - edge["bottom"], y1=page.height - edge["top"])

    vertical_edges = [pdf_edge(edge) for edge in page.vertical_edges]
    horizontal_edges = [pdf_edge(edge) for edge in page.horizontal_edges]
    for box in sorted(page.objects.get("textlinehorizontal", []), key=lambda item: (-item["y0"], item["x0"])):
        text = box["text"].strip()
        if not text:
            continue
        chars = [c for c in page.chars if box["x0"] - .1 <= (c["x0"] + c["x1"]) / 2 <= box["x1"] + .1
                 and box["y0"] - .1 <= (c["y0"] + c["y1"]) / 2 <= box["y1"] + .1]
        if not chars:
            raise HTTPException(422, "Не удалось сопоставить текст с координатами PDF.")
        vertical = sorted({edge["x0"] for edge in vertical_edges
                           if edge["y0"] <= box["y0"] and edge["y1"] >= box["y1"]
                           and box["x0"] < edge["x0"] < box["x1"]
                           and not any(c["x0"] + .2 < edge["x0"] < c["x1"] - .2
                                       for c in chars if c["text"].strip())})
        if vertical:
            for _, group in groupby(sorted(chars, key=lambda c: c["x0"]),
                                    key=lambda c: bisect_right(vertical, (c["x0"] + c["x1"]) / 2)):
                cell_chars = list(group)
                value = pdfplumber.utils.extract_text(cell_chars).strip()
                if value:
                    blocks.append(line_block(value, min(c["x0"] for c in cell_chars),
                                             max(c["x1"] for c in cell_chars), cell_chars))
            continue
        current = line_block(text, box["x0"], box["x1"], chars)
        baseline = current.baselines[0]
        previous = blocks[-1] if blocks else None
        if (previous and abs(previous.left - current.left) < 1.5
                and (previous.font, previous.size, previous.color) == (current.font, current.size, current.color)
                and 0 < previous.baselines[-1] - baseline < current.size * 1.65
                and previous.right - previous.left > page.width * .4
                and not any(baseline < edge["y0"] < previous.baselines[-1]
                            and edge["x0"] < current.right and edge["x1"] > current.left
                            for edge in horizontal_edges)
                and not previous.text.endswith((".", "!", "?", ":"))
                and not numbered_line.match(text) and fixed_form_text(text) is None):
            previous.text += " " + text
            previous.right = max(previous.right, current.right)
            previous.baselines.append(baseline)
            previous.emphasis.extend(current.emphasis)
        else:
            blocks.append(current)
    left_margin = min((block.left for block in blocks), default=0)
    for block in blocks:
        if re.fullmatch(r"(?:\d+\s+)?лиц\.", block.text, re.IGNORECASE):
            block.row_context = " ".join(other.text for other in blocks
                                         if abs(other.baselines[0] - block.baselines[0]) < 2)
        block.available_right, block.cell_floor = cell_space(page, block, blocks)
        if (block.cell_floor is None and len(block.baselines) == 1 and abs(block.left - left_margin) < 1.5
                and page.width * .03 <= left_margin <= page.width * .22):
            block.available_right = margin_space(page, block, blocks, left_margin)
    return blocks


def line_block(text, left, right, chars):
    styles = Counter(char_style(c) for c in chars if c["text"].strip())
    base = styles.most_common(1)[0][0]
    font, size, color = base
    emphasis = []
    for style, group in groupby(sorted(chars, key=lambda c: c["x0"]), key=char_style):
        phrase = "".join(item["text"] for item in group).strip()
        if phrase and style != base:
            emphasis.append((phrase, style[0], style[2]))
    baseline = Counter(round(c["matrix"][5], 2) for c in chars).most_common(1)[0][0]
    return Block(text, left, right, font, size, color, [baseline], emphasis)


def margin_space(page, block, blocks, margin):
    bottom = block.baselines[-1] - block.size * .25
    top = block.baselines[0] + block.size
    obstacles = [other.left for other in blocks if other.left > block.right
                 and other.baselines[0] + other.size > bottom
                 and other.baselines[-1] - other.size * .25 < top]
    obstacles.extend(item["x0"] for item in (*page.lines, *page.rects, *page.images)
                     if item["x0"] >= block.right and item["y1"] > bottom and item["y0"] < top)
    edge = min([page.width - margin, *(x - 2 for x in obstacles)])
    return max(block.right, edge)


def cell_space(page, block, blocks):
    baseline = block.baselines[0]
    cells = [rect for rect in page.rects if rect["height"] <= block.size * 5
             and rect["x0"] <= block.left <= block.right <= rect["x1"] + .1
             and rect["y0"] <= baseline <= rect["y1"]]
    if not cells:
        vertical = sorted((line for line in page.lines
                           if line["height"] > 1 and line["width"] < .5
                           and line["y0"] <= baseline <= line["y1"]), key=lambda line: line["x0"])
        left = next((line for line in reversed(vertical) if line["x0"] <= block.left), None)
        right = next((line for line in vertical if line["x0"] >= block.right - .1), None)
        if left and right and right["x0"] > left["x0"]:
            levels = sorted(line["y0"] for line in page.lines if line["height"] < .5
                            and line["x0"] <= left["x0"] + .5 and line["x1"] >= right["x0"] - .5
                            and all(item["y0"] - .5 <= line["y0"] <= item["y1"] + .5
                                    for item in (left, right)))
            bottom = next((level for level in reversed(levels) if level < baseline), None)
            top = next((level for level in levels if level > baseline), None)
            if bottom is not None and top is not None and top - bottom <= block.size * 5:
                cells.append({"x0": left["x0"], "x1": right["x0"], "y0": bottom, "y1": top,
                              "width": right["x0"] - left["x0"], "height": top - bottom})
    if not cells:
        return block.right, None
    cell = min(cells, key=lambda rect: (rect["width"], rect["height"]))
    edge = cell["x1"] - max(2, min(12, block.left - cell["x0"]))
    for other in blocks:
        if abs(baseline - other.baselines[0]) < 2 and other.left > block.right:
            edge = min(edge, other.left - 2)
    floor = cell["y0"] + 2
    for other in blocks:
        if (other is not block and other.left < edge and other.right > block.left
                and cell["y0"] < other.baselines[0] <= block.baselines[-1]):
            floor = max(floor, other.baselines[0] + other.size)
    return max(block.right, edge), floor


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


def locate_emphasis(text, emphasis, translated_phrases):
    spans = []
    unresolved = False
    for phrase, source_font, color in emphasis:
        target = translated_phrases.get(phrase, phrase).strip(" .,:;!?«»")
        matches = list(re.finditer(rf"(?<!\w){re.escape(target)}(?!\w)", text, re.IGNORECASE)) if target else []
        # Preserve a uniquely identifiable uppercase label even when the model
        # shortens the same word inside the sentence.
        stem = phrase.casefold()[:4]
        if not matches and phrase.isalpha() and phrase.isupper() and len(phrase) >= 4:
            matches = [match for match in re.finditer(r"\b[^\W\d_]{4,}\b", text)
                       if match[0].isupper() and match[0].casefold().startswith(stem)]
        if len(matches) != 1 or any(left < matches[0].end() and matches[0].start() < right
                                    for left, right, *_ in spans):
            unresolved = True
            continue
        font, fallback = choose_font(source_font)
        spans.append((matches[0].start(), matches[0].end(), font, color))
        unresolved |= fallback
    return spans, unresolved


def fit_text(text, font, size, width, line_count, color=(0,), emphasis=(), *, extra_height=0):
    text = text.strip()
    wrapped = technical_fields.sub(lambda match: match[0].replace(" ", "\u00a0"), text)
    wrapped = number_pattern.sub(lambda match: match[0].replace(" ", "\u00a0"), wrapped)
    words = []
    for match in re.finditer(r"[^ \t\r\n]+", wrapped):
        style = next(((face, fill) for start, end, face, fill in emphasis
                      if match.start() < end and start < match.end()), (font, color))
        words.append((text[match.start():match.end()], *style))
    minimum = min(size, max(7.0, size * .8))
    attempts = [size - step * .25 for step in range(int((size - minimum) / .25) + 1)]
    for fitted in [*attempts, minimum]:
        lines = []
        current = []
        used = 0
        gap = pdfmetrics.stringWidth(" ", font, fitted)
        for word, face, fill in words:
            length = pdfmetrics.stringWidth(word, face, fitted)
            if current and used + gap + length > width:
                lines.append((used, current))
                current, used = [], 0
            if length > width:
                break
            used += (gap if current else 0) + length
            current.append((word, face, fill, length))
        else:
            lines.append((used, current))
            extra_lines = int(extra_height // (fitted * 1.15))
            if len(lines) <= line_count + extra_lines:
                return fitted, gap, lines
    return None


def fit_block(text, font, size, width, count, color, spans, *, extra_height=0, original=False):
    # Prefer natural width. Allow more compression only for already flagged originals.
    scales = (1., .98, .95, .9, .86) + ((.8, .78) if original else ())
    for scale in scales:
        fitted = fit_text(text, font, size, width / scale, count, color, spans, extra_height=extra_height)
        if fitted:
            return fitted, scale
    return None, 1.


def translated_blocks(blocks, progress):
    originals = [block.text for block in blocks]
    fixed = {}
    pending = []
    prefixes = {}
    for index, source in enumerate(originals):
        prefix, content = split_numbered_line(source)
        prefixes[index] = prefix
        value = (fixed_form_text(content) or TABLE_LABELS.get(content.upper())
                 or fixed_technical_label(content, row_context=blocks[index].row_context))
        if value is not None:
            fixed[index] = value
        else:
            pending.append((index, content))
    model_reviews = {}
    phrases = list(dict.fromkeys(phrase for block in blocks for phrase, _, _ in block.emphasis))
    inputs = [text for _, text in pending] + phrases
    outputs = translate_paragraphs(inputs, progress, sentencewise=True, review=model_reviews)
    reviews = {pending[index][0]: value for index, value in model_reviews.items() if index < len(pending)}
    names = party_spellings(originals)
    for (index, _), value in zip(pending, outputs[:len(pending)], strict=True):
        for alias, spelling in names:
            value = alias.sub(lambda _: spelling, value)
        fixed[index] = value
    return ([prefixes[index] + fixed[index] for index in range(len(originals))],
            reviews, dict(zip(phrases, outputs[len(pending):], strict=True)))


def draw_color(canvas, color):
    if len(color) == 3:
        canvas.setFillColorRGB(*color)
    elif len(color) == 4:
        canvas.setFillColorCMYK(*color)
    else:
        canvas.setFillGray(color[0])


def translate_fixed_pdf(data, progress):
    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted or reader.get_fields():
            raise HTTPException(422, "Фиксированный режим недоступен для защищённых PDF и форм.")
        if not 1 <= len(reader.pages) <= MAX_PAGES:
            raise HTTPException(422, f"PDF должен содержать от 1 до {MAX_PAGES} страниц.")
        with pdfplumber.open(BytesIO(data), laparams={'all_texts': True}) as source:
            page_blocks = []
            for page in source.pages:
                if not page.chars or any(not char["upright"] for char in page.chars) or page.rotation:
                    raise HTTPException(422, "Фиксированный режим требует текстовый PDF без повёрнутых страниц и текста.")
                if any(abs(a - b) > .02 for a, b in zip(page.cropbox, page.mediabox, strict=True)):
                    raise HTTPException(422, "Фиксированный режим не поддерживает страницы с отдельной областью обрезки.")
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
    translated, reviews, phrase_translations = translated_blocks(all_blocks, progress)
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
            terms = list(dict.fromkeys([*terms, *technical_term_issues(split_numbered_line(block.text)[1], result)]))
            index += 1
            if terms:
                warnings.append({"page": number, "block": identifier, "reason": "terminology"})
            if changed or protected_fields(block.text) != protected_fields(result):
                warnings.append({"page": number, "block": identifier, "reason": "fields"})
                result = block.text
            font, fallback = choose_font(block.font)
            spans, unresolved = locate_emphasis(result, block.emphasis, phrase_translations if result != block.text else {})
            if fallback or unresolved:
                warnings.append({"page": number, "block": identifier, "reason": "font"})
            width_limit = (block.available_right or block.right) - block.left + .15
            extra_height = (max(0, block.baselines[-1] - block.cell_floor - block.size * .25)
                            if block.cell_floor is not None else 0)
            fitted, scale = fit_block(
                result, font, block.size, width_limit, len(block.baselines), block.color, spans,
                extra_height=extra_height)
            if fitted is None:
                warnings.append({"page": number, "block": identifier, "reason": "overflow",
                                 "minimum_pt": round(min(block.size, max(7, block.size * .8)), 2)})
                spans, _ = locate_emphasis(block.text, block.emphasis, {})
                fitted, scale = fit_block(
                    block.text, font, block.size, width_limit, len(block.baselines), block.color, spans, original=True)
            if fitted is None:
                raise HTTPException(422, f"Страница {number}, блок {identifier}: не удалось вписать даже исходный текст.")
            size, gap, lines = fitted
            shrunk += int(size < block.size - .01 or scale < 1.)
            baselines = block.baselines + [
                block.baselines[-1] - size * 1.15 * (row + 1)
                for row in range(max(0, len(lines) - len(block.baselines)))
            ]
            for baseline, (used, line) in zip(baselines, lines):
                x = block.left
                if len(lines) == 1 and abs((block.left + block.right - width) / 2) < 1.5:
                    x = (block.left + block.right - used * scale) / 2
                text_object = canvas.beginText(x, baseline)
                text_object.setHorizScale(100 * scale)
                for word_number, (word, face, color, _) in enumerate(line):
                    if word_number:
                        text_object.setFont(font, size)
                        text_object.textOut(" ")
                    text_object.setFont(face, size)
                    draw_color(text_object, color)
                    text_object.textOut(word)
                canvas.drawText(text_object)
        canvas.showPage()
        canvas.save()
        layer = PdfReader(BytesIO(overlay.getvalue())).pages[0]
        # PDFMiner gives page-local coordinates even for nonzero MediaBox origins.
        page.merge_translated_page(layer, float(page.mediabox.left), float(page.mediabox.bottom))
    output = BytesIO()
    writer.write(output)
    return output.getvalue(), warnings, shrunk
