"""Generate offline key material without changing the running configuration."""

import argparse
import json
import os
from pathlib import Path

from cryptography.fernet import Fernet

from pack_v2.infrastructure.crypto import PURPOSES


def create_keyring(path):
    data = {purpose: [Fernet.generate_key().decode()] for purpose in PURPOSES}
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as output:
        json.dump(data, output)
        output.flush()
        os.fsync(fd)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path)
    create_keyring(parser.parse_args().path)
