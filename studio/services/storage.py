"""File storage on S3-compatible object storage (AWS S3 or Cloudflare R2), or local disk for dev.

Instagram fetches the final video from a public URL, so in production the bucket (or at least the
`final/` prefix) needs a public URL: R2 "public bucket" / custom domain, or S3 public-read objects.
"""
import shutil
from functools import lru_cache
from pathlib import Path

from django.conf import settings

from studio.conf import cfg


def _s3():
    return _s3_client(cfg.S3_ENDPOINT_URL or None, cfg.S3_ACCESS_KEY_ID, cfg.S3_SECRET_ACCESS_KEY, cfg.S3_REGION)


@lru_cache(maxsize=4)
def _s3_client(endpoint, key_id, secret, region):  # cached per credentials, so edits on the Settings page apply
    import boto3

    return boto3.client("s3", endpoint_url=endpoint, aws_access_key_id=key_id, aws_secret_access_key=secret,
                        region_name=region)


def _local_path(key: str) -> Path:
    path = Path(settings.MEDIA_ROOT) / key
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def upload(local_path, key: str, content_type: str = "application/octet-stream") -> str:
    if cfg.STORAGE_BACKEND == "local":
        shutil.copyfile(local_path, _local_path(key))
    else:
        _s3().upload_file(str(local_path), cfg.S3_BUCKET, key, ExtraArgs={"ContentType": content_type})
    return key


def download(key: str, local_path) -> Path:
    local_path = Path(local_path)
    local_path.parent.mkdir(parents=True, exist_ok=True)
    if cfg.STORAGE_BACKEND == "local":
        shutil.copyfile(_local_path(key), local_path)
    else:
        _s3().download_file(cfg.S3_BUCKET, key, str(local_path))
    return local_path


def upload_bytes(data: bytes, key: str, content_type: str = "application/octet-stream") -> str:
    if cfg.STORAGE_BACKEND == "local":
        _local_path(key).write_bytes(data)
    else:
        _s3().put_object(Bucket=cfg.S3_BUCKET, Key=key, Body=data, ContentType=content_type)
    return key


def read_bytes(key: str) -> bytes:
    if cfg.STORAGE_BACKEND == "local":
        return _local_path(key).read_bytes()
    return _s3().get_object(Bucket=cfg.S3_BUCKET, Key=key)["Body"].read()


def public_url(key: str) -> str:
    if cfg.STORAGE_PUBLIC_BASE_URL:
        return f"{cfg.STORAGE_PUBLIC_BASE_URL}/{key}"
    if cfg.STORAGE_BACKEND == "local":
        # Served by the app itself (studio.views.media_file). Relative when PUBLIC_BASE_URL is unset.
        return f"{settings.PUBLIC_BASE_URL}/media/{key}"
    # Fallback: a presigned URL valid for 7 days (works for Instagram and Telegram fetching).
    return _s3().generate_presigned_url(
        "get_object", Params={"Bucket": cfg.S3_BUCKET, "Key": key}, ExpiresIn=7 * 24 * 3600
    )


def playback_url(key: str) -> str:
    """URL for the browser on the review page. Local files are always served relative to the page
    itself, so a wrong or placeholder PUBLIC_BASE_URL can't break playback."""
    if cfg.STORAGE_BACKEND == "local":
        return f"/media/{key}"
    return public_url(key)


def list_keys(prefix: str) -> list[str]:
    if cfg.STORAGE_BACKEND == "local":
        base = Path(settings.MEDIA_ROOT) / prefix
        if not base.exists():
            return []
        return [str(p.relative_to(settings.MEDIA_ROOT)) for p in base.rglob("*") if p.is_file()]
    resp = _s3().list_objects_v2(Bucket=cfg.S3_BUCKET, Prefix=prefix)
    return [o["Key"] for o in resp.get("Contents", [])]
