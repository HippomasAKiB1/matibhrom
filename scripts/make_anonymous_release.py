"""
Create a scrubbed anonymous release copy for double-blind peer review (S3).

Copies source code, configs (excluding secrets/tokens), data, paper, and tests
to an output directory while stripping identifying names, GitHub URLs, lab names,
and local workstation paths.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

DEFAULT_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"https?://github\.com/HippomasAKiB1/matibhrom(?:\.git)?", re.IGNORECASE), "https://anonymous.4open.science/r/matibhrom-anon"),
    (re.compile(r"\bHippomasAKiB1\b", re.IGNORECASE), "[ANONYMOUS_AUTHOR]"),
    (re.compile(r"\bAkib Hasan Pyil\b", re.IGNORECASE), "[ANONYMOUS_AUTHOR_1]"),
    (re.compile(r"\bAKIB HASAN\b", re.IGNORECASE), "[ANONYMOUS_AUTHOR_1]"),
    (re.compile(r"\bAbu Saleh Mohammad Jaeef\b", re.IGNORECASE), "[ANONYMOUS_AUTHOR_2]"),
    (re.compile(r"\bShibli Nomani Sabit\b", re.IGNORECASE), "[ANONYMOUS_AUTHOR_3]"),
    (re.compile(r"\bS M Asif Hossain\b", re.IGNORECASE), "[ANONYMOUS_SUPERVISOR]"),
    (re.compile(r"\bTeam Turtlers\b", re.IGNORECASE), "[ANONYMOUS_TEAM]"),
    (re.compile(r"\bELITE Research Lab(?: LLC)?\b", re.IGNORECASE), "[ANONYMOUS_LAB]"),
    (re.compile(r"akibhasankp1245@gmail\.com", re.IGNORECASE), "anonymous@example.org"),
    (re.compile(r"[A-Za-z]:\\+Users\\+AKiB[^\s\"'`,;)]*", re.IGNORECASE), "/workspace/user"),
    (re.compile(r"[A-Za-z]:/+Users/+AKiB[^\s\"'`,;)]*", re.IGNORECASE), "/workspace/user"),
    (re.compile(r"[A-Za-z]:\\+ELITE Research Lab[^\s\"'`,;)]*", re.IGNORECASE), "/workspace/matibhrom"),
    (re.compile(r"[A-Za-z]:/+ELITE Research Lab[^\s\"'`,;)]*", re.IGNORECASE), "/workspace/matibhrom"),
    (re.compile(r"D:\\+GG\\+MikTex?[^\s\"'`,;)]*", re.IGNORECASE), "/usr/local/texlive/bin"),
    (re.compile(r"D:/GG/MikTex?[^\s\"'`,;)]*", re.IGNORECASE), "/usr/local/texlive/bin"),
    (re.compile(r"\bsabit\b", re.IGNORECASE), "annotator_a"),
    (re.compile(r"\bJaeef\b", re.IGNORECASE), "annotator_b"),
    (re.compile(r"\bakib\b", re.IGNORECASE), "annotator_c"),
]

EXCLUDED_TOP_LEVEL = {
    ".git",
    ".env",
    ".venv",
    ".pytest_cache",
    ".vscode",
    "outputs",
    "revision_audit",
    "internal_ai_notes",
    "dist",
    "build",
    "matibhrom.zip",
    "__pycache__",
}

EXCLUDED_REL_PATHS = {
    "configs/annotation_tokens.json",
    "paper/matibhrom_manuscript.zip",
    "scripts/make_anonymous_release.py",
}

TEXT_EXTS = {
    ".py", ".md", ".txt", ".tex", ".bib", ".sty", ".bst", ".yaml", ".yml",
    ".json", ".jsonl", ".csv", ".toml", ".sh", ".dockerignore", ".gitignore",
    ".latexmkrc",
}


def scrub_text(text: str) -> str:
    for pattern, repl in DEFAULT_PATTERNS:
        text = pattern.sub(repl, text)
    return text


def build_anonymous_release(src_root: str | Path, dest_root: str | Path) -> list[Path]:
    src = Path(src_root).resolve()
    dest = Path(dest_root).resolve()
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)

    written: list[Path] = []
    for path in src.rglob("*"):
        rel = path.relative_to(src)
        rel_posix = rel.as_posix()
        if rel.parts[0] in EXCLUDED_TOP_LEVEL:
            continue
        if any(part in {"__pycache__", ".pytest_cache", ".git"} or part.endswith(".egg-info") for part in rel.parts):
            continue
        if rel_posix in EXCLUDED_REL_PATHS:
            continue
        if path.is_dir():
            continue

        out_path = dest / rel
        out_path.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix.lower() in TEXT_EXTS or path.name in {"Makefile", "Dockerfile", "Dockerfile.gpu", ".latexmkrc"}:
            content = path.read_text(encoding="utf-8", errors="ignore")
            out_path.write_text(scrub_text(content), encoding="utf-8")
        else:
            shutil.copy2(path, out_path)
        written.append(out_path)
    return written


def verify_anonymous_release(dest_root: str | Path) -> list[str]:
    dest = Path(dest_root).resolve()
    forbidden = [
        "HippomasAKiB1",
        "Akib Hasan Pyil",
        "Abu Saleh Mohammad Jaeef",
        "Shibli Nomani Sabit",
        "ELITE Research Lab",
        "akibhasankp1245",
        "Users\\AKiB",
        "Users/AKiB",
        "GG\\MikTex",
    ]
    leaks: list[str] = []
    for path in dest.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix.lower() not in TEXT_EXTS and path.name not in {"Makefile", "Dockerfile", "Dockerfile.gpu"}:
            continue
        txt = path.read_text(encoding="utf-8", errors="ignore")
        for term in forbidden:
            if term.lower() in txt.lower():
                leaks.append(f"{path.relative_to(dest)}: contains {term!r}")
    return leaks


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate anonymized submission copy of Matibhrom.")
    parser.add_argument("--src", default=".", help="Source repo root")
    parser.add_argument("--dest", default="dist/anonymous_release", help="Destination directory")
    args = parser.parse_args()

    written = build_anonymous_release(args.src, args.dest)
    leaks = verify_anonymous_release(args.dest)
    if leaks:
        print("ANONYMOUS RELEASE CHECK FAILED:")
        for leak in leaks:
            print(f"  - {leak}")
        sys.exit(1)

    print(f"[OK] Anonymous release created at {args.dest} ({len(written)} files, 0 leaks).")


if __name__ == "__main__":
    main()
