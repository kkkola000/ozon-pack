"""Read supplier snapshots. Keep stock, prices and identifiers as supplier text."""

import csv
import io
import ipaddress
import json
import re
import socket
import ssl
import time
from contextlib import closing
from decimal import Decimal
from http.client import HTTPConnection
from itertools import islice
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from zipfile import ZipFile

from defusedxml.ElementTree import iterparse
from openpyxl import load_workbook
from openpyxl.utils import column_index_from_string, get_column_letter

from pack_v2.shared.errors import DomainError

LIMIT = 12 * 1024 * 1024
FIELDS = dict(
    article="Артикул",
    barcode="Штрихкод",
    name="Название",
    stock="Остаток",
    price="Цена",
    cost="Закупочная цена",
)


YANDEX_SHARES = {
    "disk.yandex.ru",
    "disk.yandex.com",
    "disk.yandex.kz",
    "disk.yandex.by",
    "yadi.sk",
    "disk.360.yandex.ru",
}
CLOUD_ERROR = "Проверьте, что таблицу можно скачать по публичной ссылке без входа в аккаунт"


def google_export(parts):
    match = re.fullmatch(r"/spreadsheets/(?:u/\d+/)?d/(e/)?([\w-]+)(?:/.*)?", parts.path, re.ASCII)
    if not match:
        raise DomainError("Укажите ссылку на таблицу Google")
    published, key = match.groups()
    options = parse_qs(parts.query)
    options.update(parse_qs(parts.fragment))
    params = {"output": "csv"} if published else {"format": "csv"}
    if "gid" in options:
        gid = options["gid"][0]
        if not re.fullmatch("[0-9]+", gid):
            raise DomainError("Проверьте номер листа Google")
        params["gid"] = gid
    if "resourcekey" in options:
        params["resourcekey"] = options["resourcekey"][0]
    endpoint = f"e/{key}/pub" if published else f"{key}/export"
    return "https://docs.google.com/spreadsheets/d/" + endpoint + "?" + urlencode(params)


def download(url):
    parts = urlsplit(url)
    if parts.scheme not in ("https", "http") or parts.username is not None:
        raise DomainError("Укажите публичную ссылку HTTP или HTTPS")
    if parts.hostname == "docs.google.com" and parts.path.startswith("/spreadsheets/"):
        url = google_export(parts)
    elif parts.hostname in YANDEX_SHARES or parts.hostname in {
        "docs.yandex.ru",
        "docs.yandex.com",
        "docs.yandex.kz",
    }:
        public = url
        params = {}
        if parts.hostname not in YANDEX_SHARES:
            value = parse_qs(parts.query).get("url", [""])[0]
            public = value.removeprefix("ya-disk-public://")
            if value.startswith("ya-disk-public://") and not public.startswith(("https://", "http://")):
                key, separator, path = public.partition(":/")
                if re.fullmatch(r"[a-zA-Z0-9+/=_-]+", key):
                    params["public_key"] = key
                    if separator and path:
                        params["path"] = "/" + path
        if not params:
            share = urlsplit(public)
            if (
                share.hostname not in YANDEX_SHARES
                or share.username is not None
                or not share.path.startswith(("/d/", "/i/", "/public/"))
            ):
                raise DomainError("Скопируйте публичную ссылку на файл через «Поделиться» в Яндекс Диске")
            params["public_key"] = public
        api = "https://cloud-api.yandex.net/v1/disk/public/resources/download?"
        # Temporary download links expire. Resolve the original share on every refresh.
        try:
            url = json.loads(fetch(api + urlencode(params)))["href"]
            if not isinstance(url, str) or urlsplit(url).scheme != "https":
                raise ValueError
        except (DomainError, KeyError, ValueError, TypeError) as exc:
            raise DomainError(CLOUD_ERROR) from exc
    data = fetch(url)
    if data.removeprefix(b"\xef\xbb\xbf").lstrip()[:80].lower().startswith((b"<!doctype html", b"<html")):
        raise DomainError(CLOUD_ERROR)
    return data


def preview(data, header):
    if not data or len(data) > LIMIT:
        raise DomainError("Выберите непустой файл до 12 МБ")
    xml = data.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"<")
    if xml:
        records = list(islice(raw_rows(data, header, {}, False), 5))
        names = list(dict.fromkeys(k for row in records for k in row))
        rows = [[row.get(k) for k in names] for row in records]
    else:
        with closing(tabular(data, max(1, header))) as source:
            names = next(source, []) if header else []
            rows = list(islice(source, 5))
    width = max([len(names), *(len(r) for r in rows)])
    if not width or not rows:
        raise DomainError("Нет строк для просмотра. Проверьте доступ к таблице и строку заголовков")
    if width > 16384:
        raise DomainError("Слишком много столбцов в таблице")

    def cell(row, i):
        return "" if i >= len(row) or row[i] is None else str(row[i]).strip()[:200]

    return {
        "xml": xml,
        "columns": [
            dict(
                letter=get_column_letter(i + 1),
                number=i + 1,
                name=cell(names, i),
                samples=[cell(r, i) for r in rows],
            )
            for i in range(width)
        ],
    }


def fetch(url):
    # Connect to the validated address itself, retaining the original TLS name and Host.
    deadline = time.monotonic() + 40
    for _ in range(4):
        u = urlsplit(url)
        if (
            u.scheme not in ("http", "https")
            or not u.hostname
            or u.username is not None
            or u.port not in (None, 80 if u.scheme == "http" else 443)
        ):
            raise DomainError("Укажите публичную ссылку HTTP или HTTPS")
        port = u.port or (443 if u.scheme == "https" else 80)
        addresses = socket.getaddrinfo(u.hostname, port, type=socket.SOCK_STREAM)
        ip = ipaddress.ip_address(min(addresses, key=lambda a: a[0] != socket.AF_INET)[4][0])
        if (
            not ip.is_global
            or ip.is_multicast
            or (
                ip.version == 6
                and (
                    ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip in ipaddress.ip_network("64:ff9b::/96")
                )
            )
        ):
            raise DomainError("Адрес поставщика недоступен для загрузки")
        conn = HTTPConnection(u.hostname, port, timeout=10)
        try:
            conn.sock = socket.create_connection((str(ip), port), timeout=10)
            if u.scheme == "https":
                conn.sock = ssl.create_default_context().wrap_socket(conn.sock, server_hostname=u.hostname)
            conn.request("GET", (u.path or "/") + ("?" + u.query if u.query else ""))
            response = conn.getresponse()
            if response.status in (301, 302, 303, 307, 308):
                url = urljoin(url, response.getheader("Location") or "")
                if u.scheme == "https" and urlsplit(url).scheme != "https":
                    break
                continue
            if response.status != 200:
                raise DomainError(f"Поставщик вернул HTTP {response.status}")
            data = bytearray()
            while piece := response.read1(65536):
                data.extend(piece)
                if len(data) > LIMIT or time.monotonic() > deadline:
                    raise DomainError("Превышен лимит загрузки прайса")
            if response.length:
                raise DomainError("Файл получен не полностью")
            return bytes(data)
        finally:
            conn.close()
    raise DomainError("Проверьте перенаправление ссылки поставщика")


def excel_value(cell):
    value = cell.value
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    fmt = cell.number_format
    if type(value) is int and fmt and not fmt.strip("0"):
        return str(value).zfill(len(fmt))
    return value


def barcode(value):
    """Keep leading zeros. Never invent the missing tail of a rounded CSV exponent."""
    raw = str(value).strip()
    compact = re.sub(r"[   ]", "", raw)
    match = re.fullmatch(r"[+]?([0-9]+)(?:[.,]([0-9]+))?(?:[Ee][+]?([0-9]{1,3}))?", compact)
    if not match:
        return raw
    whole, fraction, exponent = match.groups()
    fraction = fraction or ""
    shift = int(exponent or "0")
    if shift > len(fraction) or fraction[shift:].strip("0"):
        return raw
    return whole + fraction[:shift]


def tabular(data, header):
    if data.startswith(b"PK"):
        with ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist()) > 64 * 1024 * 1024 or len(z.infolist()) > 1000:
                raise DomainError("Слишком большой файл Excel")
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
        try:
            sheet = book.worksheets[0]
            for row in sheet.iter_rows(min_row=header, max_col=min(sheet.max_column or 256, 256)):
                yield [excel_value(c) for c in row]
        finally:
            book.close()
    else:
        try:
            content = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            content = data.decode("cp1251")
        lines = io.StringIO(content, newline="")
        for _ in range(header - 1):
            next(lines, None)
        sample = lines.readline()
        lines.seek(0)
        for _ in range(header - 1):
            next(lines, None)
        yield from csv.reader(lines, delimiter=max(";\t,|", key=sample.count), strict=True)


def column_index(value):
    if value.isascii() and value.isdecimal() and len(value) <= 5:
        number = int(value)
    elif value.isascii() and value.isalpha() and len(value) <= 3:
        number = column_index_from_string(value.upper())
    else:
        number = 0
    if not 1 <= number <= 16384:
        raise DomainError("Укажите букву или номер столбца, например C или 3")
    return number - 1


def raw_rows(data, header, fields, positional):
    if data.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"<"):
        for _, node in iterparse(io.BytesIO(data), events=("end",)):
            if node.tag.split("}")[-1] == "offer":
                row = {"@" + k: v for k, v in node.attrib.items()}
                for child in node:
                    key = child.tag.split("}")[-1]
                    if key == "param":
                        key = "param:" + child.get("name", "")
                    row[key] = (child.text or "").strip()
                yield row
                node.clear()
        return
    rows = tabular(data, max(1, header))
    if positional:
        positions = {v: column_index(v) for v in fields.values() if v}
        if header:
            next(rows, None)
        for row in rows:
            yield {v: row[i] for v, i in positions.items() if i < len(row)}
        return
    if not header:
        raise DomainError("Для поиска по названию укажите строку заголовков")
    names = [str(v or "").strip() for v in next(rows, [])]
    for row in rows:
        yield {k: v for k, v in zip(names, row, strict=False) if k}


def parse(data, fields, header=1, *, positional=False):
    if not data or len(data) > LIMIT:
        raise DomainError("Выберите непустой файл до 12 МБ")
    if not (fields.get("article") or fields.get("barcode")) or not fields.get("stock"):
        raise DomainError("Укажите поле остатка и артикул или штрихкод")
    result = {}
    found = set()
    for n, row in enumerate(raw_rows(data, header, fields, positional)):
        if n >= 50000:
            raise DomainError("В прайсе больше 50 000 строк")
        found.update(row)
        item = {}
        for key in FIELDS:
            value = row.get(fields.get(key))
            item[key] = "" if value is None else str(value).strip()
            if len(item[key]) > 500 or "\x00" in item[key]:
                raise DomainError("Проверьте длину и содержимое полей")
        item["barcode"] = barcode(item["barcode"])
        ident = (item["article"], item["barcode"])
        if not any(ident):
            continue
        if ident in result and result[ident] != item:
            raise DomainError("Разные строки с одинаковым артикулом и штрихкодом")
        result[ident] = item
    missing = [FIELDS[k] for k, v in fields.items() if v and v not in found]
    if missing:
        raise DomainError("Не найдены колонки: " + ", ".join(missing))
    if not result:
        raise DomainError("Не найдено товаров с артикулом или штрихкодом")
    return list(result.values())


def money(value):
    raw = str(value).strip() if value is not None else ""
    if not raw:
        return "—"
    match = re.fullmatch(r"([+-]?[0-9]+)(?:[.,]([0-9]+))?(?:₽|руб[.]?|RUB|RUR)?", "".join(raw.split()), re.I)
    if not match:
        return raw
    whole, fraction = match.groups()
    return whole + ("," + fraction if fraction and fraction.strip("0") else "") + "₽"


def amount(raw):
    text = money(raw)
    if text.endswith("₽") and re.fullmatch(r"[+-]?\d+(,\d+)?₽", text):
        return Decimal(text[:-1].replace(",", "."))
    return None
