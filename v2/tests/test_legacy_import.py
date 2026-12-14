import base64
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from sqlalchemy import func, select
from test_ozon_reader import posting

from pack_v2.infrastructure.crypto import SecretBox
from pack_v2.integrations.public import Connections
from pack_v2.modules.catalog.models import Offer
from pack_v2.modules.catalog.public import Catalog
from pack_v2.modules.documents.public import Documents
from pack_v2.modules.identity.models import User
from pack_v2.modules.identity.public import Identity
from pack_v2.modules.legacy_import.models import LegacyImport
from pack_v2.modules.legacy_import.public import LegacyMigration, Source
from pack_v2.modules.legacy_import.source import TABLES
from pack_v2.modules.marking.models import MarkingAssignment, MarkingUnit
from pack_v2.modules.marking.public import Marking
from pack_v2.modules.orders.models import Shipment
from pack_v2.modules.orders.public import Orders
from pack_v2.modules.printing.models import PrintSettings
from pack_v2.modules.reports.models import ReportSettings
from pack_v2.modules.returns.models import ReturnSettings
from pack_v2.shared.errors import Conflict, DomainError

CODE = "010950600013435221TESTSERIAL001\x1d91ABCD\x1d92abcdefghijklmnop"
PASSWORD = "Legacy-password-123!"


def test_legacy_schema_snapshot_matches_reader(tmp_path):
    schema = Path(__file__).parents[1] / "docs/legacy-v1/schema-1.70.9.sql"
    path = tmp_path / "empty-v1.sqlite"
    conn = sqlite3.connect(path)
    try:
        conn.executescript(schema.read_text(encoding="utf-8"))
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        names.discard("sqlite_sequence")
        assert len(names) == 36
        assert set(TABLES) <= names
        assert all(conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone() == (0,) for name in names)
    finally:
        conn.close()
    assert Source(path).data == {name: [] for name in TABLES}


def old_hash(password=PASSWORD):
    salt = bytes(range(16))
    return (
        "pbkdf2_sha256$240000$"
        + salt.hex()
        + "$"
        + hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 240000).hex()
    )


@pytest.fixture
def legacy(tmp_path):
    path = tmp_path / "legacy.sqlite"
    with sqlite3.connect(path) as conn:
        conn.executescript("""
        CREATE TABLE users(id INTEGER,login TEXT,password_hash TEXT,role TEXT,active INTEGER,sections TEXT);
        CREATE TABLE accounts(id INTEGER,marketplace TEXT,title TEXT,client_id TEXT,api_key TEXT,active INTEGER);
        CREATE TABLE products(account_id INTEGER,sku TEXT,offer_id TEXT,name TEXT,image TEXT,barcodes TEXT,marking_required INTEGER,archived INTEGER);
        CREATE TABLE postings(account_id INTEGER,posting_number TEXT,raw TEXT,updated_at TEXT);
        CREATE TABLE marking_orders(id INTEGER,account_id INTEGER,order_id TEXT);
        CREATE TABLE marking_codes(id INTEGER,marking_order_id INTEGER,item_key TEXT,unit_no INTEGER,fingerprint TEXT,code TEXT,gtin TEXT,serial TEXT,active INTEGER,status TEXT);
        CREATE TABLE marking_registry(code_id INTEGER,state TEXT);
        CREATE TABLE shipped_items(id INTEGER,account_id INTEGER,posting_number TEXT,name TEXT,status TEXT);
        """)
        conn.execute("INSERT INTO users VALUES(1,'legacy-owner',?,'owner',1,NULL)", (old_hash(),))
        conn.execute("INSERT INTO users VALUES(2,'legacy-packer',?,'packer',1,'[]')", (old_hash(),))
        conn.execute("INSERT INTO accounts VALUES(1,'ozon','Старый кабинет','123','synthetic-secret',1)")
        conn.execute(
            "INSERT INTO products VALUES(1,'634662543','PF-M02','Товар',NULL,?,1,0)",
            (json.dumps(["09506000134352", "OZN634662543"]),),
        )
        raw = posting()
        conn.execute(
            "INSERT INTO postings VALUES(1,?,?,?)",
            (raw["posting_number"], json.dumps(raw), "2026-11-21T10:00:00+00:00"),
        )
        conn.execute("INSERT INTO marking_orders VALUES(1,1,?)", (raw["posting_number"],))
        conn.execute(
            "INSERT INTO marking_codes VALUES(1,1,'634662543',1,'legacy-fingerprint',?,'09506000134352','TESTSERIAL001',1,'accepted')",
            (base64.b64encode(CODE.encode()).decode(),),
        )
        conn.execute("INSERT INTO marking_registry VALUES(1,'bound')")
        conn.execute("INSERT INTO shipped_items VALUES(1,1,?,'Товар','ok')", (raw["posting_number"],))
    return path


def service(db, settings):
    box = SecretBox(settings.encryption_key.get_secret_value())
    connections = Connections(db, box, None)
    catalog = Catalog(db, connections)
    orders = Orders(db, connections, catalog)
    marks = Marking(box, settings.secret_key.get_secret_value())
    return LegacyMigration(
        db,
        Identity(db, settings),
        connections,
        catalog,
        orders,
        marks,
        Documents(db, connections, orders, box),
        box,
    )


def test_dry_run_is_full_rollback_then_atomic_idempotent_import(db, settings, owner, legacy):
    before = Path(legacy).read_bytes()
    source = Source(legacy)
    importer = service(db, settings)
    checked = importer.run(owner, source)
    assert not checked["applied"] and checked["marking_bound"] == 1
    with db.transaction() as tx:
        assert tx.scalar(select(func.count()).select_from(Shipment)) == 0
        assert tx.scalar(select(func.count()).select_from(LegacyImport)) == 0
        assert tx.scalar(select(func.count()).select_from(User)) == 1
    applied = importer.run(owner, source, apply=True)
    assert applied["applied"] and applied["shipments"] == 1
    assert importer.run(owner, source, apply=True)["already_imported"]
    with db.transaction() as tx:
        mark = tx.scalar(select(MarkingUnit))
        assignment = tx.scalar(select(MarkingAssignment))
        assert importer.box.open(mark.encrypted_code).decode() == CODE
        assert assignment.released_at is None and importer.marking.accepted(tx, assignment.id)
        assert CODE.encode() not in mark.encrypted_code
        offer = tx.scalar(select(Offer))
        assert offer.marking_declared
    assert Path(legacy).read_bytes() == before
    token = importer.identity.authenticate("legacy-owner", PASSWORD, "127.0.0.1", None)
    assert token
    with db.transaction() as tx:
        user = tx.scalar(select(User).where(User.login == "legacy-owner"))
        assert user.password_hash.startswith("$argon2")
        packer = tx.scalar(select(User).where(User.login == "legacy-packer"))
        assert not Identity.job_actor(tx, packer.id, "printing").sections


def test_unresolved_old_registry_aborts_entire_import(db, settings, owner, legacy):
    with sqlite3.connect(legacy) as conn:
        conn.execute("UPDATE marking_codes SET active=0,status='error'")
    with pytest.raises(Conflict, match="неактивного"):
        service(db, settings).run(owner, Source(legacy), apply=True)
    with db.transaction() as tx:
        assert tx.scalar(select(func.count()).select_from(Shipment)) == 0


def test_changed_source_cannot_be_imported_over_existing_data(db, settings, owner, legacy):
    importer = service(db, settings)
    importer.run(owner, Source(legacy), apply=True)
    with sqlite3.connect(legacy) as conn:
        conn.execute("UPDATE products SET name='Изменённый товар'")
    with pytest.raises(Conflict, match="SQLite изменилась"):
        importer.run(owner, Source(legacy), apply=True)
    with db.transaction() as tx:
        assert tx.scalar(select(func.count()).select_from(LegacyImport)) == 1
        assert tx.scalar(select(func.count()).select_from(Shipment)) == 1


def test_legacy_encrypted_code_and_wrong_secret(legacy):
    secret = "synthetic-source-secret"
    key = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"ozon-pack account credentials v1"
    ).derive(secret.encode())
    nonce = bytes(range(12))
    encrypted = (
        "enc:v1:"
        + base64.urlsafe_b64encode(
            nonce + AESGCM(key).encrypt(nonce, base64.b64encode(CODE.encode()), None)
        ).decode()
    )
    assert Source(legacy, secret).code(encrypted) == CODE
    with pytest.raises(DomainError, match="расшифровать"):
        Source(legacy, "wrong-secret").code(encrypted)


def test_legacy_settings_copy_through_module_ports(db, settings, owner, legacy):
    values = {
        "report_cutoff": "21:30",
        "returns_received_days": "14",
        "returns_ready_statuses": "ArrivedAtReturnPlace,ReadyForPickup",
        "returns_received_statuses": "ReceivedBySeller",
        "print_product_barcodes": "1",
        "print_marking_duplicates": "1",
        "printers": json.dumps(
            [
                {"kind": "pack:sheet", "size": "a4", "printer": "Warehouse A4", "orientation": "landscape"},
                {"kind": "returns:act", "size": "a4", "printer": "Office A4"},
            ]
        ),
        "label_formats": json.dumps({"ozon:label": "big", "yandex:label": "A9"}),
    }
    with sqlite3.connect(legacy) as conn:
        conn.execute("CREATE TABLE kv(key TEXT,value TEXT)")
        conn.executemany("INSERT INTO kv VALUES(?,?)", values.items())
    importer = service(db, settings)
    importer.run(owner, Source(legacy), apply=True)
    with db.transaction() as tx:
        assert tx.get(ReportSettings, 1).cutoff == "21:30"
        assert tx.get(ReturnSettings, 1).received_days == 14
        assert tx.get(PrintSettings, 1).marking_duplicates and tx.get(PrintSettings, 1).product_barcodes
        a4 = {r["kind"]: r for r in tx.get(PrintSettings, 1).profiles}
        assert a4["pack:sheet"]["printer"] == "Warehouse A4"
        assert a4["pack:sheet"]["orientation"] == "landscape"
        assert a4["returns:act"]["printer"] == "Office A4"
        assert importer.documents.configuration(tx) == {"ozon_size": "big", "yandex_format": "A9"}
