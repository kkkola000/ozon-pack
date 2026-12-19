"""Server-owned, frozen A4 documents. No uploaded HTML, arbitrary URL or remote mutations."""

from datetime import UTC, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from pack_v2.shared.document_basis import document_basis
from pack_v2.shared.errors import Conflict, DomainError

from . import pdf, profiles

MAX_DOCUMENT = 16 * 1024 * 1024


def check_basis(expected, actual):
    if expected != actual:
        raise Conflict("Документ изменился. Обновите страницу перед печатью")


def section_for(kind, report=False):
    if kind not in profiles.A4_KINDS or report and kind != "returns:act":
        raise DomainError("Проверьте документ А4")
    return "reports" if report else "pack" if kind == "pack:sheet" else "returns"


def prepare(service, actor, request_id, kind, basis, *, account_id=None, act_id=None, report=False):
    section = section_for(kind, report)
    actor.require(section)
    if (kind == "returns:act") != (act_id is not None) or act_id is not None and account_id is not None:
        raise DomainError("Проверьте кабинет и акт для печати")
    fingerprint = service._fingerprint(["a4", kind, basis, account_id, act_id, section])
    with service.db.transaction(actor) as tx:
        old = service._existing(tx, actor, request_id, fingerprint)
        if old:
            return service._view(old)
        profile = profiles.pick(profiles.validate(service._settings(tx).profiles), kind, (210, 297))
    source = {}
    if kind == "pack:sheet":
        snapshot = service.assembly.sheet(actor, account_id)
        actual = snapshot["basis"]
        check_basis(basis, actual)
        if not snapshot["rows"]:
            raise Conflict("Заказов к сборке нет")
        if len(snapshot["rows"]) > 2000:
            raise DomainError("В листе более 2000 строк. Уточните кабинет")
        data = service.assembly.sheet_pdf(
            actor,
            snapshot,
            datetime.now(UTC).astimezone(ZoneInfo("Europe/Moscow")).strftime("%d.%m.%Y %H:%M"),
            paper=pdf.paper_size(profile),
        )
        file_format = "pdf"
    else:
        if service.returns is None:
            raise DomainError("Печать возвратов не настроена")
        if kind == "returns:sheet":
            snapshot = service.returns.trip_snapshot(actor, account_id)
            rows, actual = snapshot["rows"], snapshot["basis"]
            check_basis(basis, actual)
            if not rows:
                raise Conflict("Возвратов к получению нет")
            data = service.returns.trip_pdf_rows(rows)
        else:
            act = service.returns.detail(actor, act_id, section=section)
            actual = document_basis([act["id"], act["revision"]])
            check_basis(basis, actual)
            data = service.returns.act_pdf_data(act)
            source = {"act_id": str(act_id), "revision": act["revision"]}
        file_format = "pdf"
    if actor.warehouse_ids is not None:
        source["warehouses"] = sorted(actor.warehouse_ids)
    if actor.account_ids is not None:
        source["accounts"] = sorted(map(str, actor.account_ids))
    if not 1 <= len(data) <= MAX_DOCUMENT:
        raise DomainError("Документ превышает 16 МиБ. Уточните кабинет")
    with service.db.transaction(actor) as tx:
        return service._create(
            tx,
            actor,
            request_id,
            fingerprint,
            kind,
            section,
            profile,
            encrypted_document=service.box.seal(data),
            document_format=file_format,
            document_source=source,
        )


def guard(service, tx, actor, row):
    accounts = None if actor.account_ids is None else sorted(map(str, actor.account_ids))
    warehouses = None if actor.warehouse_ids is None else sorted(actor.warehouse_ids)
    if row.document_source.get("warehouses") != warehouses:
        raise Conflict("Доступ к складам изменился. Сформируйте документ заново")
    if row.document_source.get("accounts") != accounts:
        raise Conflict("Доступ к кабинетам изменился. Сформируйте документ заново")
    if row.document_source.get("act_id"):
        if (
            service.returns is None
            or service.returns.print_revision(
                tx, actor, UUID(row.document_source["act_id"]), section=row.section
            )
            != row.document_source["revision"]
        ):
            raise Conflict("Акт изменился. Обновите страницу перед печатью")
