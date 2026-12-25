"""Check the production pipeline before promoting an adapter or CTranslate2 export."""

import argparse
import gc
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from time import perf_counter

from sacrebleu import corpus_chrf


ROOT = Path(__file__).resolve().parent


def run_suite(rows, *, adapter=None, ct2=None):
    from translation import load_engine, protected_fields, translate_paragraphs
    from technical_text import split_numbered_line

    for key, value in (("TRANSLATOR_ADAPTER", adapter), ("TRANSLATOR_CT2_MODEL", ct2)):
        if value is not None:
            os.environ[key] = str(value.resolve())
        else:
            os.environ.pop(key, None)
    # Without an explicit export the baseline must not pick up the sibling "-ct2" folder.
    if ct2 is None:
        os.environ["TRANSLATOR_BACKEND"] = "pytorch"
    else:
        os.environ.pop("TRANSLATOR_BACKEND", None)
    load_engine.cache_clear()
    gc.collect()
    started = perf_counter()
    load_engine()
    loaded = perf_counter()
    reviews = {}
    sources = [row["ru"] for row in rows]
    outputs = translate_paragraphs(sources, sentencewise=True, review=reviews)
    elapsed = perf_counter() - loaded
    metrics = []
    for index, (row, output) in enumerate(zip(rows, outputs, strict=True)):
        prefix, _ = split_numbered_line(row["ru"])
        metrics.append({
            "ru": row["ru"], "output": output,
            "fields_ok": protected_fields(row["ru"]) == protected_fields(output),
            "prefix_ok": output.startswith(prefix),
            "missing": [pattern for pattern in row["must"] if not re.search(pattern, output, re.IGNORECASE)],
            "forbidden": [pattern for pattern in row.get("forbid", []) if re.search(pattern, output, re.IGNORECASE)],
            "review": reviews.get(index),
        })
    return {"load_seconds": round(loaded - started, 2), "translation_seconds": round(elapsed, 2),
            "rows": metrics}


def case_passed(row):
    return row["fields_ok"] and row["prefix_ok"] and not (row["missing"] or row["forbidden"] or row["review"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, type=Path)
    parser.add_argument("--holdout", type=Path, default=ROOT / "training-faithfulness.json")
    candidate = parser.add_mutually_exclusive_group(required=True)
    candidate.add_argument("--adapter", type=Path)
    candidate.add_argument("--ct2", type=Path)
    parser.add_argument("--baseline-adapter", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests"], cwd=ROOT, check=True)
    os.environ["TRANSLATOR_MODEL"] = str(args.model.resolve())
    technical = json.loads((ROOT / "technical-validation.json").read_text(encoding="utf-8"))
    holdout = json.loads(args.holdout.read_text(encoding="utf-8-sig"))["eval"]
    if not holdout:
        parser.error("A nonempty holdout is required")
    rows = technical + holdout
    baseline = run_suite(rows, adapter=args.baseline_adapter)
    candidate = run_suite(rows, adapter=args.adapter, ct2=args.ct2)
    length = len(technical)
    for result in (baseline, candidate):
        result["technical_passed"] = sum(map(case_passed, result["rows"][:length]))
        result["holdout_passed"] = sum(map(case_passed, result["rows"][length:]))
        result["holdout_chrf"] = round(corpus_chrf(
            [row["output"] for row in result["rows"][length:]], [[row["kk"] for row in holdout]],
        ).score, 2)
    regressions = [index + 1 for index, (old, new) in enumerate(
        zip(baseline["rows"][length:], candidate["rows"][length:], strict=True)
    ) if (case_passed(old) and not case_passed(new)) or (old["fields_ok"] and not new["fields_ok"])]
    passed = (candidate["technical_passed"] == length and not regressions
              and candidate["holdout_chrf"] >= baseline["holdout_chrf"])
    report = {"passed": passed, "technical_cases": length, "holdout_cases": len(holdout),
              "holdout_regressions": regressions, "baseline": baseline, "candidate": candidate}
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
    print(f"{'PASS' if passed else 'FAIL'}: {args.output}")
    raise SystemExit(0 if passed else 1)


if __name__ == "__main__":
    main()
