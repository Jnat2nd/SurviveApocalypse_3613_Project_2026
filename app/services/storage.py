"""File storage abstraction: local disk (dev/tests) or Backblaze B2 (production).

Two areas exist:
  * public  - listing photos. Served through the Cloudflare Worker domain.
  * private - chat attachments. Only reachable via an authenticated API route
              that redirects to a short-lived presigned URL.

Only *keys* (e.g. ``listings/12/ab34.webp``) are stored in the database, never
URLs, so domains or buckets can change without migrating data.

Callers should do ``from app.services import storage`` and call
``storage.get_public_storage()`` so tests can monkeypatch the factories.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

from app.config import get_settings

PUBLIC_CACHE_CONTROL = "public, max-age=31536000, immutable"
LOCAL_PUBLIC_DIR = Path("app/static/img")
LOCAL_PRIVATE_DIR = Path("app/uploads/messages")


class LocalStorage:
    """Writes to a directory. Used for development and the test suite."""

    def __init__(self, root: Path, public_prefix: str = "") -> None:
        self.root = Path(root)
        self.public_prefix = public_prefix.rstrip("/")

    def _path(self, key: str) -> Path:
        root = self.root.resolve()
        path = (root / key).resolve()
        if not path.is_relative_to(root):
            raise ValueError("invalid storage key")
        return path

    def put(
        self,
        key: str,
        data: bytes,
        content_type: str,
        cache_control: str | None = None,
    ) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def local_path(self, key: str) -> Path | None:
        path = self._path(key)
        return path if path.is_file() else None

    def public_url(self, key: str) -> str:
        return f"{self.public_prefix}/{quote(key)}"

    def presigned_url(self, key: str, **_: object) -> str | None:
        # None tells the router to stream the file itself with FileResponse.
        return None


class B2Storage:
    """Backblaze B2 through its S3-compatible API."""

    def __init__(self, bucket: str, public_base_url: str = "") -> None:
        import boto3
        from botocore.config import Config

        settings = get_settings()
        self.bucket = bucket
        self.public_base_url = public_base_url.rstrip("/")
        self.client = boto3.client(
            "s3",
            endpoint_url=settings.b2_endpoint_url,
            aws_access_key_id=settings.b2_key_id,
            aws_secret_access_key=settings.b2_application_key,
            config=Config(
                signature_version="s3v4",
                retries={"max_attempts": 3, "mode": "standard"},
                connect_timeout=5,
                read_timeout=15,
                # Newer boto3 adds checksum headers that B2 can reject.
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            ),
        )

    def put(
        self,
        key: str,
        data: bytes,
        content_type: str,
        cache_control: str | None = None,
    ) -> None:
        extra = {"CacheControl": cache_control} if cache_control else {}
        self.client.put_object(
            Bucket=self.bucket,
            Key=key,
            Body=data,
            ContentType=content_type,
            **extra,
        )

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=key)

    def exists(self, key: str) -> bool:
        from botocore.exceptions import ClientError

        try:
            self.client.head_object(Bucket=self.bucket, Key=key)
        except ClientError:
            return False
        return True

    def local_path(self, key: str) -> Path | None:
        return None

    def public_url(self, key: str) -> str:
        return f"{self.public_base_url}/{quote(key)}"

    def presigned_url(
        self,
        key: str,
        *,
        expires: int = 120,
        filename: str | None = None,
        content_type: str | None = None,
        inline: bool = True,
        **_: object,
    ) -> str:
        params: dict[str, str] = {"Bucket": self.bucket, "Key": key}
        if filename:
            safe = filename.replace('"', "").replace("\\", "")
            disposition = "inline" if inline else "attachment"
            params["ResponseContentDisposition"] = (
                f"{disposition}; filename*=UTF-8''{quote(safe)}"
            )
        if content_type:
            params["ResponseContentType"] = content_type
        return self.client.generate_presigned_url(
            "get_object", Params=params, ExpiresIn=expires
        )


@lru_cache
def get_public_storage():
    settings = get_settings()
    if settings.storage_backend.lower() == "b2":
        return B2Storage(settings.b2_public_bucket, settings.public_media_base_url)
    return LocalStorage(LOCAL_PUBLIC_DIR, "/static/img")


@lru_cache
def get_private_storage():
    settings = get_settings()
    if settings.storage_backend.lower() == "b2":
        return B2Storage(settings.b2_private_bucket)
    return LocalStorage(LOCAL_PRIVATE_DIR)


def clear_storage_cache() -> None:
    get_public_storage.cache_clear()
    get_private_storage.cache_clear()
