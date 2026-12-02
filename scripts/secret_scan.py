"""
Repository secret scanner for Matibhrom (S1 remediation).

Scans tracked and workspace files (excluding .env, .git, binary artifacts)
for live API key patterns and verifies .gitignore / .dockerignore hygiene.
"""

from __future__ import annotations

import argparse
import re
import sys
import zipfile
from pathlib import Path

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("OpenRouter API key", re.compile(r"sk-or-v1-[A-Za-z0-9]{20,}")),
    ("OpenAI API key", re.compile(r"\bsk-(?:proj-[A-Za-z0-9_-]{32,}|[A-Za-z0-9]{40,})")),
    ("HuggingFace token", re.compile(r"\bhf_[A-Za-z0-9]{20,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b")),
    ("GitHub PAT", re.compile(r"\bghp_[A-Za-z0-9]{30,}\b")),
    ("AWS Access Key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
]

SKIP_DIRS = {
    ".git",
    ".venv",
    "__pycache__",
    ".pytest_cache",
    "build_tree",
    "dist",
    "build",
}

SKIP_EXTS = {
    ".png", ".jpg", ".jpeg", ".pdf", ".ttf", ".otf", ".woff", ".woff2",
    ".db", ".sqlite", ".sqlite3", ".faiss", ".bin", ".pt", ".safetensors",
    ".pyc", ".pyo", ".pyd", ".exe", ".dll",
}

EXEMPT_FILENAMES = {".env"}


def scan_tree(root: str | Path = ".") -> list[str]:
    """Scan workspace tree and return human-readable violation messages."""
    root_path = Path(root).resolve()
    findings: list[str] = []

    # 1. Verify .gitignore & .dockerignore exclude .env
    for ignore_name in (".gitignore", ".dockerignore"):
        ignore_path = root_path / ignore_name
        if not ignore_path.exists():
            findings.append(f"Missing {ignore_name} (must exclude .env)")
        else:
            lines = {ln.strip() for ln in ignore_path.read_text(encoding="utf-8").splitlines()}
            if ".env" not in lines:
                findings.append(f"{ignore_name} does not exclude .env")

    # 2. Walk workspace text files
    for path in root_path.rglob("*"):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if not path.is_file():
            continue
        if path.name in EXEMPT_FILENAMES:
            continue

        rel = path.relative_to(root_path)

        # Inspect zip archives for accidental .env / tokens inclusion
        if path.suffix.lower() == ".zip":
            try:
                with zipfile.ZipFile(path, "r") as zf:
                    for member in zf.namelist():
                        base = Path(member).name
                        if base == ".env" or base == "annotation_tokens.json":
                            findings.append(f"Sensitive file '{member}' bundled inside {rel}")
            except zipfile.BadZipFile:
                pass
            continue

        if path.suffix.lower() in SKIP_EXTS:
            continue

        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue

        for label, pattern in SECRET_PATTERNS:
            for match in pattern.finditer(text):
                # Do not log the secret value itself; report only path & line number
                line_no = text[: match.start()].count("\n") + 1
                findings.append(f"{label} pattern detected in {rel}:{line_no}")

    return findings


def main() -> None:
    parser = argparse.ArgumentParser(description="Scan Matibhrom repository for leaked secrets.")
    parser.add_argument("--root", default=".", help="Repository root path")
    args = parser.parse_args()

    findings = scan_tree(args.root)
    if findings:
        print("SECRET SCAN FAILED:")
        for f in findings:
            print(f"  - {f}")
        sys.exit(1)

    print("[SECRET-SCAN PASSED] Zero secrets or packaging exposures found.")


if __name__ == "__main__":
    main()
