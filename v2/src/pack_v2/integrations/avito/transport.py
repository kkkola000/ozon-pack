"""OAuth stays in memory. Mutating transitions are attempted exactly once."""

import hashlib
import json
import re
import time
from decimal import Decimal

import httpx

from pack_v2.integrations.documents import MAX_LABEL_BYTES
from pack_v2.integrations.http import retry_after
from pack_v2.integrations.instances import OutcomeUnknown
from pack_v2.integrations.reading import ReadError

from .tokens import TOKENS

BASE_URL = "https://api.avito.ru"
ORDERS = "/order-management/1/orders"
ITEMS = "/core/v1/items"
LABELS = ORDERS + "/labels"
TRANSITION = "/order-management/1/order/applyTransition"


def error(kind, **values):
    return ReadError(kind, marketplace="avito", **values)


def text(value, limit=256):
    if not isinstance(value, str) or not 1 <= len(value) <= limit or not value.isprintable():
        raise error("invalid_response")
    return value


def identifier(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise error("invalid_response")
    value = str(value)
    if not value.isascii() or not value.isdigit() or not 0 < int(value) or len(value) > 64:
        raise error("invalid_response")
    return value


def task_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value):
        raise error("invalid_response")
    return value


def _constant(_):
    raise ValueError("Non-finite JSON")


class AvitoTransport:
    def __init__(self, credentials, *, transport=None, attempts=3, wait=time.sleep, token_cache=None):
        self.credentials, self.attempts, self.wait = credentials, attempts, wait
        self.token, self.expires_at = None, 0
        # Mock transports are isolated by default; tests can inject a shared cache explicitly.
        self.cache = token_cache if token_cache is not None else TOKENS if transport is None else None
        self.cache_key = hashlib.sha256(
            (credentials.client_id + "\0" + credentials.client_secret.get_secret_value()).encode()
        ).digest()
        self.client = httpx.Client(
            base_url=BASE_URL,
            transport=transport,
            follow_redirects=False,
            timeout=httpx.Timeout(15, connect=5),
            headers={"Accept": "application/json"},
        )

    def close(self):
        self.token, self.expires_at = None, 0
        self.client.close()

    def _request(self, method, path, *, params=None, payload=None, form=None, auth=True, pdf=False):
        headers = {"Authorization": "Bearer " + self._token()} if auth else {}
        if pdf:
            headers["Accept"] = "application/pdf"
        try:
            with self.client.stream(
                method,
                path,
                params=params,
                json=payload,
                data=form,
                headers=headers,
            ) as response:
                status = response.status_code
                if pdf and status in (202, 404, 425):
                    return None
                if status not in (200, 201, 204):
                    raise error(
                        {401: "unauthorized", 403: "denied", 404: "not_found", 429: "rate_limited"}.get(
                            status, "unavailable" if status >= 500 else "invalid_request"
                        ),
                        status=status,
                        retry_after=retry_after(response.headers.get("retry-after")),
                    )
                data = bytearray()
                for chunk in response.iter_bytes(8192):
                    data.extend(chunk)
                    if len(data) > (MAX_LABEL_BYTES if pdf else 8 * 1024 * 1024):
                        raise error("invalid_response")
                if pdf and data.startswith(b"%PDF-"):
                    return bytes(data)
                if not data and status == 204:
                    return {}
                try:
                    result = json.loads(data, parse_float=Decimal, parse_constant=_constant)
                except (ValueError, RecursionError):
                    raise error("invalid_response") from None
                if not isinstance(result, dict) or result.get("error") or result.get("errors"):
                    raise error("invalid_response")
                if pdf:
                    # Generation may respond with JSON while the original PDF is pending.
                    if result.get("status") in ("pending", "processing", "in_progress"):
                        return None
                    raise error("invalid_response")
                return result
        except httpx.HTTPError:
            raise error("unavailable") from None

    def _token(self):
        if self.token and time.monotonic() < self.expires_at:
            return self.token
        if self.cache is not None:
            self.token, self.expires_at = self.cache.get(self.cache_key, self._fetch_token)
        else:
            self.token, self.expires_at = self._fetch_token()
        return self.token

    def _fetch_token(self):
        data = self._request(
            "POST",
            "/token",
            auth=False,
            form={
                "grant_type": "client_credentials",
                "client_id": self.credentials.client_id,
                "client_secret": self.credentials.client_secret.get_secret_value(),
            },
        )
        token, expiry = data.get("access_token"), data.get("expires_in")
        if (
            not isinstance(token, str)
            or not token
            or len(token) > 8192
            or not token.isascii()
            or any(ord(c) < 33 or ord(c) == 127 for c in token)
            or type(expiry) is not int
            or not 1 <= expiry <= 7 * 86400
        ):
            raise error("invalid_response")
        return token, time.monotonic() + max(1, expiry - min(60, expiry / 2))

    def stocks(self, ids):
        return self._request("POST", "/stock-management/1/info", payload={"itemIds": ids})

    def read(self, path, params=None):
        if path not in (ORDERS, ITEMS, "/core/v1/accounts/self"):
            raise ValueError("Undeclared Avito read")
        refreshed = False
        for attempt in range(self.attempts + 1):
            try:
                return self._request("GET", path, params=params)
            except ReadError as failure:
                if failure.status == 401 and not refreshed:
                    if self.cache is not None:
                        self.cache.invalidate(self.cache_key, self.token)
                    self.token, self.expires_at, refreshed = None, 0, True
                    continue
                if not failure.retryable or attempt + 1 >= self.attempts or (failure.retry_after or 0) > 2:
                    raise
                self.wait(failure.retry_after or 0.2 * (attempt + 1))
        raise error("unavailable")

    def confirm(self, internal_id):
        return self.transition(internal_id, "confirm")

    def perform(self, internal_id):
        return self.transition(internal_id, "perform")

    def transition(self, internal_id, transition):
        if transition not in ("confirm", "perform"):
            raise ValueError("Undeclared Avito transition")
        # Acquire auth BEFORE recording ambiguity: token failure never sent a transition.
        self._token()
        try:
            data = self._request(
                "POST",
                TRANSITION,
                payload={
                    "orderId": identifier(internal_id),
                    "transition": transition,
                },
            )
            if data.get("success") is False:
                raise error("invalid_request", status=409)
        except ReadError as failure:
            if failure.status is None or failure.status >= 500:
                raise OutcomeUnknown("avito") from None
            raise

    def create_label(self, marketplace_id):
        data = self._request("POST", LABELS, payload={"orderIDs": [identifier(marketplace_id)]})
        return task_id(data.get("taskID") or data.get("taskId"))

    def label(self, task):
        return self._request("GET", LABELS + "/" + task_id(task) + "/download", pdf=True)
