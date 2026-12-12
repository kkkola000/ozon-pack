"""CIS representations returned by APIs. Never use these helpers to rewrite a scan."""

from .gs1 import GS, parse


def text(value):
    if not isinstance(value, str):
        return None
    value = value.rstrip("\r\n")
    if value.startswith(("]d2", "]d8")):
        value = value[3:]
    return value.removeprefix(GS).removesuffix(GS)


def full(value):
    value = text(value)
    if not value:
        return None
    try:
        return parse(value)
    except ValueError:
        return None


def identity(value):
    code = full(value)
    if code:
        return "01" + code.gtin + "21" + code.serial
    value = text(value)
    if not value:
        return value
    if value.startswith("01") and value[2:16].isdigit() and value[16:18] == "21":
        return value
    if value[:14].isdigit() and 1 <= len(value[14:]) <= 20:
        return "01" + value[:14] + "21" + value[14:]
    return value


def full_matches(value, wanted):
    actual, expected = full(value), full(wanted)
    return bool(actual and expected and actual.fields == expected.fields)


def matches(value, wanted):
    expected = full(wanted)
    if not expected:
        return False
    actual = full(value)
    if actual:
        # A readable, different cryptographic tail must never match a short identity.
        return actual.fields == expected.fields
    return text(value) in {
        "01" + expected.gtin + "21" + expected.serial,
        expected.gtin + expected.serial,
    }
