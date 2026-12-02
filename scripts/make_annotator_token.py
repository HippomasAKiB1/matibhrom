"""
Provision a random annotation token and store only its salted PBKDF2-HMAC-SHA256
hash in configs/annotation_tokens.json (S2 remediation).

Usage:
    python scripts/make_annotator_token.py --annotator-id annotator_1 --role annotator
    python scripts/make_annotator_token.py --annotator-id adjudicator_1 --role adjudicator
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.annotation.auth import hash_token


def add_token_entry(
    annotator_id: str,
    role: str = "annotator",
    tokens_path: str | Path = "configs/annotation_tokens.json",
) -> str:
    """Generate a high-entropy random token, write only its salted hash to
    `tokens_path`, and return the plaintext token once for distribution."""
    if role not in ("annotator", "adjudicator"):
        raise ValueError(f"Invalid role {role!r}; must be 'annotator' or 'adjudicator'.")

    path = Path(tokens_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    data: dict = {"tokens": []}
    if path.exists():
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict) and isinstance(loaded.get("tokens"), list):
            data = loaded

    token = secrets.token_urlsafe(32)
    entry = {
        "annotator_id": annotator_id,
        "role": role,
        "token_hash": hash_token(token),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    # Replace prior entries for same annotator_id or append cleanly
    data["tokens"] = [e for e in data.get("tokens", []) if e.get("annotator_id") != annotator_id]
    data["tokens"].append(entry)

    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return token


def main() -> None:
    parser = argparse.ArgumentParser(description="Create a salted hashed annotator token.")
    parser.add_argument("--annotator-id", required=True, help="Unique human annotator ID")
    parser.add_argument("--role", default="annotator", choices=["annotator", "adjudicator"])
    parser.add_argument("--tokens", default="configs/annotation_tokens.json")
    args = parser.parse_args()

    plaintext = add_token_entry(args.annotator_id, role=args.role, tokens_path=args.tokens)
    print(f"Provisioned token for {args.annotator_id} (role={args.role}).")
    print("Store this token securely — it is NOT saved in plaintext and will not be shown again:")
    print(f"  {plaintext}")


if __name__ == "__main__":
    main()
