"""Train and evaluate an offline RU→KK LoRA adapter."""

import argparse
import json
from pathlib import Path
import random
import re
from time import perf_counter

from peft import LoraConfig, TaskType, get_peft_model
from sacrebleu import corpus_chrf
import torch
from transformers import AutoModelForSeq2SeqLM, AutoTokenizer

from translation import normalize_kazakh, protected_fields


def load_dataset(path):
    dataset = json.loads(path.read_text(encoding="utf-8-sig"))
    train = dataset["train"]
    evaluation = dataset["eval"]
    if not train or not evaluation:
        raise ValueError("Training and evaluation sets must both be nonempty.")
    train_text = {" ".join(source.casefold().split()) for source, _ in train}
    eval_text = {" ".join(row["ru"].casefold().split()) for row in evaluation}
    if train_text & eval_text or len(eval_text) != len(evaluation):
        raise ValueError("Evaluation texts must be unique and excluded from training.")
    return train, evaluation


def evaluate(model, tokenizer, dataset, device):
    model.eval()
    rows = []
    started = perf_counter()
    with torch.inference_mode():
        for offset in range(0, len(dataset), 4):
            batch = dataset[offset:offset + 4]
            inputs = tokenizer([row["ru"] for row in batch], padding=True, return_tensors="pt").to(device)
            tokens = model.generate(**inputs, num_beams=2, max_new_tokens=160)
            for row, output in zip(batch, tokenizer.batch_decode(tokens, skip_special_tokens=True), strict=True):
                output = normalize_kazakh(output)
                missing = [pattern for pattern in row["must"] if not re.search(pattern, output, re.IGNORECASE)]
                invented = [pattern for pattern in row.get("forbid", []) if re.search(pattern, output, re.IGNORECASE)]
                fields_ok = protected_fields(row["ru"]) == protected_fields(output)
                rows.append({"ru": row["ru"], "reference": row["kk"], "output": output,
                             "missing_checks": missing, "forbidden_matches": invented, "fields_ok": fields_ok})
    return {
        "chrf": round(corpus_chrf([row["output"] for row in rows], [[row["reference"] for row in rows]]).score, 2),
        "checks_passed": sum(not row["missing_checks"] and not row["forbidden_matches"] and row["fields_ok"] for row in rows),
        "forbidden_triggered": sum(bool(row["forbidden_matches"]) for row in rows),
        "fields_passed": sum(row["fields_ok"] for row in rows),
        "seconds": round(perf_counter() - started, 2),
        "rows": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, type=Path)
    parser.add_argument("--data", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--device", choices=["cpu", "cuda"], default="cpu")
    parser.add_argument("--steps", type=int, default=26)
    parser.add_argument("--learning-rate", type=float, default=1e-4)
    args = parser.parse_args()
    if args.steps < 1:
        parser.error("--steps must be at least 1")
    if args.output.exists():
        parser.error("--output must point to a new directory")
    train, evaluation = load_dataset(args.data)
    random.seed(47)
    torch.manual_seed(47)
    torch.set_num_threads(2)
    tokenizer = AutoTokenizer.from_pretrained(args.model, local_files_only=True)
    model = AutoModelForSeq2SeqLM.from_pretrained(
        args.model, local_files_only=True, use_safetensors=True,
    ).to(args.device)
    baseline = evaluate(model, tokenizer, evaluation, args.device)
    print("Baseline", {key: value for key, value in baseline.items() if key != "rows"}, flush=True)
    adapter = get_peft_model(model, LoraConfig(
        task_type=TaskType.SEQ_2_SEQ_LM, r=4, lora_alpha=8, lora_dropout=0.05,
        target_modules=["q", "v"],
    ))
    adapter.print_trainable_parameters()
    optimizer = torch.optim.AdamW(
        [parameter for parameter in adapter.parameters() if parameter.requires_grad],
        lr=args.learning_rate,
    )
    started = perf_counter()
    order = list(range(len(train)))
    losses = []
    adapter.train()
    for step in range(args.steps):
        if step % len(order) == 0:
            random.shuffle(order)
        source, target = train[order[step % len(order)]]
        inputs = tokenizer(source, return_tensors="pt").to(args.device)
        labels = tokenizer(text_target=target, return_tensors="pt").input_ids.to(args.device)
        if max(inputs.input_ids.shape[1], labels.shape[1]) > 256:
            raise ValueError("Split training examples longer than 256 tokens before training.")
        optimizer.zero_grad(set_to_none=True)
        loss = adapter(**inputs, labels=labels, use_cache=False).loss
        if not torch.isfinite(loss):
            raise RuntimeError("Training stopped because loss is not finite.")
        loss.backward()
        torch.nn.utils.clip_grad_norm_(optimizer.param_groups[0]["params"], 1.0)
        optimizer.step()
        losses.append(round(loss.item(), 4))
        if (step + 1) % 5 == 0 or step + 1 == args.steps:
            print(f"Step {step + 1}/{args.steps}, loss {losses[-1]:.4f}", flush=True)
    training_seconds = round(perf_counter() - started, 2)
    adapted = evaluate(adapter, tokenizer, evaluation, args.device)
    print("Adapted", {key: value for key, value in adapted.items() if key != "rows"}, flush=True)
    args.output.mkdir(parents=True)
    adapter.save_pretrained(args.output / "adapter")
    report = {"train_examples": len(train), "eval_examples": len(evaluation),
              "steps": args.steps, "training_seconds": training_seconds,
              "baseline": baseline, "adapted": adapted, "losses": losses}
    (args.output / "evaluation.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
