"""Bounded process-local OAuth cache. No tokens in PostgreSQL, logs or responses."""

import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field


@dataclass(repr=False)
class Entry:
    lock: object = field(default_factory=threading.Lock)
    token: str | None = None
    expires: float = 0


class TokenCache:
    def __init__(self, capacity=128):
        self.capacity, self.entries, self.lock = capacity, OrderedDict(), threading.Lock()

    def _entry(self, key):
        with self.lock:
            if key not in self.entries:
                if len(self.entries) >= self.capacity:
                    self.entries.popitem(last=False)
                self.entries[key] = Entry()
            self.entries.move_to_end(key)
            return self.entries[key]

    def get(self, key, loader):
        entry = self._entry(key)
        # Only this credential's renewal is serialized. Other accounts remain independent.
        with entry.lock:
            if entry.token is None or time.monotonic() >= entry.expires:
                entry.token, entry.expires = loader()
            return entry.token, entry.expires

    def invalidate(self, key, old_token):
        entry = self._entry(key)
        with entry.lock:
            if entry.token == old_token:
                entry.token, entry.expires = None, 0


TOKENS = TokenCache()
