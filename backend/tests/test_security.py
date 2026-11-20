import asyncio

from app.security import normalize_base_url, safe_image_url


def test_normalize_base_url():
    assert normalize_base_url("http://127.0.0.1:8080/") == "http://127.0.0.1:8080"
    assert normalize_base_url(" https://qb.example.com:8443/ui/ ") == "https://qb.example.com:8443/ui"
    for bad in ("", "ftp://host", "http://", "javascript:alert(1)"):
        try:
            normalize_base_url(bad)
        except ValueError:
            continue
        raise AssertionError(f"should reject {bad!r}")


def test_safe_image_url_blocks_local_targets():
    async def check(url):
        return await safe_image_url(url)

    assert asyncio.run(check("https://example.com/a.jpg")) is True
    for bad in (
        "file:///etc/passwd",
        "http://localhost/a.jpg",
        "http://127.0.0.1/a.jpg",
        "http://169.254.169.254/latest/meta-data/",
        "http://metadata.google.internal/x.jpg",
        "http://printer.local/x.jpg",
    ):
        assert asyncio.run(check(bad)) is False, bad


def test_safe_image_url_strict_resolution():
    async def check(url):
        return await safe_image_url(url, strict=True)

    # A literal public IP resolves without DNS.
    assert asyncio.run(check("http://1.1.1.1/a.jpg")) is True
