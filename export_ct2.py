"""Export a local T5 checkpoint to CTranslate2, optionally merging LoRA."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from ctranslate2.converters import TransformersConverter
from transformers import AutoModelForSeq2SeqLM, AutoTokenizer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, type=Path)
    parser.add_argument("--adapter", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--quantization", choices=("int8", "int16", "float32"), default="int8")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("--output must point to a new directory")
    if not (args.model / "model.safetensors").is_file():
        parser.error("--model must point to a local checkpoint")
    tokenizer = AutoTokenizer.from_pretrained(args.model, local_files_only=True)
    with TemporaryDirectory() as temporary:
        model_path = args.model
        if args.adapter:
            from peft import PeftModel

            base = AutoModelForSeq2SeqLM.from_pretrained(args.model, local_files_only=True, use_safetensors=True)
            adapted = PeftModel.from_pretrained(base, args.adapter, local_files_only=True)
            merged = adapted.merge_and_unload(safe_merge=True)
            model_path = Path(temporary)
            merged.save_pretrained(model_path)
            tokenizer.save_pretrained(model_path)
            del base, adapted, merged
        TransformersConverter(str(model_path)).convert(str(args.output), quantization=args.quantization)
        tokenizer.save_pretrained(args.output)


if __name__ == "__main__":
    main()
