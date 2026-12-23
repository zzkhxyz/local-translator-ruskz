"""Замены внутри .docx с сохранением форматирования.

Работаем прямо с XML-частями пакета: так охватываются тело, таблицы, колонтитулы,
а также сноски, примечания, надписи и удалённый в режиме правок текст, до которых
объектная модель python-docx не дотягивается. Всё, что не менялось, копируется байт в байт.
"""
import zipfile

from lxml import etree

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
REL = "http://schemas.openxmlformats.org/package/2006/relationships"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"

_PARSER = etree.XMLParser(resolve_entities=False, no_network=True)
_PARAGRAPHS = (f"{{{W}}}p", f"{{{A}}}p")
M = "http://schemas.openxmlformats.org/officeDocument/2006/math"
PIC = "http://schemas.openxmlformats.org/drawingml/2006/picture"
WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
_TEXT = {f"{{{W}}}t", f"{{{W}}}delText", f"{{{A}}}t", f"{{{M}}}t"}
# тег -> атрибуты с пользовательским текстом вне абзацев
_ATTRIBUTES = {
    f"{{{W}}}docVar": (f"{{{W}}}val",),
    f"{{{W}}}listItem": (f"{{{W}}}displayText", f"{{{W}}}value"),
    f"{{{W}}}alias": (f"{{{W}}}val",),
    f"{{{W}}}tag": (f"{{{W}}}val",),
    f"{{{W}}}default": (f"{{{W}}}val",),
    "{urn:schemas-microsoft-com:vml}textpath": ("string",),
    f"{{{WP}}}docPr": ("name",),
    f"{{{PIC}}}cNvPr": ("name",),
}
_INSTR = {f"{{{W}}}instrText", f"{{{W}}}delInstrText"}
_BREAKS = {f"{{{W}}}tab": "\t", f"{{{W}}}br": "\n", f"{{{W}}}cr": "\n", f"{{{A}}}br": "\n"}
_METADATA = {
    "creator", "lastModifiedBy", "title", "subject", "keywords", "description", "category",
    "Company", "Manager", "HyperlinkBase", "lpstr", "lpwstr",
}
REMOVED_LINK = "https://removed.invalid/"
# атрибут с данными рецензента -> префикс нумерованной заглушки
_REVIEWER = {"author": "Author-", "initials": "Au-", "userId": "user-"}


class TextRun:
    """Несколько XML-узлов (runs), видимые как одна строка."""

    def __init__(self, nodes):
        self.nodes = nodes
        self.text = "".join(_BREAKS.get(n.tag, n.text or "") for n in nodes)

    def apply(self, spans):
        pos, offsets = 0, []
        for node in self.nodes:
            length = 1 if node.tag in _BREAKS else len(node.text or "")
            offsets.append((node, pos, pos + length))
            pos += length
        # с конца, чтобы смещения оставшихся замен не поехали
        for start, end, new in reversed(spans):
            first = True
            for node, lo, hi in offsets:
                if hi <= start or lo >= end:
                    continue
                insert = new if first else ""
                first = False
                if node.tag in _BREAKS:
                    if insert:
                        holder = etree.Element(f"{{{W}}}t")
                        node.addprevious(holder)
                        _set_text(holder, insert)
                    node.getparent().remove(node)
                else:
                    text = node.text or ""
                    _set_text(node, text[: max(start - lo, 0)] + insert + text[end - lo:])


def _set_text(node, value):
    """Переносы и табуляции из восстановленного значения снова становятся w:br / w:tab."""
    namespace = etree.QName(node).namespace
    if namespace != W or node.tag in _INSTR or not ("\n" in value or "\t" in value):
        node.text = value
        if namespace == W:
            node.set(XML_SPACE, "preserve")
        return
    head, last = "", node
    node.text = ""
    for char in value + "\0":
        if char in "\n\t\0":
            last.text = head
            last.set(XML_SPACE, "preserve")
            head = ""
            if char != "\0":
                brk = etree.Element(f"{{{W}}}{'br' if char == chr(10) else 'tab'}")
                last.addnext(brk)
                last = etree.Element(node.tag)
                brk.addnext(last)
        else:
            head += char


class Attribute:
    def __init__(self, element, name):
        self.element, self.name = element, name
        self.text = element.get(name)

    def apply(self, spans):
        text = self.element.get(self.name)
        for start, end, new in reversed(spans):
            text = text[:start] + new + text[end:]
        self.element.set(self.name, text)


class Docx:
    def __init__(self, path):
        with zipfile.ZipFile(path) as zf:
            self.entries = [(info, zf.read(info)) for info in zf.infolist()]
        self.trees, self.dirty = {}, set()
        for info, data in self.entries:
            if info.filename.endswith((".xml", ".rels")):
                self.trees[info.filename] = etree.fromstring(data, _PARSER)

    def segments(self):
        found = []
        for name, root in self.trees.items():
            if name.endswith(".rels"):
                continue
            streams = {}  # (абзац, это instrText?) -> узлы
            for node in root.iter(*_TEXT, *_INSTR, *_BREAKS):
                if node.tag in _BREAKS and node.getparent().tag not in (f"{{{W}}}r", f"{{{A}}}p"):
                    continue  # w:tab в свойствах абзаца — позиция табуляции, а не символ
                paragraph = next(node.iterancestors(*_PARAGRAPHS), None)
                if paragraph is not None:
                    streams.setdefault((paragraph, node.tag in _INSTR), []).append(node)
            found += [(name, TextRun(nodes)) for nodes in streams.values()]
            for element in root.iter(etree.Element):
                for attr in ("descr", "title", f"{{{W}}}instr", *_ATTRIBUTES.get(element.tag, ())):
                    if element.get(attr):
                        found.append((name, Attribute(element, attr)))
                # данные контент-контролов и кэш диаграмм живут вне абзацев
                is_data = name.startswith("customXml/") or etree.QName(element).localname == "v"
                if is_data and len(element) == 0 and element.text and element.text.strip():
                    found.append((name, TextRun([element])))
        return found

    def touch(self, name):
        self.dirty.add(name)

    def scrub_metadata(self):
        """Автор, компания, рецензенты и превью — это тоже персональные данные.

        Возвращает {атрибут: {заглушка: оригинал}} по рецензентам — для vault.
        """
        stubs = {kind: {} for kind in _REVIEWER}  # оригинал -> заглушка
        for name, root in self.trees.items():
            for element in root.iter(etree.Element):
                if name.startswith("docProps/"):
                    if etree.QName(element).localname in _METADATA and element.text:
                        element.text = ""
                        self.touch(name)
                    continue
                for attr in list(element.attrib):
                    local = etree.QName(attr).localname
                    if local in _REVIEWER and element.get(attr):
                        known = stubs[local]
                        element.set(attr, known.setdefault(element.get(attr), f"{_REVIEWER[local]}{len(known) + 1}"))
                        self.touch(name)
        return {kind: {stub: value for value, stub in known.items()} for kind, known in stubs.items() if known}

    def restore_metadata(self, meta):
        """Возвращает авторов и ссылки на место заглушек. Чужие значения не трогает."""
        authors, links = meta.get("authors", {}), meta.get("links", {})
        restored_authors, restored_links = set(), set()
        for name, root in self.trees.items():
            for element in root.iter(etree.Element):
                for attr in list(element.attrib):
                    local = etree.QName(attr).localname
                    original = authors.get(local, {}).get(element.get(attr))
                    if original is not None:
                        restored_authors.add((local, original))
                        element.set(attr, original)
                        self.touch(name)
        for name, rel in self.external_links():
            original = links.get(rel.get("Target"))
            if original is not None:
                restored_links.add(original)
                rel.set("Target", original)
                self.touch(name)
        return sum(local == "author" for local, _ in restored_authors), len(restored_links)

    def external_links(self):
        for name, root in self.trees.items():
            if name.endswith(".rels"):
                for rel in root.iter(f"{{{REL}}}Relationship"):
                    if rel.get("TargetMode") == "External":
                        yield name, rel

    def warnings(self):
        names = [info.filename for info, _ in self.entries]
        result = []
        media = sum(n.startswith("word/media/") for n in names)
        if media:
            result.append(f"Изображений в документе: {media}. Сканы, печати и подписи НЕ обезличиваются.")
        if any(n.startswith("word/embeddings/") for n in names):
            result.append("Есть встроенные объекты (Excel и т.п.) — их содержимое НЕ обезличивается.")
        return result

    def raw_strings(self):
        """Весь текст пакета — для контрольной проверки на утечки."""
        for _, segment in self.segments():
            yield segment.text
        for root in self.trees.values():
            for element in root.iter(etree.Element):
                yield from element.attrib.values()
                if element.text:
                    yield element.text

    def save(self, path):
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            for info, data in self.entries:
                if info.filename in self.dirty:
                    data = etree.tostring(
                        self.trees[info.filename], xml_declaration=True, encoding="UTF-8", standalone=True
                    )
                elif info.filename.startswith("docProps/thumbnail"):
                    data = b""
                zf.writestr(info, data)
