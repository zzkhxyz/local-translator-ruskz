"""Download and verify the exact base-model files used by this release."""

import argparse
from hashlib import file_digest
from pathlib import Path
import shutil
from urllib.request import urlopen

REVISION = "74990263b0113cd18243a4fd322db719f876b875"
BASE = f"https://huggingface.co/deepvk/kazRush-ru-kk/resolve/{REVISION}"
FILES = {
    "config.json": "61de72600e0f1d26b973cd755d62c169dc5752b835f792818f84119e52d9e2be",
    "generation_config.json": "63acc06ff89f689e575d877bf5d80a6f45093ed683463b772728ab5329e38c0e",
    "special_tokens_map.json": "80f4c6c5cf3867d7669ff8aa8f6aebb8a7499322e62d7faae06262d6014edd61",
    "spiece.model": "377110f5fc7b44c69c6edbf6b0f2638fdb4398a6a942535cb323ca3b41cb99b0",
    "tokenizer_config.json": "ad8239418e5c3ba17a2e42ce081aac37727039e1d5f7d96808a03092d3ccae87",
    "tokenizer.json": "d9555d6734c281e9aa959727e641e32a6c5f4a0088ec4d246fbc965a2dc6144d",
    "model.safetensors": "c76de487e8e2a6007287b2ebc33b86729cf1bcf3d574edca1f78058cedcd178e",
}


def sha256(path):
    with path.open("rb") as file:
        return file_digest(file, "sha256").hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=Path("model"))
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    if not args.verify_only:
        args.directory.mkdir(parents=True, exist_ok=True)
    for name, expected in FILES.items():
        target = args.directory / name
        if target.is_file() and sha256(target) == expected:
            print(f"Verified {name}", flush=True)
            continue
        if args.verify_only:
            parser.exit(1, f"Missing or invalid file: {name}\n")
        partial = target.with_suffix(target.suffix + ".part")
        print(f"Downloading {name}", flush=True)
        try:
            with urlopen(f"{BASE}/{name}", timeout=60) as response, partial.open("wb") as file:
                shutil.copyfileobj(response, file, length=1024 * 1024)
            if sha256(partial) != expected:
                raise ValueError(f"SHA-256 mismatch: {name}")
            partial.replace(target)
        finally:
            partial.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
