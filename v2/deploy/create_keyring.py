"""Prepare separate offline keys. Never overwrite the active keyring or print secret values."""

import argparse
import json
import os
from pathlib import Path

from cryptography.fernet import Fernet

from pack_v2.infrastructure.crypto import PURPOSES


def create_keyring(path, previous=None):
    if previous is not None and set(previous) != set(PURPOSES):
        raise ValueError("Неполный набор ключей")
    data = {}
    for purpose in PURPOSES:
        history = [] if previous is None else [x.get_secret_value() for x in previous[purpose]]
        if len(history) >= 16:
            raise ValueError("Достигнут лимит истории. Предыдущие ключи сохранены")
        data[purpose] = [Fernet.generate_key().decode(), *history]
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w") as output:
            json.dump(data, output)
            output.flush()
            os.fsync(output.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def prepare(path, env_file):
    from pack_v2.infrastructure.config import load_settings
    from pack_v2.infrastructure.crypto import load_keyring

    settings = load_settings(env_file)
    create_keyring(path, settings.keyring or None)
    load_keyring(path, settings.encryption_key.get_secret_value())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--env-file", type=Path, help="Сохранить историю действующих ключей при ротации")
    args = parser.parse_args()
    if args.env_file:
        if not args.env_file.is_file():
            parser.error("Файл настроек не найден")
        prepare(args.path, args.env_file)
    else:
        create_keyring(args.path)
    print("Новый файл подготовлен. Конфигурация и действующие ключи не изменены.")
