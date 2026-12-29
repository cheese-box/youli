"""Build a clean, runnable Beta zip without local secrets or runtime data."""

import argparse
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
INCLUDE = (
    "app",
    "laws",
    "案例目录",
    "scripts/start_browser.py",
    "scripts/build_case_catalog.py",
    "README.md",
    "手册.md",
    "pyproject.toml",
    "uv.lock",
)


def files_for(path):
    if path.is_file():
        yield path
    elif path.is_dir():
        for item in path.rglob("*"):
            if item.is_file() and "__pycache__" not in item.parts:
                yield item


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "dist" / "youli-beta.zip")
    args = parser.parse_args()
    output = args.output if args.output.is_absolute() else ROOT / args.output
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()
    files = []
    for relative in INCLUDE:
        files.extend(files_for(ROOT / relative))
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(files):
            archive.write(path, path.relative_to(ROOT))
    print(f"Created {output} ({len(files)} files)")


if __name__ == "__main__":
    main()
