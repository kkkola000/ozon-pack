"""Document photos are public, bounded, decoded locally and never contain API headers."""

import io
import time

import httpx
import pytest
from PIL import Image

from pack_v2.integrations import product_images


def photo():
    data = io.BytesIO()
    Image.new("RGB", (450, 600), "#885b45").save(data, "PNG")
    return data.getvalue()


@pytest.mark.parametrize(
    "url",
    [
        "http://cdn1.ozone.ru/a.png",
        "https://127.0.0.1/a.png",
        "https://localhost/a.png",
        "https://ozone.ru.evil.invalid/a.png",
        "https://user:secret@cdn1.ozone.ru/a.png",
        "https://cdn1.ozone.ru:8443/a.png",
        "https://cdn1.ozone.ru/a.png#x",
        "file:///tmp/a.png",
    ],
)
def test_image_download_rejects_non_marketplace_or_non_public_urls(url):
    assert not product_images.allowed_url(url)
    assert product_images.load([url]) == {}


@pytest.mark.parametrize("host", ["cdn1.ozone.ru", "avatars.mds.yandex.net", "01.img.avito.st"])
def test_cached_thumbnail_preserves_photo_ratio_without_api_credentials(monkeypatch, host):
    url, requests = f"https://{host}/photo.png", []
    client_class = httpx.Client
    product_images._cache.clear()

    def handle(req):
        requests.append(req)
        assert "api-key" not in req.headers and "client-id" not in req.headers
        assert "authorization" not in req.headers and "cookie" not in req.headers
        return httpx.Response(200, content=photo())

    monkeypatch.setattr(
        product_images.httpx, "Client", lambda **kw: client_class(**kw, transport=httpx.MockTransport(handle))
    )
    result = product_images.load([url, url])
    assert product_images.load([url]) == result and len(requests) == 1
    image = Image.open(io.BytesIO(result[url]))
    assert image.size == (240, 320) and image.format == "JPEG"


@pytest.mark.parametrize("failure", ["redirect", "timeout", "invalid-image", "oversized"])
def test_missing_photo_does_not_become_an_arbitrary_fetch_or_a_broken_document(monkeypatch, failure):
    url, requests = "https://cdn1.ozone.ru/missing.png", []
    client_class = httpx.Client

    def handle(req):
        requests.append(req)
        if failure == "redirect":
            return httpx.Response(302, headers={"location": "https://127.0.0.1/private"})
        if failure == "timeout":
            raise httpx.ReadTimeout("synthetic timeout", request=req)
        return httpx.Response(
            200, content=b"x" * (product_images.MAX_BYTES + 1) if failure == "oversized" else b"not an image"
        )

    monkeypatch.setattr(
        product_images.httpx, "Client", lambda **kw: client_class(**kw, transport=httpx.MockTransport(handle))
    )
    assert product_images._fetch(url, time.monotonic() + 6) is None
    assert len(requests) == 1
