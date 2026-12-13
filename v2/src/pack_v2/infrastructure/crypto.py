"""Read historical Fernet records, write only with the current key for each purpose."""

import base64
import json
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from pydantic import SecretStr

PURPOSES = ("credentials", "orders", "marking", "instances", "documents", "printing", "assembly", "legacy")


def load_keyring(path: Path, legacy: str) -> dict[str, list[SecretStr]]:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o037:
            raise ValueError
        data = json.loads(path.read_bytes())
        if not isinstance(data, dict) or set(data) != set(PURPOSES):
            raise ValueError
        used = {base64.urlsafe_b64decode(legacy)}
        for keys in data.values():
            if not isinstance(keys, list) or not 1 <= len(keys) <= 16:
                raise ValueError
            for key in keys:
                if not isinstance(key, str):
                    raise ValueError
                Fernet(key)
                raw = base64.urlsafe_b64decode(key)
                if raw in used:
                    raise ValueError
                used.add(raw)
        return {name: [SecretStr(k) for k in keys] for name, keys in data.items()}
    except (OSError, TypeError, ValueError) as error:
        raise ValueError("Проверьте файл ключей v2, уникальность ключей и права 0600 или 0640") from error


class SecretBox:
    """Never try the legacy key for ciphertext marked with a purpose."""

    def __init__(self, key: str, *, purpose: str = "", keys=()):
        self._legacy = Fernet(key.encode("ascii"))
        self._prefix = b"pv2:" + purpose.encode("ascii") + b":"
        self._cipher = MultiFernet([Fernet(k.get_secret_value()) for k in keys]) if keys else None

    @classmethod
    def for_purpose(cls, settings, purpose: str):
        if purpose not in PURPOSES:
            raise ValueError("Неизвестное назначение ключа")
        return cls(
            settings.encryption_key.get_secret_value(),
            purpose=purpose,
            keys=settings.keyring.get(purpose, ()),
        )

    def seal(self, value: bytes) -> bytes:
        if self._cipher:
            return self._prefix + self._cipher.encrypt(value)
        return self._legacy.encrypt(value)

    def open(self, value: bytes) -> bytes:
        if value.startswith(b"pv2:"):
            if not self._cipher or not value.startswith(self._prefix):
                raise InvalidToken
            return self._cipher.decrypt(value[len(self._prefix) :])
        return self._legacy.decrypt(value)
