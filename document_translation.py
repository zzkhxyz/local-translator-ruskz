from io import BytesIO
import re
from zipfile import BadZipFile, ZipFile

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import RGBColor
from docx.opc.exceptions import PackageNotFoundError
from docx.text.paragraph import Paragraph
from fastapi import HTTPException
from lxml.etree import XMLSyntaxError
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from docx_styles import replace_paragraph_text, word_fragments
from legal_forms import LABELS, MONTHS, STYLE_WORDS, TABLE_LABELS, company_name, fixed_legal_label, localize_address, preserve_typography, request_header, request_item
from translation import map_prose, missing_legal_terms, protected_fields, translate_paragraphs
from technical_text import fixed_technical_label, literal_fields, localize_reference, numbered_line, split_numbered_line, technical_fields, technical_term_issues

MAX_FILE = 10 * 1024 * 1024
MAX_CHARACTERS = 60_000
MAX_PAGES = 40
party_line = re.compile(r"^(?:ИП|ТОО|АО|ООО|ЖШС|АҚ)\s+[^.!?]+$")
label_pattern = re.compile(r"^(Кому|От|ИИН/БИН|БИН|ИИН|Адрес|Тел\.?):\s*(.+)$", re.IGNORECASE)
column_gap = re.compile(r"[ \t]{3,}")
party_kind = r"(?:ИП|ТОО|АО|ООО|ЖК|ЖШС|АҚ)"


def party_spellings(paragraphs):
    spellings = []
    for text in paragraphs:
        match = re.fullmatch(
            rf"(?:Кому|От):\s*((?:{party_kind}\s+)+[«\"]?([^«\"»\n]+?)[»\"]?)", text.strip()
        )
        if match:
            original, name = match.groups()
            variant = re.escape(name).replace("К", "[КҚ]").replace("к", "[кқ]")
            core = rf"[«\"]?{variant}[»\"]?"
            alias = rf"(?<!\w)(?:(?:{party_kind}\s+)+{core}(?:\s+{party_kind})*|{core}(?:\s+{party_kind})+)(?!\w)"
            spellings.append((re.compile(alias, re.IGNORECASE), company_name(original)))
    return spellings


def fixed_form_text(text):
    # Translate field labels while preserving the supplied names and identifiers.
    if label := fixed_legal_label(text):
        return label
    text = technical_fields.sub(lambda match: localize_reference(match[0]), text)
    title = re.fullmatch(r"(ТЕСТОВЫЙ )?ДОГОВОР ПОСТАВКИ(\s*(?:[•·—-]\s*)?№\s*[\w./-]+)", text, re.IGNORECASE)
    if title:
        label = "ЖЕТКІЗУ ШАРТЫНЫҢ СЫНАҚ НҰСҚАСЫ" if title[1] else "ЖЕТКІЗУ ШАРТЫ"
        return label + title[2]
    match = label_pattern.fullmatch(text)
    if match:
        label, value = match.groups()
        if label.casefold() == "адрес":
            value = localize_address(value)
        elif label.casefold() in {"кому", "от"}:
            value = company_name(value)
        return f"{LABELS[label.casefold()]}: {value}"
    if re.fullmatch(r"(?:ТОО|АО|ИП)\s+«[^»]+»\s+_{3,}.*", text):
        return company_name(text)
    if party_line.fullmatch(text) or text.startswith("___"):
        return company_name(text)
    if header := request_header(text):
        return header
    if heading := re.fullmatch(r"УВЕДОМЛЕНИЕ\s*(№\s*[\w./-]+)", text, re.IGNORECASE):
        return f"ХАБАРЛАМА {heading[1]}"
    balance = re.fullmatch(
        r"Сводная таблица взаиморасч[её]тов по состоянию на (\d{2}\.\d{2}\.\d{4})(?:\s*г\.)?:",
        text, re.IGNORECASE,
    )
    if balance:
        return f"{balance[1]} күнгі өзара есеп айырысудың жиынтық кестесі:"
    remainder = re.fullmatch(r"Остаток к оплате за (\w+) (\d{4})(?:\s*г\.)?", text, re.IGNORECASE)
    if remainder and (month := MONTHS.get(remainder[1].casefold())):
        return f"{remainder[2]} ж. {month} үшін төлем қалдығы"
    service_total = re.fullmatch(r"Общая стоимость услуг по Договору (№\s*[\w./-]+)", text, re.IGNORECASE)
    if service_total:
        return f"{service_total[1]} шарттағы қызметтердің құны"
    if date := re.fullmatch(r"от\s+(\d{2}\.\d{2}\.\d{4})", text, re.IGNORECASE):
        return f"{date[1]} ж."
    total = re.fullmatch(
        r"Общая сумма к оплате на (\d{2}\.\d{2}\.\d{4}):\s*"
        r"([\d \u00a0\u202f]+(?:[.,]\d+)?)\s+тенге(\s+\(ноль тенге\))?(\.)?", text,
        re.IGNORECASE,
    )
    if total:
        words = " (нөл теңге)" if total[3] else ""
        return f"{total[1]} күнгі жағдай бойынша төленуге тиіс жалпы сома: {total[2]} теңге{words}{total[4] or ''}"
    demand = re.fullmatch(
        r"На основании изложенного Кредитор требует в течение (\d+) календарных дней "
        r"с момента получения настоящей претензии:", text, re.IGNORECASE,
    )
    if demand:
        return (f"Жоғарыда баяндалғанның негізінде Кредитор осы талап-хатты алған сәттен бастап "
                f"{demand[1]} күнтізбелік күн ішінде мына талапты орындауды талап етеді:")
    if text.upper() == "ПРИЛОЖЕНИЯ:":
        return "ҚОСЫМШАЛАР:" if text.isupper() else "Қосымшалар:"
    return {"ПРЕТЕНЗИЯ": "ТАЛАП-ХАТ", "ЗНАЧЕНИЕ / СУММА": "Мәні / Сомасы",
            "ФАКТИЧЕСКИ ОПЛАЧЕНО ЗАКАЗЧИКОМ": "Тапсырыс беруші нақты төлеген сома",
            "ШТРАФНЫЕ САНКЦИИ И НЕУСТОЙКА": "Айыппұлдар мен тұрақсыздық айыбы",
            "ПРИЛОЖЕНИЯ И ПОДПИСИ": "Қосымшалар және қолтаңбалар",
            "УЧЕБНЫЙ ЭКЗЕМПЛЯР": "ОҚУ ҮЛГІСІ", "(ПОДПИСЬ)": "(қолы)",
            "ДНЕЙ ПРОСРОЧКИ": "Кешіккен күндер"}.get(text.upper())


def pdf_columns(line):
    spans = [match.span() for match in literal_fields.finditer(line)]
    columns = []
    start = 0
    for gap in column_gap.finditer(line):
        if not any(left < gap.end() and gap.start() < right for left, right in spans):
            columns.append(line[start:gap.start()])
            start = gap.end()
    return [*columns, line[start:]]


def pdf_blocks(text):
    for block in re.split(r"\n[ \t]*\n+", text):
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        current = []
        for line in lines:
            heading = line.isupper() and line.isalpha()
            standalone = heading or fixed_form_text(line) is not None or len(pdf_columns(line)) > 1
            if current and re.search(r"\b[A-Z0-9]+(?:-[A-Z0-9]+)+-$", current[-1]) and re.match(r"^[A-Z0-9]", line):
                current[-1] += line
                continue
            if current and (standalone or numbered_line.match(line)):
                yield " ".join(current)
                current = []
            if standalone:
                yield line
            else:
                current.append(line)
        if current:
            yield " ".join(current)


def read_word(data):
    with ZipFile(BytesIO(data)) as archive:
        if sum(entry.file_size for entry in archive.infolist()) > 80 * 1024 * 1024:
            raise HTTPException(413, "Распакованный документ превышает 80 МиБ.")
    document = Document(BytesIO(data))
    paragraphs = [(node, document) for node in document.element.body.xpath(".//w:p")]
    seen = set()
    for section in document.sections:
        for story in (section.header, section.footer, section.first_page_header,
                      section.first_page_footer, section.even_page_header, section.even_page_footer):
            if story.is_linked_to_previous or story.part in seen:
                continue
            seen.add(story.part)
            paragraphs.extend((node, story) for node in story._element.xpath(".//w:p"))
    return document, [Paragraph(node, parent) for node, parent in paragraphs]


def read_pdf(data):
    reader = PdfReader(BytesIO(data))
    if reader.is_encrypted:
        raise HTTPException(422, "Сначала снимите пароль с PDF.")
    if not len(reader.pages) or len(reader.pages) > MAX_PAGES:
        raise HTTPException(422, "PDF должен содержать от 1 до 40 страниц.")
    document = Document()
    normal = document.styles["Normal"]
    normal.font.name = "Times New Roman"
    normal.font.color.rgb = RGBColor(0, 0, 0)
    paragraphs = []
    for number, page in enumerate(reader.pages, 1):
        text = page.extract_text(extraction_mode="layout").strip()
        if not text:
            raise HTTPException(422, f"На странице {number} нет текстового слоя. Сначала выполните OCR.")
        if number > 1:
            document.add_page_break()
        blocks = list(pdf_blocks(text))
        table = None
        for index, block in enumerate(blocks):
            columns = pdf_columns(block)
            next_columns = pdf_columns(blocks[index + 1]) if index + 1 < len(blocks) else []
            if len(columns) > 1 and (len(columns) == len(next_columns)
                                     or table is not None and len(columns) == len(table.columns)):
                if table is None or len(columns) != len(table.columns):
                    table = document.add_table(rows=0, cols=len(columns))
                    table.style = "Table Grid"
                row = table.add_row()
                for cell, value in zip(row.cells, columns, strict=True):
                    cell.text = value.strip()
                    paragraphs.append(cell.paragraphs[0])
                for cell, value in zip(row.cells, columns, strict=True):
                    if re.match(r"^[+−-]?\d", value):
                        cell.paragraphs[0].alignment = WD_ALIGN_PARAGRAPH.RIGHT
                continue
            table = None
            if block.isalpha() and block.isupper():
                heading = document.add_heading(block, level=1)
                heading.alignment = WD_ALIGN_PARAGRAPH.CENTER
                heading.runs[0].font.name = "Times New Roman"
                heading.runs[0].font.color.rgb = RGBColor(0, 0, 0)
                paragraphs.append(heading)
            else:
                normalized = map_prose(block, lambda text: re.sub(r"\s+", " ", text), pattern=literal_fields)
                paragraphs.append(document.add_paragraph(normalized.strip()))
    return document, paragraphs


def translate_document(extension, data, progress):
    try:
        document, candidates = read_word(data) if extension == ".docx" else read_pdf(data)
    except (BadZipFile, PackageNotFoundError, PdfReadError, XMLSyntaxError, KeyError, ValueError) as error:
        raise HTTPException(422, "Файл повреждён или его формат не поддерживается.") from error

    editable = []
    skipped = 0
    paragraph_numbers = []
    logical_texts = []
    tab_numbered = set()
    for paragraph in candidates:
        if not paragraph.text.strip():
            continue
        # Preserve fields, hyperlinks, drawings and tracked changes as a whole.
        if paragraph._p.xpath(
            ".//w:hyperlink | .//w:fldChar | .//w:fldSimple | .//w:drawing | "
            ".//w:object | .//w:ins | .//w:del | .//w:footnoteReference | .//w:endnoteReference"
        ):
            skipped += 1
            continue
        logical_texts.append(paragraph.text)
        number = len(logical_texts)
        full_prefix, _ = split_numbered_line(paragraph.text)
        pending_number = "\t" in full_prefix
        for fragment in word_fragments(paragraph):
            if fragment.text.strip():
                if pending_number:
                    if fragment.text.strip() == full_prefix.strip():
                        continue  # Keep the original number and its following tab.
                    tab_numbered.add(len(editable))
                    pending_number = False
                editable.append(fragment)
                paragraph_numbers.append(number)

    originals = [paragraph.text for paragraph in editable]
    if not originals:
        raise HTTPException(422, "В документе нет доступного для перевода текста.")
    if sum(map(len, logical_texts)) > MAX_CHARACTERS:
        raise HTTPException(413, "Разделите документ на части до 60 000 символов.")
    prefixes = []
    to_translate = []
    fixed_results = {}
    request_list = False
    request_indexes = []
    for index, source in enumerate(originals):
        prefix, content = split_numbered_line(source)
        prefixes.append(prefix)
        content = content.strip()
        intro = request_header(content)
        numbered = bool(prefix) or index in tab_numbered
        if not numbered:
            request_list = intro is not None
        fixed = request_item(content) if numbered and request_list else None
        if fixed is not None:
            request_indexes.append(index)
        row_context = ""
        if re.fullmatch(r"(?:\d+\s+)?лиц\.", content, re.IGNORECASE):
            row_context = " ".join(node.text or "" for node in editable[index]._p.xpath("ancestor::w:tr[1]//w:t"))
        column_label = TABLE_LABELS.get(content.upper()) if editable[index]._p.xpath("ancestor::w:tc") else None
        fixed = (fixed or intro or fixed_form_text(content) or column_label
                 or fixed_technical_label(content, row_context=row_context))
        if fixed is not None:
            fixed_results[index] = fixed
        else:
            to_translate.append(content)
    piece_reviews = {}
    results = iter(translate_paragraphs(to_translate, progress, sentencewise=True, review=piece_reviews))
    names = party_spellings(logical_texts)
    translated = []
    reviews = {}
    model_index = 0
    for index, prefix in enumerate(prefixes):
        if index in fixed_results:
            result = fixed_results[index]
        else:
            result = next(results)
            if model_index in piece_reviews:
                reviews[index] = piece_reviews[model_index]
            model_index += 1
            for alias, spelling in names:
                result = alias.sub(lambda _: spelling, result)
        result = preserve_typography(originals[index], result)
        if index in request_indexes and index + 1 in request_indexes:
            result = result.rstrip(".") + ";"
        translated.append(prefix + result)
    warnings = []
    terminology_warnings = []
    for index, (paragraph, source, result) in enumerate(zip(editable, originals, translated, strict=True), 1):
        changed, missing = reviews.get(index - 1, (False, []))
        missing = list(dict.fromkeys([*missing, *technical_term_issues(split_numbered_line(source)[1], result)]))
        if source == result and not changed and not missing:
            continue
        index = paragraph_numbers[index - 1]
        if extension == ".docx" and result.strip():
            left = source[:len(source) - len(source.lstrip())]
            right = source[len(source.rstrip()):]
            result = left + result.strip() + right
        runs = [run for run in paragraph.runs if run.text]
        if not runs:
            continue
        if changed or protected_fields(source) != protected_fields(result):
            warnings.append(index)
            if paragraph.part == document.part:
                document.add_comment(
                    runs[0], text=f"Оставлен исходный текст: в переводе изменились числа, ссылки или реквизиты. Черновик: {result}",
                    author="Проверка перевода", initials="ПП",
                )
            continue
        uncertain_style = source != result and replace_paragraph_text(paragraph, result, STYLE_WORDS)
        anchor = next((run for run in paragraph.runs if run.text), runs[0])
        if uncertain_style and paragraph.part == document.part:
            document.add_comment(
                anchor, text="Проверьте выделения внутри абзаца: не все исходные фрагменты удалось однозначно сопоставить.",
                author="Проверка оформления", initials="ПО",
            )
        missing = list(dict.fromkeys([*missing, *missing_legal_terms(source, result)]))
        if missing:
            terminology_warnings.append(index)
            if paragraph.part == document.part:
                document.add_comment(
                    anchor, text=f"Проверьте перевод: {', '.join(missing)}. Исходный текст: {source}",
                    author="Проверка перевода", initials="ПП",
                )
    output = BytesIO()
    document.save(output)
    return output.getvalue(), sorted(set(warnings)), skipped, sorted(set(terminology_warnings))
