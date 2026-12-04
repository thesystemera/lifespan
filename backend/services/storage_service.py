import asyncio
import functools
import os
import re
import shutil
import uuid

import aiofiles
import boto3
from botocore.exceptions import BotoCoreError, ClientError

from core.config import get_settings
from core.document_filesystem import local_storage_path
from services import logger

settings = get_settings()

def _ensure_local_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)

@functools.lru_cache(maxsize=1)
def _s3_client():
    return boto3.client(
        "s3",
        endpoint_url=settings.S3_ENDPOINT_URL or None,
        aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
        aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
    )

def _safe_ext(filename: str) -> str:
    ext = re.sub(r"[^a-z0-9]", "", os.path.splitext(filename or "")[1].lower())[:16]
    return f".{ext}" if ext else ""

def get_user_storage_bytes(user_id: str) -> dict:
    if settings.STORAGE_TYPE == "s3":
        return _s3_user_storage(user_id)

    total = 0
    count = 0
    base = settings.LOCAL_UPLOAD_DIR

    dirs_to_walk = [
        os.path.join(base, str(user_id)),
        os.path.join(base, "wearable_exports", str(user_id)),
        os.path.join(base, "memories", str(user_id)),
    ]

    for d in dirs_to_walk:
        if os.path.isdir(d):
            for root, _dirs, files in os.walk(d):
                for f in files:
                    fpath = os.path.join(root, f)
                    try:
                        total += os.path.getsize(fpath)
                        count += 1
                    except OSError:
                        pass

    avatar_dir = os.path.join(base, "avatars")
    if os.path.isdir(avatar_dir):
        prefix = f"profile_{user_id}"
        for name in os.listdir(avatar_dir):
            if name.startswith(prefix):
                try:
                    total += os.path.getsize(os.path.join(avatar_dir, name))
                    count += 1
                except OSError:
                    pass

    return {"used_bytes": total, "file_count": count}

def _s3_user_storage(user_id: str) -> dict:
    s3 = _s3_client()
    total = 0
    count = 0
    paginator = s3.get_paginator("list_objects_v2")
    try:
        for page in paginator.paginate(Bucket=settings.S3_BUCKET, Prefix=f"{user_id}/"):
            for obj in page.get("Contents", []):
                total += obj["Size"]
                count += 1
    except (BotoCoreError, ClientError, OSError) as exc:
        logger.warning("S3 storage scan failed for %s: %s", user_id, exc)
    return {"used_bytes": total, "file_count": count}

def delete_user_files(user_id: str) -> None:
    if settings.STORAGE_TYPE == "s3":
        _s3_delete_user_prefix(user_id)
        return

    base = settings.LOCAL_UPLOAD_DIR

    dirs_to_remove = [
        os.path.join(base, str(user_id)),
        os.path.join(base, "wearable_exports", str(user_id)),
        os.path.join(base, "memories", str(user_id)),
    ]

    for d in dirs_to_remove:
        if os.path.isdir(d):
            try:
                shutil.rmtree(d)
            except OSError as exc:
                logger.warning("Failed to remove %s: %s", d, exc)

    avatar_dir = os.path.join(base, "avatars")
    if os.path.isdir(avatar_dir):
        prefix = f"profile_{user_id}"
        for name in os.listdir(avatar_dir):
            if name.startswith(prefix):
                try:
                    os.remove(os.path.join(avatar_dir, name))
                except OSError as exc:
                    logger.warning("Failed to remove avatar %s: %s", name, exc)

def _s3_delete_user_prefix(user_id: str) -> None:
    s3 = _s3_client()
    paginator = s3.get_paginator("list_objects_v2")
    try:
        for page in paginator.paginate(Bucket=settings.S3_BUCKET, Prefix=f"{user_id}/"):
            objects = page.get("Contents", [])
            if objects:
                s3.delete_objects(
                    Bucket=settings.S3_BUCKET,
                    Delete={"Objects": [{"Key": o["Key"]} for o in objects]},
                )
    except (BotoCoreError, ClientError, OSError) as exc:
        logger.warning("S3 user deletion failed for %s: %s", user_id, exc)

def _write_s3(file_key: str, content: bytes, content_type: str) -> None:
    _s3_client().put_object(
        Bucket=settings.S3_BUCKET,
        Key=file_key,
        Body=content,
        ContentType=content_type,
    )

def _delete_s3(file_key: str) -> None:
    _s3_client().delete_object(Bucket=settings.S3_BUCKET, Key=file_key)

def _read_s3(file_key: str) -> bytes:
    return _s3_client().get_object(Bucket=settings.S3_BUCKET, Key=file_key)["Body"].read()

def _remove_local(path: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        pass

async def _write_local(file_key: str, content: bytes) -> None:
    dest_path = local_storage_path(file_key)
    await asyncio.to_thread(_ensure_local_dir, os.path.dirname(dest_path))
    async with aiofiles.open(dest_path, "wb") as f:
        await f.write(content)

async def _store_file(file_key: str, content: bytes, content_type: str = "application/octet-stream") -> None:
    if settings.STORAGE_TYPE == "s3":
        await asyncio.to_thread(_write_s3, file_key, content, content_type)
    else:
        await _write_local(file_key, content)

async def delete_file(file_key: str) -> None:
    if not file_key:
        return
    try:
        if settings.STORAGE_TYPE == "s3":
            await asyncio.to_thread(_delete_s3, file_key)
            return

        await asyncio.to_thread(_remove_local, local_storage_path(file_key))
    except (BotoCoreError, ClientError, OSError, ValueError) as exc:
        logger.warning("Failed to delete stored file %s: %s", file_key, exc)

async def read_bytes(file_key: str) -> bytes:
    if settings.STORAGE_TYPE == "s3":
        return await asyncio.to_thread(_read_s3, file_key)
    async with aiofiles.open(local_storage_path(file_key), "rb") as f:
        return await f.read()

async def read_bytes_or_none(file_key: str) -> bytes | None:
    if not file_key:
        return None
    try:
        return await read_bytes(file_key)
    except (BotoCoreError, ClientError, OSError, ValueError) as exc:
        logger.warning("Stored file unavailable %s: %s", file_key, exc)
        return None

def _new_file_key(filename: str, user_id: str) -> str:
    return f"{user_id}/{uuid.uuid4().hex}{_safe_ext(filename)}"

async def upload_bytes(content: bytes, filename: str, user_id: str = "system") -> str:
    file_key = _new_file_key(filename, user_id)
    await _store_file(file_key, content)
    return file_key

def _upload_s3_file(path: str, file_key: str) -> None:
    _s3_client().upload_file(path, settings.S3_BUCKET, file_key, ExtraArgs={"ContentType": "application/octet-stream"})

def _copy_local_file(path: str, file_key: str) -> None:
    dest_path = local_storage_path(file_key)
    _ensure_local_dir(os.path.dirname(dest_path))
    shutil.copyfile(path, dest_path)

async def upload_file(path: str, filename: str, user_id: str = "system") -> str:
    file_key = _new_file_key(filename, user_id)
    if settings.STORAGE_TYPE == "s3":
        await asyncio.to_thread(_upload_s3_file, path, file_key)
    else:
        await asyncio.to_thread(_copy_local_file, path, file_key)
    return file_key