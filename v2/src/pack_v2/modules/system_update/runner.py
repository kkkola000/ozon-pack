"""Standalone unprivileged runner, copied with protocol.py to a root-owned directory.

Only three exact systemctl commands need sudo; application code never runs as root.
"""

import argparse
import ast
import json
import os
import re
import shutil
import subprocess
import tarfile
import time
from contextlib import ExitStack
from pathlib import Path, PurePosixPath
from urllib.request import urlopen
from uuid import UUID

from . import protocol

WEB = "ozon-pack-v2-web.service"
WORKER = "ozon-pack-v2-worker.service"
TRUST = Path("/etc/ozon-pack-v2")


class UpdateError(Exception):
    """Only fixed, public messages are placed in the UI/journal."""


class Runner:
    def __init__(self, repo, state_dir, *, releases=None):
        self.repo, self.directory = Path(repo), Path(state_dir)
        self.app = self.repo / "v2"
        self.state = {}
        self.backup_id = None
        self.releases = Path(releases) if releases else self.directory / "releases"

    def command(self, args, message, *, timeout=120, output=False):
        try:
            result = subprocess.run(
                args,
                cwd=self.repo,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE if output else subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                check=True,
            )
        except (subprocess.SubprocessError, OSError) as error:
            raise UpdateError(message) from error
        return result.stdout.decode().strip() if output else None

    def git(self, *args, message="Не удалось прочитать репозиторий v2", output=True):
        return self.command(
            ["git", "-c", "core.hooksPath=/dev/null", "-C", str(self.repo), *args], message, output=output
        )

    def save(self, message=None, **changes):
        self.state.update(changes)
        if message:
            self.state["message"] = message
            self.state["log"] = [*self.state.get("log", []), {"at": protocol.now(), "text": message}][-60:]
        protocol.write(self.directory / "status.json", self.state)

    @staticmethod
    def literal(source, variable):
        for node in ast.parse(source).body:
            if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == variable for t in node.targets
            ):
                value = ast.literal_eval(node.value)
                if isinstance(value, str) and len(value) < 100:
                    return value
        raise UpdateError("В выбранной версии нет корректных сведений о версии или схеме")

    def inspect(self, commit):
        version = self.literal(self.git("show", f"{commit}:v2/src/pack_v2/__init__.py"), "__version__")
        schema = self.literal(
            self.git("show", f"{commit}:v2/src/pack_v2/bootstrap/app.py"), "SCHEMA_REVISION"
        )
        return {"commit": commit, "version": version, "schema": schema}

    def clean(self):
        if self.git("rev-parse", "--show-toplevel") != str(self.repo.resolve()):
            raise UpdateError("Указан неверный отдельный каталог v2")
        if self.git("branch", "--show-current") != protocol.BRANCH:
            raise UpdateError("Переключите отдельную v2 на ветку refactor/modular-architecture")
        if self.git("status", "--porcelain", "--untracked-files=no"):
            raise UpdateError(
                "В коде v2 есть локальные изменения. Обновление остановлено; изменения сохранены"
            )

    def check(self):
        self.save("Проверяем код и доступность новой версии…", phase="checking")
        self.clean()
        current = self.git("rev-parse", "HEAD")
        self.git(
            "fetch",
            "--no-tags",
            "--no-recurse-submodules",
            protocol.REMOTE,
            f"refs/heads/{protocol.BRANCH}:refs/pack-v2-updater/latest",
            output=False,
            message="Не удалось получить версию из GitHub. Проверьте доступ сервера к репозиторию",
        )
        target = self.git("rev-parse", "refs/pack-v2-updater/latest")
        self.git(
            "merge-base",
            "--is-ancestor",
            current,
            target,
            output=False,
            message="История локальной ветки отличается от GitHub. Автоматическая замена кода остановлена",
        )
        available = self.inspect(target)
        self.save(
            available=available,
            current_commit=current,
            current_version=self.inspect(current)["version"],
            checked_at=protocol.now(),
        )
        return current, available

    @staticmethod
    def trusted_file(path):
        for item in (path.parent, path):
            metadata = item.lstat()
            if item.is_symlink() or metadata.st_uid != 0 or metadata.st_mode & 0o022:
                raise ValueError
        if not path.is_file():
            raise ValueError

    def approved(self, commit):
        if not re.fullmatch("[0-9a-f]{40}", commit):
            raise UpdateError("Неверный SHA выпуска")
        try:
            signers = TRUST / "allowed_signers"
            if signers.exists() or signers.is_symlink():
                self.trusted_file(signers)
                # Disallow falling back to the user's GPG keychain or an old SHA.
                header = self.git("cat-file", "commit", commit).split("\n\n", 1)[0]
                if "\ngpgsig -----BEGIN SSH SIGNATURE-----" not in header:
                    raise ValueError
                self.git(
                    "-c",
                    "gpg.format=ssh",
                    "-c",
                    "gpg.ssh.program=/usr/bin/ssh-keygen",
                    "-c",
                    f"gpg.ssh.allowedSignersFile={signers}",
                    "verify-commit",
                    commit,
                    message="Не удалось подтвердить подпись доверенного издателя",
                    output=False,
                )
                return
            approval = TRUST / "approved-commit"
            self.trusted_file(approval)
            if approval.read_text().strip() != commit:
                raise ValueError
        except (OSError, ValueError) as exc:
            raise UpdateError(
                "Выпуск не утверждён. Проверьте подпись или разрешённый SHA в /etc/ozon-pack-v2"
            ) from exc

    def cli(self, python, command, *, output=False):
        return self.command(
            [
                str(python),
                "-m",
                "pack_v2",
                "--env-file",
                str(self.app / ".env.v2"),
                command,
                *(["--verified-copy", self.backup_id] if command == "migrate" and self.backup_id else []),
            ],
            {
                "backup": "Копия не прошла проверку восстановления и ключей. Миграция отменена",
                "migrate": "Не удалось применить миграции v2",
                "check": "Проверка базы v2 не пройдена",
                "update-preflight": "Не удалось проверить активные сборки и схему базы",
            }[command],
            timeout=1300 if command == "backup" else 300,
            output=output,
        )

    def prepare(self, target):
        self.save("Устанавливаем новую версию и зависимости в отдельное окружение…", phase="preparing")
        release = self.releases / self.state["id"]
        release.mkdir(mode=0o750)
        source, archive = release / "source", release / "source.tar"
        self.git("archive", "--format=tar", f"--output={archive}", target["commit"], "v2", output=False)
        with tarfile.open(archive) as contents:
            if sum(member.size for member in contents) > 200 * 1024 * 1024:
                raise UpdateError("Исходный код выбранной версии превышает ограничение обновления")
            for member in contents:
                path = PurePosixPath(member.name)
                if (
                    path.is_absolute()
                    or ".." in path.parts
                    or not path.parts
                    or path.parts[0] != "v2"
                    or not (member.isfile() or member.isdir())
                ):
                    raise UpdateError("Структура архива выбранной версии не поддерживается")
                destination = source.joinpath(*path.parts)
                if member.isdir():
                    destination.mkdir(parents=True, exist_ok=True)
                else:
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with contents.extractfile(member) as origin, destination.open("wb") as output:
                        shutil.copyfileobj(origin, output)
        archive.unlink()
        env = release / "venv"
        self.command(
            [str(self.app / ".venv/bin/python"), "-m", "venv", str(env)],
            "Не удалось создать отдельное окружение новой версии",
        )
        python = env / "bin/python"
        self.command(
            [
                str(python),
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "--no-input",
                "--require-hashes",
                "--only-binary=:all:",
                "-r",
                str(source / "v2/requirements-build.lock"),
                "-r",
                str(source / "v2/requirements.lock"),
            ],
            "Не удалось установить зависимости. Текущая версия сохранена",
            timeout=600,
        )
        self.command(
            [
                str(python),
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "--no-input",
                "--no-deps",
                "--no-build-isolation",
                str(source / "v2"),
            ],
            "Не удалось установить пакет новой панели",
            timeout=600,
        )
        self.command([str(python), "-m", "pip", "check"], "Зависимости новой версии несовместимы")
        version = self.command(
            [
                str(python),
                "-c",
                "from pack_v2 import __version__; import pack_v2.bootstrap.app; print(__version__)",
            ],
            "Новая версия не прошла проверку запуска",
            output=True,
        )
        if version != target["version"]:
            raise UpdateError("Версия подготовленного пакета отличается от выбранной")
        shutil.rmtree(source)
        return env

    def service(self, operation, *units):
        self.command(
            ["/usr/bin/sudo", "-n", "/usr/bin/systemctl", operation, *units],
            "Не удалось переключить службы v2. Проверьте установку службы обновления",
        )

    def health(self, version):
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            try:
                with urlopen("http://127.0.0.1:8001/healthz", timeout=2) as response:
                    data = json.load(response)
                with urlopen("http://127.0.0.1:8001/readyz", timeout=2) as response:
                    ready = json.load(response)
                if (
                    data.get("service") == "pack-v2"
                    and data.get("version") == version
                    and ready.get("status") == "ready"
                ):
                    return
            except (OSError, ValueError):
                pass
            time.sleep(1)
        raise UpdateError("Панель не подтвердила запуск и готовность базы после обновления")

    def link_env(self, target):
        current = self.app / ".venv"
        previous = current.resolve()
        if current.is_dir() and not current.is_symlink():
            previous = self.app / ".venv-before-updater"
            if previous.exists():
                raise UpdateError("Резервное окружение уже существует. Текущее окружение не заменено")
            current.rename(previous)
        temporary = self.app / ".venv-next"
        temporary.unlink(missing_ok=True)
        temporary.symlink_to(target, target_is_directory=True)
        os.replace(temporary, current)
        return previous

    def apply(self, selected):
        stopped, previous_env, migration_started, migration_finished = False, None, False, False
        original_maintenance = not self.state.get("safe_to_resume", True)
        current, target = self.check()
        old = self.inspect(current)
        if target["commit"] != selected or (target["commit"] == current and not original_maintenance):
            raise UpdateError("Версия на GitHub изменилась. Проверьте обновления заново")
        self.approved(selected)
        candidate = self.prepare(target)
        with ExitStack() as stack:
            self.save("Дожидаемся завершения текущих запросов и фоновых операций…", phase="draining")
            deadline = time.monotonic() + 120
            while True:
                acquired = stack.enter_context(protocol.locked(self.directory / "runtime.lock"))
                if acquired:
                    break
                stack.close()
                if time.monotonic() >= deadline:
                    raise UpdateError(
                        "Текущая операция ещё выполняется. Повторите обновление после её завершения"
                    )
                time.sleep(0.2)
            preflight = json.loads(self.cli(self.app / ".venv/bin/python", "update-preflight", output=True))
            if preflight["active_assemblies"]:
                raise UpdateError("Обнаружена активная сборка. Завершите или отмените её перед обновлением")
            self.clean()
            self.approved(selected)
            self.backup_id = None
            try:
                self.save(
                    "Переключаем службы на подготовленную версию…", phase="switching", safe_to_resume=False
                )
                stopped = True
                self.service("stop", WEB, WORKER)
                if target["schema"] != preflight["schema"]:
                    self.save(
                        "Восстанавливаем копию в проверочную базу и сверяем данные и ключи…", phase="backup"
                    )
                    self.backup_id = self.cli(candidate / "bin/python", "backup", output=True)
                self.git(
                    "merge",
                    "--ff-only",
                    selected,
                    output=False,
                    message="Не удалось переключить код v2; локальные изменения не удалялись",
                )
                previous_env = self.link_env(candidate)
                self.save("Применяем миграции отдельной базы v2…", phase="migrating")
                migration_started = True
                self.cli(candidate / "bin/python", "migrate")
                migration_finished = True
                self.cli(candidate / "bin/python", "check")
                self.save("Запускаем панель и проверяем готовность…", phase="restarting")
                self.service("start", WEB)
                self.health(target["version"])
                self.service("start", WORKER)
                self.command(
                    ["/usr/bin/systemctl", "is-active", "--quiet", WEB, WORKER],
                    "Не удалось подтвердить работу web и worker v2",
                )
                self.save(
                    "Панель успешно обновлена",
                    current_commit=selected,
                    current_version=target["version"],
                    previous_venv=str(previous_env),
                    maintenance=False,
                    safe_to_resume=True,
                )
            except Exception as error:
                rollback = not migration_started or (
                    migration_finished and target["schema"] == preflight["schema"]
                )
                if stopped and rollback and not original_maintenance:
                    try:
                        self.git(
                            "reset",
                            "--keep",
                            current,
                            output=False,
                            message="Не удалось вернуть код предыдущей версии",
                        )
                        if previous_env:
                            self.link_env(previous_env)
                        self.service("start", WEB)
                        self.health(old["version"])
                        self.service("start", WORKER)
                        self.command(
                            ["/usr/bin/systemctl", "is-active", "--quiet", WEB, WORKER],
                            "Запуск предыдущих служб v2 не подтверждён",
                        )
                        self.save(
                            "Возвращена предыдущая версия панели",
                            maintenance=False,
                            safe_to_resume=True,
                            current_commit=current,
                            current_version=old["version"],
                        )
                    except Exception:
                        self.save(
                            "Восстановление запуска не подтверждено. Рабочие действия приостановлены",
                            maintenance=True,
                        )
                elif stopped:
                    # A schema-changing migration cannot safely be undone by replacing Python files.
                    try:
                        self.service("stop", WEB, WORKER)
                        self.service("start", WEB)
                    except Exception:
                        pass
                    self.save(
                        "Требуется проверка миграции или запуска. Рабочие действия приостановлены",
                        maintenance=True,
                    )
                raise error

    def prune(self):
        keep = {(self.app / ".venv").resolve()}
        if self.state.get("previous_venv"):
            keep.add(Path(self.state["previous_venv"]).resolve())
        releases = self.releases
        for release in releases.iterdir():
            try:
                UUID(release.name)
            except ValueError:
                continue
            if release.is_dir() and not release.is_symlink() and (release / "venv").resolve() not in keep:
                shutil.rmtree(release)

    def run(self, action):
        with protocol.locked(self.directory / "runner.lock") as acquired:
            if not acquired:
                return
            with protocol.locked(self.directory / "request.lock", blocking=True) as request_lock:
                if not request_lock:
                    raise UpdateError("Запрос занят; повторите запуск службы")
                self.state = protocol.read(self.directory)
                request = json.loads((self.directory / f"{action}-request.json").read_text())
                if (
                    self.state.get("id") != request.get("id")
                    or self.state.get("action") != action
                    or self.state["status"] != "queued"
                ):
                    return
                UUID(request["id"])
                if action == "update" and not re.fullmatch(r"[0-9a-f]{40}", request.get("target") or ""):
                    raise UpdateError("Неверная версия запроса")
                self.save("Служба приняла запрос", status="running", started_at=protocol.now())
            try:
                if action == "check":
                    current, target = self.check()
                    self.save(
                        "Доступна новая версия"
                        if current != target["commit"]
                        else "Установлена актуальная версия"
                    )
                else:
                    self.apply(request["target"])
                    try:
                        self.prune()
                    except OSError:
                        self.save("Обновление завершено; очистка старых окружений отложена")
                self.save(status="succeeded", phase="finished", finished_at=protocol.now())
            except Exception as error:
                message = (
                    str(error)
                    if isinstance(error, UpdateError)
                    else "Обновление остановлено из-за внутренней ошибки службы"
                )
                self.save(
                    message,
                    status="failed",
                    phase="failed",
                    finished_at=protocol.now(),
                    maintenance=not self.state.get("safe_to_resume", True),
                )


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("action", choices=("check", "update"))
    args = parser.parse_args(argv)
    metadata = args.config.stat()
    if metadata.st_uid != 0 or metadata.st_mode & 0o022:
        raise SystemExit("Updater configuration must be owned by root and not writable by other users")
    config = json.loads(args.config.read_text())
    if config.get("branch") != protocol.BRANCH or config.get("remote") != protocol.REMOTE:
        raise SystemExit("Unsupported updater branch or repository")
    repo, directory = Path(config["repo"]), Path(config["state_dir"])
    if not repo.is_absolute() or not directory.is_absolute() or repo.resolve() == Path("/opt/ozon-pack"):
        raise SystemExit("Separate v2 paths are required")
    Runner(repo.resolve(), directory.resolve(), releases=config["releases"]).run(args.action)


if __name__ == "__main__":
    main()
