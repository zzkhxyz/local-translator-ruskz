from collections import Counter
from copy import deepcopy
from itertools import groupby
import re


def style_key(run):
    properties = run._element.rPr
    return str(properties.xml) if properties is not None else ""


def replace_paragraph_text(paragraph, result, equivalents):
    """Transfer run styling where correspondence is unambiguous."""
    runs = [run for run in paragraph.runs if run.text]
    if not runs:
        return False
    lengths = Counter()
    for run in runs:
        lengths[style_key(run)] += len(run.text.strip())
    base_key = lengths.most_common(1)[0][0]
    base = next(run for run in runs if style_key(run) == base_key)
    if len(lengths) == 1:
        runs[0].text = result
        for run in runs[1:]:
            run.text = ""
        return False

    spans = []
    unresolved = False
    # Word may split a single styled label across XML runs during editing.
    def highlights():
        for key, group in groupby(runs, key=style_key):
            if key == base_key:
                continue
            parts = list(group)
            label = "".join(part.text for part in parts).strip()
            if label.casefold() in equivalents:
                yield parts[0], label
            else:
                for part in parts:
                    if part.text.strip():
                        yield part, part.text.strip()

    for run, source in highlights():
        candidates = [equivalents.get(source.casefold(), source)]
        if date := re.fullmatch(r"(\d{2}\.\d{2}\.\d{4})(?:\s*г\.)?", source):
            candidates = [rf"{re.escape(date[1])}(?:\s+ж\.)?"]
        else:
            candidates = [re.escape(candidate) for candidate in candidates]
        hits = list(re.finditer(rf"(?<!\w)(?:{'|'.join(candidates)})(?!\w)", result, re.IGNORECASE))
        if len(hits) != 1 or any(start < hits[0].end() and hits[0].start() < end for start, end, _ in spans):
            unresolved = True
            continue
        spans.append((hits[0].start(), hits[0].end(), run))

    segments = []
    position = 0
    for start, end, run in sorted(spans, key=lambda value: value[0]):
        if position < start:
            segments.append((result[position:start], base))
        segments.append((result[start:end], run))
        position = end
    if position < len(result):
        segments.append((result[position:], base))
    properties = [(text, deepcopy(run._element.rPr)) for text, run in segments]
    for run in runs:
        run.text = ""
    anchor = runs[-1]._element
    for text, style in properties:
        new = paragraph.add_run(text)
        if style is not None:
            new._element.insert(0, style)
        anchor.addnext(new._element)
        anchor = new._element
    return unresolved


class WordFragment:
    """A view into one paragraph between fixed layout controls."""

    def __init__(self, paragraph, runs):
        self._p = paragraph._p
        self.part = paragraph.part
        self.runs = runs
        self._paragraph = paragraph

    @property
    def text(self):
        return "".join(run.text for run in self.runs)

    def add_run(self, text):
        run = self._paragraph.add_run(text)
        self.runs.append(run)
        return run


def word_fragments(paragraph):
    """Keep tabs and line, page and column breaks in their original XML."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.text.run import Run

    if not paragraph._p.xpath("./w:r/w:tab | ./w:r/w:br | ./w:r/w:cr"):
        yield paragraph
        return
    controls = {qn(tag) for tag in ("w:tab", "w:br", "w:cr")}
    group = []
    for run in paragraph.runs:
        element = run._r
        if not any(node.tag in controls for node in element):
            group.append(run)
            continue
        parent = element.getparent()
        # Split only mixed runs. Move the original break nodes, including attributes.
        children = [node for node in element if node.tag != qn("w:rPr")]
        for control, nodes in groupby(children, lambda node: node.tag in controls):
            part = OxmlElement("w:r")
            part.attrib.update(element.attrib)
            if element.rPr is not None:
                part.append(deepcopy(element.rPr))
            part.extend(nodes)
            element.addprevious(part)
            if control:
                if group:
                    yield WordFragment(paragraph, group)
                    group = []
            else:
                group.append(Run(part, paragraph))
        parent.remove(element)
    if group:
        yield WordFragment(paragraph, group)
