"""Authenticated Wildberries Marketplace and Content requests."""

import time
from datetime import UTC, datetime

import httpx

from pack_v2.integrations.instances import OutcomeUnknown
from pack_v2.integrations.ozon.transport import retry_after
from pack_v2.integrations.reading import ReadError

MARKET = "wildberries"
BASE = "/api/v3/dbs/orders"
BATCH = "/api/marketplace/v3/dbs/orders"
NEW = BASE + "/new"
STATUS = BATCH + "/status/info"
DATES = BASE + "/delivery-date"
CLIENT = BASE + "/client"
META = BATCH + "/meta/details"
CARDS = "/content/v2/get/cards/list"
MUTATIONS = {
    BATCH + suffix
    for suffix in (
        "/status/confirm",
        "/status/deliver",
        "/status/receive",
        "/status/reject",
        "/meta/sgtin",
        "/meta/customs-declaration",
    )
}


def error(kind="invalid_response", **kwargs):
    return ReadError(kind, marketplace=MARKET, **kwargs)


def order_id(value):
    if type(value) is str and value.isascii() and value.isdigit() and len(value) <= 19:
        value = int(value)
    if type(value) is not int or not 0 < value < 2**63:
        raise error()
    return value


class WildberriesTransport:
    def __init__(self, credentials, *, transport=None, wait=time.sleep):
        self.client = httpx.Client(
            base_url="https://marketplace-api.wildberries.ru",
            headers={"Authorization": credentials.token.get_secret_value()},
            timeout=httpx.Timeout(12, connect=4),
            follow_redirects=False,
            transport=transport,
        )
        self.wait = wait
        self.last = None

    def close(self):
        self.client.close()

    def request(self, path, *, params=None, payload=None):
        intervals = {DATES: 0.6, CLIENT: 0.6, CARDS: 0.6}
        cadence = (
            1 if path in MUTATIONS or self.last and self.last[0] in MUTATIONS else intervals.get(path, 0.2)
        )
        if self.last:
            self.wait(max(cadence - (time.monotonic() - self.last[1]), 0))
        self.last = (path, time.monotonic())
        url = "https://content-api.wildberries.ru" + CARDS if path == CARDS else path
        try:
            result = self.client.request(
                "GET" if payload is None else "POST", url, params=params, json=payload
            )
        except httpx.TimeoutException:
            raise error("unavailable", reason="timeout") from None
        except httpx.RequestError:
            raise error("unavailable", reason="connection") from None
        if result.status_code != 200:
            status = result.status_code
            kind = {
                401: "unauthorized",
                402: "denied",
                403: "denied",
                404: "not_found",
                429: "rate_limited",
            }.get(status, "unavailable" if status >= 500 else "invalid_request")
            delay = retry_after(
                result.headers.get("X-Ratelimit-Retry") or result.headers.get("Retry-After"),
                datetime.now(UTC),
            )
            raise error(kind, status=status, retry_after=delay)
        if len(result.content) > 16 * 1024**2:
            raise error(reason="response_too_large")
        try:
            data = result.json()
        except ValueError:
            raise error(reason="invalid_json") from None
        if not isinstance(data, dict):
            raise error()
        return data

    def rows(self, path, *, params=None, payload=None):
        data = self.request(path, params=params, payload=payload)
        values = data.get("orders")
        if not isinstance(values, list) or any(not isinstance(row, dict) for row in values):
            raise error("incomplete")
        return values

    def batch(self, path, ids):
        expected = set(ids)
        results = {}
        for row in self.rows(path, payload={"ordersIds": ids}):
            key = order_id(row.get("orderId"))
            if key not in expected or key in results:
                raise error()
            results[key] = row
        if results.keys() != expected:
            raise error("incomplete")
        return results

    def mutate(self, suffix, identifier, payload):
        path = BATCH + suffix
        if path not in MUTATIONS:
            raise ValueError("Undeclared Wildberries mutation")
        try:
            values = self.request(path, payload=payload).get("results")
            if not isinstance(values, list) or len(values) != 1 or not isinstance(values[0], dict):
                raise error()
            result = values[0]
            if order_id(result.get("orderId")) != identifier or type(result.get("isError")) is not bool:
                raise error()
        except ReadError as failure:
            if failure.status is None or failure.status >= 500:
                raise OutcomeUnknown(MARKET) from None
            raise
        return result

    def transition(self, action, posting_number, *, code=None):
        identifier = order_id(posting_number)
        payload = (
            {"ordersIds": [identifier]}
            if code is None
            else {"orders": [{"orderId": identifier, "code": code}]}
        )
        result = self.mutate("/status/" + action, identifier, payload)
        if result["isError"]:
            raise error("invalid_request", status=409)
