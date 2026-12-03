"""One-way password upgrade; imported PBKDF2 hashes are never used for new passwords."""

import hashlib
import hmac


def valid_hash(stored):
    try:
        kind, rounds, salt, digest = stored.split("$")
        return (
            kind == "pbkdf2_sha256"
            and 100000 <= int(rounds) <= 1000000
            and len(bytes.fromhex(salt)) == 16
            and len(bytes.fromhex(digest)) == 32
        )
    except (AttributeError, ValueError, TypeError):
        return False


def verify(stored, password):
    if not valid_hash(stored):
        return False
    _, rounds, salt, digest = stored.split("$")
    return hmac.compare_digest(
        hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(rounds)),
        bytes.fromhex(digest),
    )
