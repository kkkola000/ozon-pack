"""Read supplier snapshots. Keep stock, prices and identifiers as supplier text."""

import csv
import io
import ipaddress
import socket
import ssl
import time
from http.client import HTTPConnection
from urllib.parse import urljoin, urlsplit
from zipfile import ZipFile

from defusedxml.ElementTree import iterparse
from openpyxl import load_workbook
from openpyxl.utils import column_index_from_string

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


def download(url):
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
        ip = ipaddress.ip_address(addresses[0][4][0])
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


def tabular(data, header):
    if data.startswith(b"PK"):
        with ZipFile(io.BytesIO(data)) as z:
            if sum(i.file_size for i in z.infolist()) > 64 * 1024 * 1024 or len(z.infolist()) > 1000:
                raise DomainError("Слишком большой файл Excel")
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True, keep_links=False)
        try:
            sheet = book.worksheets[0]
            for row in sheet.iter_rows(min_row=header, max_col=min(sheet.max_column or 256, 256)):
                yield [
                    str(c.value).zfill(len(c.number_format))
                    if isinstance(c.value, int) and c.number_format and not c.number_format.strip("0")
                    else c.value
                    for c in row
                ]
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
