from collections import Counter
from copy import deepcopy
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
    for run in runs:
        if style_key(run) == base_key:
            continue
        source = run.text.strip()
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
