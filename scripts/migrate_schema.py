"""
Schema migration for Matibhrom JSONL records (README §9.1, I1 remediation).

Every JSONL record carries `schema_version`. On startup, the runner and
validator require all input records to match the current `SCHEMA_VERSION`
(src/schema_version.py).

Changelog:
- 1.0.0 -> 1.1.0:
  - Extended `Annotation.labeler_type` to `Literal["human", "llm", "rule"]`.
  - Any rule-generated record previously stamped as `human` (`human_expert_1`,
    `expert_evaluator`, or matching gold-verified rule notes) is corrected to
    `labeler_type="rule"`, `verified_by_human=False`,
    `annotator_id="rule:substring_v1"`.

Usage:
    python scripts/migrate_schema.py check data/dummy/items.jsonl
    python scripts/migrate_schema.py migrate data/dummy/items.jsonl \
        --record-type item --output data/dummy/items.migrated.jsonl
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.schema import (
    Adjudication,
    Annotation,
    CorpusPassage,
    Evidence,
    Generation,
    Item,
    RetrievalLog,
)
from src.schema_version import SCHEMA_VERSION
from src.validate_data import load_jsonl

RECORD_TYPES = {
    "item": Item,
    "evidence": Evidence,
    "corpus": CorpusPassage,
    "generation": Generation,
    "retrieval_log": RetrievalLog,
    "annotation": Annotation,
    "adjudication": Adjudication,
}

FABRICATED_HUMAN_IDS = {"human_expert_1", "expert_evaluator"}


def _bump_version_1_0_to_1_1(record: dict) -> dict:
    updated = dict(record)
    updated["schema_version"] = "1.1.0"
    return updated


def _migrate_annotation_1_0_to_1_1(record: dict) -> dict:
    updated = dict(record)
    updated["schema_version"] = "1.1.0"
    ann_id = str(updated.get("annotator_id", ""))
    notes = str(updated.get("notes", ""))
    is_rule_stamped_human = (
        ann_id in FABRICATED_HUMAN_IDS
        or ann_id.startswith("rule:")
        or "gold-verified" in notes.lower()
    )
    if is_rule_stamped_human:
        updated["labeler_type"] = "rule"
        updated["verified_by_human"] = False
        if ann_id in FABRICATED_HUMAN_IDS or not ann_id.startswith("rule:"):
            updated["annotator_id"] = "rule:substring_v1"
        updated["notes"] = f"Migrated from {ann_id} (automated rule matcher, non-human)"
    return updated


MIGRATIONS: dict[str, dict[str, "callable"]] = {
    "item": {"1.0.0": _bump_version_1_0_to_1_1},
    "evidence": {"1.0.0": _bump_version_1_0_to_1_1},
    "corpus": {"1.0.0": _bump_version_1_0_to_1_1},
    "generation": {"1.0.0": _bump_version_1_0_to_1_1},
    "retrieval_log": {"1.0.0": _bump_version_1_0_to_1_1},
    "annotation": {"1.0.0": _migrate_annotation_1_0_to_1_1},
    "adjudication": {"1.0.0": _bump_version_1_0_to_1_1},
}


def migrate_record(record: dict, record_type: str, target_version: str = SCHEMA_VERSION) -> dict:
    """Apply registered migrations to `record` until it reaches `target_version`."""
    migrations_for_type = MIGRATIONS.get(record_type, {})
    seen_versions = set()
    while record.get("schema_version") != target_version:
        current = record.get("schema_version")
        if current in seen_versions:
            raise ValueError(f"Migration cycle detected for {record_type} at version {current}")
        seen_versions.add(current)

        migrate_fn = migrations_for_type.get(current)
        if migrate_fn is None:
            raise ValueError(
                f"No migration registered for {record_type} records at schema_version "
                f"{current!r} (target: {target_version!r}). Add one to MIGRATIONS "
                f"in scripts/migrate_schema.py."
            )
        record = migrate_fn(record)
    return record


def migrate_file_to_path(
    input_path: Path,
    record_type: str,
    output_path: Path,
    target_version: str = SCHEMA_VERSION,
) -> tuple[int, int]:
    """Migrate `input_path` JSONL records and validate against current schema."""
    model_cls = RECORD_TYPES[record_type]
    records = load_jsonl(input_path)
    n_migrated = 0
    n_unchanged = 0
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        for record in records:
            if record.get("schema_version") != target_version:
                record = migrate_record(record, record_type, target_version=target_version)
                n_migrated += 1
            else:
                n_unchanged += 1
            validated = model_cls.model_validate(record)
            f.write(json.dumps(validated.model_dump(), ensure_ascii=False) + "\n")
    return n_migrated, n_unchanged


def cmd_check(args: argparse.Namespace) -> None:
    records = load_jsonl(Path(args.path))
    versions = Counter(r.get("schema_version", "<missing>") for r in records)
    print(f"{len(records)} records in {args.path}")
    for version, count in sorted(versions.items()):
        marker = " (current)" if version == SCHEMA_VERSION else " (NEEDS MIGRATION)"
        print(f"  schema_version={version}: {count} records{marker}")


def cmd_migrate(args: argparse.Namespace) -> None:
    record_type = args.record_type
    if record_type not in RECORD_TYPES:
        print(f"Unknown --record-type {record_type!r}. Choose from: {sorted(RECORD_TYPES)}", file=sys.stderr)
        sys.exit(1)

    in_path = Path(args.path)
    output_path = Path(args.output) if args.output else in_path.with_suffix(".migrated.jsonl")
    if output_path.resolve() == in_path.resolve():
        print("Refusing to overwrite the input file. Pass --output to write elsewhere.", file=sys.stderr)
        sys.exit(1)

    n_migrated, n_unchanged = migrate_file_to_path(in_path, record_type, output_path)
    print(
        f"Wrote {n_migrated + n_unchanged} records to {output_path} "
        f"({n_migrated} migrated, {n_unchanged} already current)."
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    check_parser = sub.add_parser("check", help="Report schema_version distribution in a JSONL file")
    check_parser.add_argument("path")
    check_parser.set_defaults(func=cmd_check)

    migrate_parser = sub.add_parser("migrate", help="Migrate a JSONL file's records to the current SCHEMA_VERSION")
    migrate_parser.add_argument("path")
    migrate_parser.add_argument("--record-type", required=True, choices=sorted(RECORD_TYPES))
    migrate_parser.add_argument("--output", help="Output path (default: <path>.migrated.jsonl)")
    migrate_parser.set_defaults(func=cmd_migrate)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
