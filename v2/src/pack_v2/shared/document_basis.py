"""Stable fingerprints for read-only print snapshots, without wall-clock timestamps."""

import hashlib
import json


def document_basis(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, default=str, ensure_ascii=True).encode()
    ).hexdigest()
