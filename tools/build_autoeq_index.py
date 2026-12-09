#!/usr/bin/env python3
"""Build the compact local AutoEq model index from upstream results/INDEX.md."""
import argparse
import json
from pathlib import Path
import tempfile
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.autoeq import AUTOEQ_COMMIT, AUTOEQ_REPOSITORY, parse_index_markdown


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("index", type=Path, help="Pinned AutoEq results/INDEX.md")
    parser.add_argument("output", type=Path, help="Generated JSON path")
    args = parser.parse_args()
    profiles = parse_index_markdown(args.index.read_text(encoding="utf-8"))
    payload = {
        "repository": AUTOEQ_REPOSITORY,
        "commit": AUTOEQ_COMMIT,
        "license": "MIT",
        "profiles": profiles,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=args.output.parent, delete=False) as temp:
        json.dump(payload, temp, ensure_ascii=False, separators=(",", ":"))
        temp.write("\n")
        temp_path = Path(temp.name)
    temp_path.replace(args.output)
    print(f"generated {len(profiles)} profiles to {args.output}")


if __name__ == "__main__":
    main()
