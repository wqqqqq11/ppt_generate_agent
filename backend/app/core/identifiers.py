"""Stable identifiers and content fingerprints shared across services."""

import hashlib
import json
import uuid


def new_id() -> str:
    return uuid.uuid4().hex


def fingerprint(value: dict) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def digest(data):
    return hashlib.sha256(data).hexdigest()
