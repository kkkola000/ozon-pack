"""Per-physical-unit component progress. Recipes are frozen when assembly opens."""

from datetime import UTC, datetime

from pack_v2.shared.product_codes import matches as code_matches


def started(unit):
    return unit.scanned_at is not None or bool(unit.scan_progress.get("main"))


def state(lines, units):
    by_item = {}
    for line in lines:
        recipe = line.recipe or {}
        if recipe.get("kind") not in ("set", "kit"):
            continue
        physical = [u for u in units if u.item_id == line.item_id]
        parts = []
        for p in recipe["components"]:
            count = sum(
                p["quantity"]
                if u.scan_progress.get("whole")
                else u.scan_progress.get("parts", {}).get(p["key"], 0)
                for u in physical
            )
            parts.append(dict(p, need=p["quantity"] * len(physical), scanned=count))
        by_item[line.item_id] = {
            "kind": recipe["kind"],
            "parts": parts,
            "units": {
                str(u.unit_id): {
                    "main": bool(u.scan_progress.get("main")),
                    "parts": [
                        dict(
                            p,
                            need=p["quantity"],
                            scanned=p["quantity"]
                            if u.scan_progress.get("whole")
                            else u.scan_progress.get("parts", {}).get(p["key"], 0),
                        )
                        for p in recipe["components"]
                    ],
                }
                for u in physical
            },
        }
    return by_item


def count(lines, units, live, code):
    """Return (unit, completed, message, error_code); a scan never crosses units."""
    index = {line.item_id: line for line in lines}
    pending = [u for u in units if u.scanned_at is None]
    # A started kit asks for the remaining inserts before another product.
    locked = next(
        (u for u in pending if u.scan_progress.get("main") and index[u.item_id].recipe.get("kind") == "kit"),
        None,
    )
    candidates = []
    seen_product = False
    for u in pending:
        recipe = index[u.item_id].recipe or {}
        kind = recipe.get("kind", "ordinary")
        main_codes = recipe.get("codes") if recipe else live.get(u.item_id, ())
        main_codes = main_codes or ()
        progress = u.scan_progress or {}
        main = code_matches(code, main_codes)
        matches = []
        if kind in ("set", "kit"):
            matches = [
                p
                for p in recipe["components"]
                if code_matches(code, p["codes"])
                and progress.get("parts", {}).get(p["key"], 0) < p["quantity"]
            ]
        seen_product |= main or bool(matches)
        if locked and u.id != locked.id:
            continue
        if kind == "kit":
            if not progress.get("main"):
                if main:
                    candidates.append((u, "main", None))
            elif matches:
                if len(matches) > 1:
                    return None, False, "ШК совпадает у нескольких вложений. Нужен уникальный ШК", "ambiguous"
                candidates.append((u, "part", matches[0]))
        elif main:
            candidates.append((u, "whole", None))
        elif kind == "set" and matches:
            if len(matches) > 1:
                return None, False, "ШК совпадает у нескольких частей. Нужен уникальный ШК", "ambiguous"
            candidates.append((u, "part", matches[0]))
    if not candidates:
        if locked:
            recipe = index[locked.item_id].recipe
            part = next(
                p
                for p in recipe["components"]
                if locked.scan_progress.get("parts", {}).get(p["key"], 0) < p["quantity"]
            )
            return (
                None,
                False,
                "Сначала вложите «" + part["name"] + "» и отсканируйте его",
                "component_required",
            )
        known = any(code in ((line.recipe or {}).get("codes", live.get(line.item_id, ()))) for line in lines)
        return (
            None,
            False,
            "Все единицы этого товара уже отсканированы"
            if known
            else "Товар не входит в состав отправления"
            if not seen_product
            else "Эта часть сейчас не требуется",
            "already_counted" if known else "wrong_product",
        )
    if len({u.item_id for u, _, _ in candidates}) > 1:
        return (
            None,
            False,
            "Код совпадает у нескольких товаров. Отсканируйте уникальный штрихкод",
            "ambiguous",
        )
    # Continue a partially assembled unit before starting the next copy.
    candidates.sort(key=lambda c: (not bool(c[0].scan_progress), c[0].ordinal, str(c[0].unit_id)))
    unit, action, part = candidates[0]
    recipe = index[unit.item_id].recipe or {}
    progress = dict(unit.scan_progress or {})
    parts = dict(progress.get("parts", {}))
    if action == "whole":
        progress["whole"] = True
    elif action == "main":
        progress["main"] = True
    else:
        parts[part["key"]] = parts.get(part["key"], 0) + 1
        progress["parts"] = parts
    complete = (
        action == "whole"
        or all(parts.get(p["key"], 0) >= p["quantity"] for p in recipe.get("components", []))
        and (recipe.get("kind") != "kit" or progress.get("main"))
    )
    unit.scan_progress = progress
    if complete:
        unit.scanned_at = datetime.now(UTC)
    return (
        unit,
        complete,
        "Товар проверен"
        if complete
        else "Основной товар отсканирован. Отсканируйте вложения"
        if action == "main"
        else "Часть отсканирована. Продолжайте сборку",
        None,
    )
