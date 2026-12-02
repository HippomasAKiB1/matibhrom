"""
Token auth for the annotation UI (README §14.4, S2 remediation).

- Auth is required by default (`auth.enabled: true` in configs/annotation.yaml).
- Tokens live in configs/annotation_tokens.json (gitignored), storing ONLY
  salted PBKDF2-HMAC-SHA256 hashes (never plaintext tokens).
- Verification uses `hmac.compare_digest` and tracks failed login attempts.
- If auth is disabled, the caller (src/annotation/app.py) MUST refuse to bind
  to a non-localhost address — enforced here via `assert_safe_to_disable_auth`.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from pathlib import Path
from typing import Any

PBKDF2_ITERATIONS = 100_000
DEFAULT_MAX_LOGIN_ATTEMPTS = 5


class AuthError(Exception):
    """Raised when a token is missing, invalid, rate-limited, or auth config is unsafe."""


def hash_token(token: str, salt: str | None = None, iterations: int = PBKDF2_ITERATIONS) -> str:
    """Hash a plaintext token using salted PBKDF2-HMAC-SHA256."""
    if not token:
        raise ValueError("Cannot hash an empty token")
    if salt is None:
        salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        token.encode("utf-8"),
        salt.encode("utf-8"),
        iterations,
    ).hex()
    return f"pbkdf2_sha256${iterations}${salt}${digest}"


def verify_token_hash(token: str, stored_hash: str) -> bool:
    """Verify `token` against a stored salted hash using constant-time compare."""
    if not token or not stored_hash:
        return False
    parts = stored_hash.split("$")
    if parts[0] == "pbkdf2_sha256" and len(parts) == 4:
        _, iter_str, salt, expected_hex = parts
        try:
            iterations = int(iter_str)
        except ValueError:
            return False
        computed = hashlib.pbkdf2_hmac(
            "sha256",
            token.encode("utf-8"),
            salt.encode("utf-8"),
            iterations,
        ).hex()
        return hmac.compare_digest(computed, expected_hex)
    if parts[0] == "sha256" and len(parts) == 3:
        _, salt, expected_hex = parts
        computed = hashlib.sha256(f"{salt}:{token}".encode("utf-8")).hexdigest()
        return hmac.compare_digest(computed, expected_hex)
    return False


def _is_hashed_secret(value: str) -> bool:
    return value.startswith("pbkdf2_sha256$") or value.startswith("sha256$")


def load_tokens(tokens_path: str | Path = "configs/annotation_tokens.json") -> list[dict[str, str]]:
    """Load hashed token records from JSON.

    Supports both:
    - {"tokens": [{"token_hash": "...", "annotator_id": "...", "role": "..."}]}
    - {"<salted_hash>": {"annotator_id": "...", "role": "..."}} (or string annotator_id)

    Rejects plaintext token entries (missing salted hash prefix).
    """
    path = Path(tokens_path)
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise AuthError(f"{tokens_path} must be a JSON object")

    records: list[dict[str, str]] = []
    if "tokens" in data:
        raw_list = data["tokens"]
        if not isinstance(raw_list, list):
            raise AuthError(f"{tokens_path} 'tokens' field must be a list")
        for entry in raw_list:
            if not isinstance(entry, dict):
                raise AuthError("Token entry must be a JSON object")
            th = str(entry.get("token_hash", ""))
            if not _is_hashed_secret(th):
                raise AuthError(
                    "Plaintext tokens are forbidden in annotation_tokens.json. "
                    "Use scripts/make_annotator_token.py to generate salted hashes."
                )
            records.append(
                {
                    "token_hash": th,
                    "annotator_id": str(entry.get("annotator_id", "")),
                    "role": str(entry.get("role", "annotator")),
                }
            )
        return records

    for key, val in data.items():
        if key.startswith("_"):
            continue
        if not _is_hashed_secret(key):
            raise AuthError(
                "Plaintext token detected in annotation_tokens.json. "
                "Use scripts/make_annotator_token.py to store salted hashes only."
            )
        if isinstance(val, dict):
            records.append(
                {
                    "token_hash": key,
                    "annotator_id": str(val.get("annotator_id", "")),
                    "role": str(val.get("role", "annotator")),
                }
            )
        else:
            records.append(
                {
                    "token_hash": key,
                    "annotator_id": str(val),
                    "role": "annotator",
                }
            )
    return records


def registered_annotator_ids(tokens_path: str | Path = "configs/annotation_tokens.json") -> set[str]:
    """Return all annotator_id values present in the token registry."""
    return {rec["annotator_id"] for rec in load_tokens(tokens_path) if rec.get("annotator_id")}


def authenticate_with_role(
    token: str | None,
    auth_config: dict[str, Any],
    tokens_path: str | Path = "configs/annotation_tokens.json",
    *,
    failed_attempts: int = 0,
    max_attempts: int = DEFAULT_MAX_LOGIN_ATTEMPTS,
) -> tuple[str, str]:
    """Validate `token` against salted hashes in `tokens_path` and return
    (annotator_id, role). Raises AuthError on failure or lockout."""
    if failed_attempts >= max_attempts:
        raise AuthError(
            f"Too many failed login attempts ({failed_attempts}/{max_attempts}). Login locked."
        )

    if not auth_config.get("enabled", True):
        raise AuthError(
            "Auth is disabled in configs/annotation.yaml (auth.enabled: false). "
            "Per README §14.4, the UI must refuse to bind to a non-localhost "
            "address in this mode — see assert_safe_to_disable_auth()."
        )

    provider = auth_config.get("provider", "token")
    if provider != "token":
        raise AuthError(f"Unsupported auth provider: {provider!r} (only 'token' is implemented)")

    if not token:
        raise AuthError("No token provided.")

    records = load_tokens(tokens_path)
    if not records:
        raise AuthError(
            f"No tokens provisioned in {tokens_path}. Generate tokens with "
            "scripts/make_annotator_token.py before annotators can log in."
        )

    matched: dict[str, str] | None = None
    # Scan all entries to avoid short-circuit timing leaks on entry index.
    for rec in records:
        if verify_token_hash(token, rec["token_hash"]):
            matched = rec

    if matched is None or not matched.get("annotator_id"):
        raise AuthError("Invalid token.")

    return matched["annotator_id"], matched.get("role", "annotator")


def authenticate(
    token: str | None,
    auth_config: dict[str, Any],
    tokens_path: str | Path = "configs/annotation_tokens.json",
    *,
    failed_attempts: int = 0,
    max_attempts: int = DEFAULT_MAX_LOGIN_ATTEMPTS,
) -> str:
    """Validate `token` and return resolved annotator_id (backward-compatible)."""
    annotator_id, _ = authenticate_with_role(
        token,
        auth_config,
        tokens_path,
        failed_attempts=failed_attempts,
        max_attempts=max_attempts,
    )
    return annotator_id


def require_adjudicator(role: str) -> None:
    """Enforce that only adjudicator role can access the adjudication view."""
    if role != "adjudicator":
        raise AuthError(
            f"Access denied: role {role!r} cannot access the adjudication view (requires 'adjudicator')."
        )


def assert_safe_to_disable_auth(bind_address: str, auth_config: dict[str, Any]) -> None:
    """Per README §14.4: if auth.enabled is false, refuse to bind to
    anything other than localhost. Call this before starting the server."""
    if auth_config.get("enabled", True):
        return  # auth is on; no restriction needed

    localhost_hosts = {"127.0.0.1", "localhost", "::1"}
    host = bind_address.split(":")[0]
    if host not in localhost_hosts:
        raise AuthError(
            f"Refusing to bind the annotation UI to {bind_address!r} with auth "
            f"disabled — this would expose it on the network with no auth layer. "
            f"Either set auth.enabled: true in configs/annotation.yaml, or bind "
            f"to localhost only."
        )
