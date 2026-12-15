"""Extract local RU→KK training candidates from a source, draft and corrected document."""

import argparse
from collections import Counter
import json
from pathlib import Path
import re

from docx import Document
from docx.table import Table
import pdfplumber

from technical_text import split_numbered_line
from translation import protected_fields, split_sentences


def docx_blocks(container, prefix=()):
    blocks = {}
    for index, item in enumerate(container.iter_inner_content()):
        key = (*prefix, index)
        if isinstance(item, Table):
            cells = set()
            for row, entries in enumerate(item.rows):
                for column, cell in enumerate(entries.cells):
                    if cell._tc not in cells:
                        cells.add(cell._tc)
                        blocks.update(docx_blocks(cell, (*key, "cell", row, column)))
        else:
            for line, text in enumerate(item.text.splitlines() or [""]):
                blocks[(*key, "line", line)] = text
    return blocks


def read_blocks(path):
    if path.suffix.lower() == ".docx":
        document = Document(path)
        return docx_blocks(document)
    if path.suffix.lower() == ".pdf":
        with pdfplumber.open(path) as document:
            blocks = {}
            for number, page in enumerate(document.pages, 1):
                lines = page.extract_text_lines(return_chars=False)
                if not lines:
                    raise ValueError(f"{path.name}, page {number}: no searchable text")
                for index, line in enumerate(lines):
                    blocks[(number, index)] = line["text"]
        return blocks
    raise ValueError("Use a .docx or searchable .pdf")


def normalize(text):
    return " ".join(text.casefold().split())


def extract_candidates(source, draft, corrected):
    candidates = {}
    skipped = Counter()
    if source.keys() != draft.keys() or source.keys() != corrected.keys():
        raise ValueError("Block structure differs. Compare files with matching paragraphs, table cells or PDF lines.")
    for key, original in source.items():
        if normalize(draft[key]) == normalize(corrected[key]):
            continue
        prefixes, texts = zip(*(split_numbered_line(text) for text in (original, draft[key], corrected[key])))
        sentences = [split_sentences(text) for text in texts]
        if len(set(prefix.strip() for prefix in prefixes)) != 1 or len({len(rows) for rows in sentences}) != 1:
            skipped["different_sentence_boundaries"] += 1
            continue
        for index, (ru, before, kk) in enumerate(zip(*sentences, strict=True), 1):
            if normalize(before) == normalize(kk):
                continue
            if (protected_fields(ru) != protected_fields(kk)
                    or sum(char.isalpha() for char in ru) < 8
                    or not re.search(r"[А-Яа-яЁё]", ru)
                    or not re.search(r"[А-Яа-яЁёӘәҒғҚқҢңӨөҰұҮүҺһІі]", kk)
                    or normalize(ru) == normalize(kk)):
                skipped["check_alignment_or_fields"] += 1
                continue
            pair = (normalize(ru), normalize(kk))
            candidates.setdefault(pair, {"ru": ru, "draft": before, "kk": kk,
                                         "block": list(key), "sentence": index, "approved": False})
    return list(candidates.values()), dict(skipped)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("draft", type=Path)
    parser.add_argument("corrected", type=Path)
    parser.add_argument("--output", type=Path, default=Path("lora_train_candidates.jsonl"))
    args = parser.parse_args()
    paths = (args.source, args.draft, args.corrected)
    if len({path.suffix.lower() for path in paths}) != 1:
        parser.error("The three files must use the same format")
    try:
        candidates, skipped = extract_candidates(*(read_blocks(path) for path in paths))
        with args.output.open("x", encoding="utf-8") as stream:
            for item in candidates:
                stream.write(json.dumps(item, ensure_ascii=False) + "\n")
    except (ValueError, FileExistsError) as error:
        parser.error(str(error))
    print(json.dumps({"candidates": len(candidates), "skipped": skipped, "output": str(args.output)},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
