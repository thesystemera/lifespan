import asyncio
import os
import shutil
import uuid

import aiofiles
import boto3
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import UploadFile

from core.config import get_settings
from services import logger

settings = get_settings()

def _ensure_local_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)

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
    s3 = boto3.client(
        "s3",
        endpoint_url=settings.S3_ENDPOINT_URL or None,
        aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
        aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
    )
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
    s3 = boto3.client(
        "s3",
        endpoint_url=settings.S3_ENDPOINT_URL or None,
        aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
        aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
    )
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
    s3 = boto3.client(
        "s3",
        endpoint_url=settings.S3_ENDPOINT_URL or None,
        aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
        aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
    )
    s3.put_object(
        Bucket=settings.S3_BUCKET,
        Key=file_key,
        Body=content,
        ContentType=content_type,
    )

def _delete_s3(file_key: str) -> None:
    s3 = boto3.client(
        "s3",
        endpoint_url=settings.S3_ENDPOINT_URL or None,
        aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
        aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
    )
    s3.delete_object(Bucket=settings.S3_BUCKET, Key=file_key)

async def _write_local(file_key: str, content: bytes) -> None:
    upload_dir = settings.LOCAL_UPLOAD_DIR
    dest_path = os.path.join(upload_dir, file_key)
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

        file_path = os.path.join(settings.LOCAL_UPLOAD_DIR, file_key)
        if os.path.exists(file_path):
            await asyncio.to_thread(os.remove, file_path)
    except (BotoCoreError, ClientError, OSError) as exc:
        logger.warning("Failed to delete stored file %s: %s", file_key, exc)

async def upload_bytes(content: bytes, filename: str, user_id: str = "system") -> str:
    ext = os.path.splitext(filename or "")[1]
    file_key = f"{user_id}/{uuid.uuid4().hex}{ext}"
    await _store_file(file_key, content)
    return file_key

async def upload(file: UploadFile, user_id: str, content_bytes: bytes = None) -> str:
    ext = os.path.splitext(file.filename or "")[1]
    file_key = f"{user_id}/{uuid.uuid4().hex}{ext}"
    content = content_bytes if content_bytes is not None else await file.read()
    await _store_file(file_key, content, file.content_type or "application/octet-stream")
    return file_key
