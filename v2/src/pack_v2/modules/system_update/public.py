"""Owner-only requests; systemd path units execute the updater outside the web process."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from pack_v2 import __version__
from pack_v2.modules.assembly.public import Assembly
from pack_v2.shared.errors import Conflict, DomainError, Forbidden

from . import diagnostics, protocol


class Updates:
    def __init__(self, db, settings):
        self.db, self.settings = db, settings

    @staticmethod
    def authorize(actor):
        actor.require("settings")
        if actor.role != "owner":
            raise Forbidden("Обновление панели доступно только владельцу")

    def active_assemblies(self):
        return Assembly.active_count(self.db)

    @staticmethod
    def error_period():
        return diagnostics.period()

    def error_log(self, actor, since=None, until=None):
        self.authorize(actor)
        since, until = diagnostics.period(since, until)
        directory = self.settings.updates_state_dir if self.settings.updates_enabled else None
        return f"pack-v2-errors-{since}_{until}.txt", diagnostics.export(self.db, directory, since, until)

    def status(self, actor):
        self.authorize(actor)
        result = {
            "enabled": False,
            "version": __version__,
            "branch": protocol.BRANCH,
            "active_assemblies": None,
        }
        if not self.settings.updates_enabled:
            return result
        try:
            with protocol.locked(self.settings.updates_state_dir / "request.lock", blocking=True) as acquired:
                if not acquired:
                    raise Conflict("Запрос обновления обрабатывается. Повторите проверку")
                state = protocol.reconcile(
                    self.settings.updates_state_dir, protocol.read(self.settings.updates_state_dir)
                )
            result.update(
                enabled=True,
                state={k: v for k, v in state.items() if k not in {"seen", "errors"}},
                request_ids=[item["id"] for item in state.get("seen", [])],
            )
        except (OSError, ValueError, KeyError):
            result["error"] = (
                "Служба обновления не настроена или её состояние недоступно. Выполните установку службы."
            )
        try:
            result["active_assemblies"] = self.active_assemblies()
        except SQLAlchemyError:
            result["error"] = "Не удалось проверить активные сборки. Рабочие данные не изменены."
        return result

    def request(self, actor, command_id: UUID, action, target=None):
        self.authorize(actor)
        if action not in {"check", "update"} or (action == "check" and target is not None):
            raise DomainError("Проверьте команду обновления")
        if not self.settings.updates_enabled:
            raise DomainError("Сначала установите службу обновления v2 на сервере")
        directory = self.settings.updates_state_dir
        try:
            with protocol.locked(directory / "request.lock") as acquired:
                if not acquired:
                    raise Conflict("Другой запрос обновления обрабатывается")
                state = protocol.reconcile(directory, protocol.read(directory))
                request = {"id": str(command_id), "action": action, "target": target}
                old = next((item for item in state.get("seen", []) if item["id"] == request["id"]), None)
                if old:
                    if old != request:
                        raise Conflict("ID команды уже использован для другого обновления")
                else:
                    if state["status"] in protocol.BUSY:
                        raise Conflict("Дождитесь завершения текущей проверки или обновления")
                    with protocol.locked(directory / "runner.lock") as available_runner:
                        if not available_runner:
                            raise Conflict("Дождитесь завершения службы обновления")
                    if action == "update":
                        available = state.get("available") or {}
                        checked = datetime.fromisoformat(
                            state.get("checked_at") or "2000-01-01T00:00:00+00:00"
                        )
                        if (
                            target != available.get("commit")
                            or (target == state.get("current_commit") and not state.get("maintenance"))
                            or (datetime.now(UTC) - checked).total_seconds() > 86400
                        ):
                            raise Conflict("Сначала проверьте наличие новой версии")
                        if self.active_assemblies():
                            raise Conflict("Завершите или отмените активные сборки перед обновлением")
                    stamp = protocol.now()
                    state.update(
                        **request,
                        status="queued",
                        requested_at=stamp,
                        finished_at=None,
                        phase="queued",
                        message="Запрос передан службе обновления",
                        log=[],
                        errors=diagnostics.update_failures(state),
                        requested_by=actor.login,
                        seen=[*state.get("seen", []), request][-64:],
                    )
                    if action == "update":
                        state.update(maintenance=True, safe_to_resume=not state.get("maintenance", False))
                    protocol.write(directory / "status.json", state)
                    protocol.write(directory / f"{action}-request.json", request)
        except (OSError, ValueError, KeyError) as error:
            raise DomainError(
                "Не удалось передать запрос службе обновления. Проверьте её установку"
            ) from error
        return self.status(actor)
