"""Bounded public marketplace thumbnails for documents; never seller credentials."""

import io
import threading
import time
import warnings
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, wait
from urllib.parse import urljoin, urlsplit

import httpx
from PIL import Image, ImageOps, UnidentifiedImageError

MAX_BYTES = 4 * 1024 * 1024
MAX_PIXELS = 12_000_000
HOSTS = ("ozon.ru", "ozone.ru", "yandex.net", "yandex.ru", "avito.st", "avito.ru", "wbbasket.ru")
_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="picking-photo")
_cache, _lock = OrderedDict(), threading.Lock()


def allowed_url(url):
    if not isinstance(url, str) or len(url) > 4096 or "\\" in url or any(ord(c) < 33 for c in url):
        return False
    try:
        p = urlsplit(url)
        return bool(
            p.scheme == "https"
            and p.port in (None, 443)
            and not p.username
            and not p.password
            and not p.fragment
            and any(p.hostname == h or (p.hostname or "").endswith("." + h) for h in HOSTS)
        )
    except ValueError:
        return False


def thumbnail(data):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as original:
                if original.width * original.height > MAX_PIXELS:
                    return None
                image = ImageOps.exif_transpose(original)
                image.thumbnail((240, 320))
                rgba = image.convert("RGBA")
                rgb = Image.new("RGB", rgba.size, "white")
                rgb.paste(rgba, mask=rgba.getchannel("A"))
                out = io.BytesIO()
                rgb.save(out, "JPEG", quality=85)
                return out.getvalue()
    except (
        OSError,
        ValueError,
        UnidentifiedImageError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ):
        return None


def _fetch(url, deadline):
    original = url
    if time.monotonic() >= deadline:
        return None
    try:
        with httpx.Client(timeout=httpx.Timeout(2, connect=1), follow_redirects=False) as client:
            for _ in range(4):
                if not allowed_url(url) or time.monotonic() >= deadline:
                    return None
                with client.stream("GET", url, headers={"Accept": "image/*"}) as response:
                    if response.is_redirect:
                        url = urljoin(url, response.headers.get("location", ""))
                        continue
                    if response.status_code != 200:
                        return None
                    raw = bytearray()
                    for chunk in response.iter_bytes(chunk_size=65536):
                        if len(raw) + len(chunk) > MAX_BYTES or time.monotonic() >= deadline:
                            return None
                        raw.extend(chunk)
                result = thumbnail(raw)
                if result:
                    with _lock:
                        _cache[original] = (time.monotonic() + 3600, result)
                        _cache.move_to_end(original)
                        while len(_cache) > 256:
                            _cache.popitem(last=False)
                return result
    except (httpx.HTTPError, ValueError, OSError):
        return None
    return None


def load(urls):
    urls = {url for url in urls if allowed_url(url)}
    result, missing, now = {}, [], time.monotonic()
    with _lock:
        for url in urls:
            cached = _cache.get(url)
            if cached and cached[0] > now:
                result[url] = cached[1]
                _cache.move_to_end(url)
            else:
                missing.append(url)
    futures = {_pool.submit(_fetch, url, now + 6): url for url in missing}
    done, pending = wait(futures, timeout=6) if futures else ((), ())
    for future in pending:
        future.cancel()
    for future in done:
        data = future.result()
        if data:
            result[futures[future]] = data
    return result
