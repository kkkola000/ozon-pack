"""SQLite is opened read-only; all reads share a consistent transaction snapshot."""

import base64
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from pack_v2.shared.errors import DomainError
from pack_v2.shared.gs1 import parse

TABLES = (
    "users",
    "accounts",
    "products",
    "product_links",
    "product_link_skips",
    "product_sets",
    "product_set_items",
    "postings",
    "yandex_orders",
    "avito_orders",
    "sticker_orders",
    "sticker_aliases",
    "sticker_versions",
    "marking_orders",
    "marking_codes",
    "marking_registry",
    "marking_releases",
    "shipped_items",
    "events",
    "return_acts",
    "returns",
    "yandex_returns",
    "kv",
)


def encoded(value):
    if isinstance(value, bytes):
        return {"base64": base64.b64encode(value).decode()}
    raise TypeError("Unsupported SQLite value")


class Source:
    def __init__(self, path, secret=None):
        path = Path(path).resolve(strict=True)
        self.data = {}
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("BEGIN")
            if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise DomainError("Старая SQLite не прошла проверку целостности")
            names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"accounts", "products", "users"} <= names:
                raise DomainError("Не распознана база основной панели")
            conn.row_factory = sqlite3.Row
            for name in TABLES:
                query = f'SELECT * FROM "{name}"'
                if name == "sticker_versions":
                    query += " WHERE id IN (SELECT MAX(id) FROM sticker_versions GROUP BY archive_id)"
                rows = [dict(r) for r in conn.execute(query + " LIMIT 100001")] if name in names else []
                if len(rows) > 100000:
                    raise DomainError("В таблице " + name + " более 100000 строк. Требуется перенос частями")
                self.data[name] = rows
        digest = hashlib.sha256()
        for table, rows in self.data.items():
            digest.update(table.encode())
            fingerprints = sorted(
                hashlib.sha256(
                    json.dumps(r, sort_keys=True, ensure_ascii=True, default=encoded).encode()
                ).digest()
                for r in rows
            )
            for value in fingerprints:
                digest.update(value)
        self.fingerprint = digest.hexdigest()
        self.secret = secret

    def decrypt(self, value):
        raw = (value or "").strip()
        if not raw.startswith("enc:v1:"):
            return raw
        if not self.secret:
            raise DomainError("Для зашифрованных ключей и Честного знака нужен файл секрета основной панели")
        try:
            key = HKDF(
                algorithm=hashes.SHA256(), length=32, salt=None, info=b"ozon-pack account credentials v1"
            ).derive(self.secret.encode())
            blob = base64.urlsafe_b64decode(raw[7:])
            return AESGCM(key).decrypt(blob[:12], blob[12:], None).decode()
        except Exception:
            raise DomainError(
                "Не удалось расшифровать данные старой панели. Проверьте файл секрета"
            ) from None

    def code(self, value):
        raw = self.decrypt(value)
        try:
            raw = base64.b64decode(raw, validate=True).decode()
        except (ValueError, UnicodeError):
            pass
        try:
            return parse(raw).raw
        except ValueError:
            raise DomainError("Старая панель содержит неполный или повреждённый Честный знак") from None

    def rows(self, table):
        return self.data[table]
