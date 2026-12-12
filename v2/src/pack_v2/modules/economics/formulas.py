"""Restricted decimal expressions. References resolve to the stored kopeck values."""

import re
from decimal import ROUND_HALF_UP, Decimal, DecimalException, localcontext
from graphlib import CycleError, TopologicalSorter
from string import ascii_letters, ascii_lowercase, ascii_uppercase, digits

from pack_v2.shared.errors import DomainError

from .contracts import MAX_AMOUNT, MAX_ROWS

CELL_LETTERS = ascii_uppercase + ascii_lowercase
CELL_SUFFIX = ascii_uppercase + digits + ascii_lowercase
_ID = re.compile(r"[A-Za-z][A-Za-z0-9]")
_PART = re.compile(r"[0-9]+(?:[.,][0-9]+)?|[.,][0-9]+|[A-Za-z][A-Za-z0-9]|[()+*/%\-]|\s+")
_SYNTAX = "Проверьте формулу. Используйте числа, ID полей и знаки () + − / * %"
MAX_TOTAL = MAX_ROWS * MAX_AMOUNT


def _ids(rows):
    reserved = [row["id"] for row in rows if row.get("id")]
    used = set(reserved)
    if len(reserved) != len(used):
        raise DomainError("В этом месяце повторяется ID поля")
    return used


def report_cells(rows):
    cells = []
    for row in rows:
        cells.append(row)
        cells.extend(row.get("details") or ())
        if len(cells) > MAX_ROWS:
            raise DomainError(f"В отчёте может быть до {MAX_ROWS} строк с учётом детализации")
    return cells


def assign_ids(rows, blocks=()):
    cells = report_cells(rows)
    used = _ids([*cells, *blocks])
    available = (first + last for first in CELL_LETTERS for last in CELL_SUFFIX if first + last not in used)
    if len(cells) + len(blocks) > len(CELL_LETTERS) * len(CELL_SUFFIX):
        raise DomainError("Исчерпаны двухсимвольные ID этого отчёта")

    def assigned(cell):
        return {**cell, "id": cell.get("id") or next(available)}

    result = []
    for row in rows:
        parent = assigned(row)
        if details := parent.pop("details", None):
            parent["details"] = [assigned(item) for item in details]
        result.append(parent)
    return result


def _tokens(formula):
    if not formula.startswith("="):
        raise DomainError("Начните формулу со знака =")
    source = formula[1:].replace("−", "-")
    result = []
    offset = 0
    while offset < len(source):
        part = _PART.match(source, offset)
        if part is None:
            raise DomainError(_SYNTAX)
        token = part[0]
        if not token.isspace():
            result.append(token)
        offset = part.end()
    return result


class _Expression:
    def __init__(self, tokens, amounts):
        self.tokens = iter(tokens)
        self.token = next(self.tokens, None)
        self.amounts = amounts

    def take(self):
        token, self.token = self.token, next(self.tokens, None)
        return token

    def value(self):
        result = self.sum()
        if self.token is not None:
            raise DomainError(_SYNTAX)
        return result

    def sum(self):
        result = self.product()
        while self.token in ("+", "-"):
            operator = self.take()
            term = self.product()
            result = result + term if operator == "+" else result - term
        return result

    def product(self):
        result = self.factor()
        while self.token in ("*", "/"):
            operator = self.take()
            term = self.factor()
            if operator == "*":
                result *= term
            elif not term:
                raise DomainError("Деление на ноль")
            else:
                result /= term
        return result

    def factor(self):
        sign = 1
        while self.token in ("+", "-"):
            if self.take() == "-":
                sign = -sign
        token = self.take()
        if token == "(":
            result = self.sum()
            if self.take() != ")":
                raise DomainError(_SYNTAX)
        elif token and token[0] in ascii_letters:
            result = Decimal(self.amounts[token]) / 100
        elif token and token[0] in digits + ".,":
            result = Decimal(token.replace(",", "."))
        else:
            raise DomainError(_SYNTAX)
        if self.token == "%":
            self.take()
            result /= 100
        return result * sign


def calculate(rows, blocks=()):
    cells = report_cells(rows)
    ids = _ids([*cells, *blocks])
    amounts, names, errors, operations, graph = {}, {}, {}, {}, {}
    members = {block["id"]: set() for block in blocks}
    custom = {block["id"] for block in blocks if block["kind"] == "custom"}

    def expression(code, formula):
        tokens = _tokens(formula)
        operations[code] = ("formula", tokens)
        graph[code] = {token for token in tokens if _ID.fullmatch(token)}

    for row in cells:
        code = row["id"]
        block_id = row.get("block_id")
        if block_id:
            if block_id not in members:
                raise DomainError(f"Для строки {code} нет блока {block_id}")
            members[block_id].add(code)
        name = row.get("name", "").strip()
        try:
            if details := row.get("details"):
                if block_id in custom:
                    raise DomainError("Детализация доступна только в доходах и расходах")
                if name.startswith("=") or row.get("formula"):
                    raise DomainError("Укажите название строки. Сумма считается по детализации")
                names[code] = name
                children = {child["id"] for child in details}
                operations[code], graph[code] = ("sum", children), children
            elif name.startswith("="):
                source = name[1:].strip()
                if not _ID.fullmatch(source):
                    raise DomainError("В названии укажите = и двухсимвольный ID, например =AA")
                operations[code], graph[code] = ("alias", source), {source}
            elif formula := row.get("formula"):
                names[code] = name
                expression(code, formula)
            elif row["amount"] is None or not 0 <= row["amount"] <= MAX_AMOUNT:
                raise DomainError("Укажите сумму в рублях без минуса, с точностью до копеек")
            else:
                names[code], amounts[code] = name, row["amount"]
        except DomainError as error:
            errors[code] = str(error)

    for block in blocks:
        code = block["id"]
        names[code] = block["title"]
        try:
            if formula := block.get("formula"):
                expression(code, formula)
            else:
                operations[code], graph[code] = ("sum", members[code]), members[code]
        except DomainError as error:
            errors[code] = str(error)

    for code, references in list(graph.items()):
        if missing := references - ids:
            errors[code] = f"В этом месяце нет поля {min(missing)}"
            del graph[code]

    sorter = TopologicalSorter(graph)
    try:
        sorter.prepare()
    except CycleError:
        pass  # Independent formulas can still be evaluated.
    with localcontext() as context:
        context.prec, context.Emax, context.Emin = 50, 300, -300
        while sorter.is_active():
            batch = sorter.get_ready()
            for code in batch:
                if code not in graph:
                    continue
                if blocked := graph[code] & errors.keys():
                    errors[code] = f"Ошибка в поле {min(blocked)}"
                    continue
                try:
                    kind, argument = operations[code]
                    if kind == "alias":
                        names[code], value = names[argument], amounts[argument]
                    elif kind == "sum":
                        value = sum(amounts[member] for member in argument)
                    else:
                        value = (_Expression(argument, amounts).value() * 100).to_integral_value(
                            rounding=ROUND_HALF_UP
                        )
                    if abs(value) > MAX_TOTAL:
                        raise DomainError("Итоговая сумма выше допустимого лимита")
                    amounts[code] = int(value)
                except DomainError as error:
                    errors[code] = str(error)
                except DecimalException:
                    errors[code] = "Число выходит за допустимый диапазон"
            sorter.done(*batch)
    for code in graph.keys() - amounts.keys() - errors.keys():
        errors[code] = "Циклическая ссылка между полями или зависимость от неё"
    return {"amounts": amounts, "names": names, "errors": errors}
