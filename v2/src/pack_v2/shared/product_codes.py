"""Equivalent zero-padded GTIN representations, exclusively for product scanning."""


def variants(value):
    result = {value}
    if (
        not isinstance(value, str)
        or len(value) not in (8, 12, 13, 14)
        or not value.isascii()
        or not value.isdigit()
    ):
        return result
    total = sum(int(c) * (3 if i % 2 == 0 else 1) for i, c in enumerate(reversed(value[:-1])))
    if (10 - total % 10) % 10 != int(value[-1]):
        return result
    canonical = value.zfill(14)
    for size in (8, 12, 13, 14):
        if not canonical[:-size].strip("0"):
            result.add(canonical[-size:])
    return result


def matches(value, codes):
    return bool(variants(value).intersection(codes))
