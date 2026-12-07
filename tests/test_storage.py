from urllib.parse import parse_qs, urlparse

import pytest

from app.config import clear_settings_cache
from app.services import storage
from app.services.storage import B2Storage, LocalStorage


def test_local_storage_round_trip(tmp_path):
    store = LocalStorage(tmp_path, "/static/img")
    store.put("listings/1/a.webp", b"data", "image/webp")

    assert store.exists("listings/1/a.webp")
    assert store.local_path("listings/1/a.webp").read_bytes() == b"data"
    assert store.public_url("listings/1/a.webp") == "/static/img/listings/1/a.webp"

    store.delete("listings/1/a.webp")
    assert not store.exists("listings/1/a.webp")
    assert store.local_path("listings/1/a.webp") is None
    store.delete("listings/1/a.webp")  # deleting twice is not an error


@pytest.mark.parametrize("key", ["../escape.txt", "a/../../escape.txt", "/etc/passwd"])
def test_local_storage_refuses_keys_that_leave_its_root(tmp_path, key):
    store = LocalStorage(tmp_path)
    with pytest.raises(ValueError):
        store.put(key, b"x", "text/plain")
    with pytest.raises(ValueError):
        store.local_path(key)


def test_local_storage_has_no_presigned_urls(tmp_path):
    assert LocalStorage(tmp_path).presigned_url("k") is None


@pytest.fixture
def b2_settings(monkeypatch):
    monkeypatch.setenv("STORAGE_BACKEND", "b2")
    monkeypatch.setenv("B2_ENDPOINT_URL", "https://s3.us-west-004.backblazeb2.com")
    monkeypatch.setenv("B2_KEY_ID", "test-key-id")
    monkeypatch.setenv("B2_APPLICATION_KEY", "test-secret")
    monkeypatch.setenv("B2_PUBLIC_BUCKET", "pub-bucket")
    monkeypatch.setenv("B2_PRIVATE_BUCKET", "priv-bucket")
    monkeypatch.setenv("PUBLIC_MEDIA_BASE_URL", "https://media.example.com/")
    clear_settings_cache()
    storage.clear_storage_cache()
    yield
    monkeypatch.undo()
    clear_settings_cache()
    storage.clear_storage_cache()


def test_default_backend_is_local_so_no_credentials_are_needed():
    clear_settings_cache()
    storage.clear_storage_cache()
    assert isinstance(storage.get_public_storage(), LocalStorage)
    assert isinstance(storage.get_private_storage(), LocalStorage)


def test_b2_backend_builds_one_store_per_bucket(b2_settings):
    public = storage.get_public_storage()
    private = storage.get_private_storage()

    assert isinstance(public, B2Storage) and public.bucket == "pub-bucket"
    assert isinstance(private, B2Storage) and private.bucket == "priv-bucket"
    assert public.public_url("listings/1/a b.webp") == (
        "https://media.example.com/listings/1/a%20b.webp"
    )


def test_b2_presigned_url_is_short_lived_and_sets_the_download_name(b2_settings):
    private = storage.get_private_storage()

    url = private.presigned_url(
        "messages/5/abc.pdf",
        expires=120,
        filename='lease "final".pdf',
        content_type="application/pdf",
        inline=False,
    )

    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    assert "priv-bucket" in parsed.netloc + parsed.path
    assert "messages/5/abc.pdf" in parsed.path
    assert query["X-Amz-Expires"] == ["120"]
    assert "X-Amz-Signature" in query
    assert query["response-content-type"] == ["application/pdf"]
    disposition = query["response-content-disposition"][0]
    assert disposition.startswith("attachment;")
    assert '"' not in disposition
    assert "test-secret" not in url
