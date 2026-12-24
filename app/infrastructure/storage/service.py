from functools import lru_cache

import boto3

from app.core.config import get_settings


@lru_cache
def s3_client():
    settings = get_settings()
    return boto3.client(
        's3',
        region_name=settings.s3_region,
        endpoint_url=settings.s3_endpoint_url,
        aws_access_key_id=settings.s3_access_key_id,
        aws_secret_access_key=settings.s3_secret_access_key,
    )


def object_url(object_key: str) -> str:
    settings = get_settings()
    if not object_key:
        return ''
    if settings.cdn_base_url:
        return f'{settings.cdn_base_url.rstrip("/")}/{object_key}'
    if settings.s3_bucket:
        return s3_client().generate_presigned_url(
            'get_object',
            Params={'Bucket': settings.s3_bucket, 'Key': object_key},
            ExpiresIn=1800,
        )
    return f'/media/{object_key}'


def save_object(object_key: str, data: bytes, content_type: str) -> str:
    settings = get_settings()
    if settings.s3_bucket:
        s3_client().put_object(
            Bucket=settings.s3_bucket,
            Key=object_key,
            Body=data,
            ContentType=content_type,
        )
        return object_key
    path = settings.media_root / object_key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return object_key


def read_object(object_key: str) -> bytes:
    settings = get_settings()
    if settings.s3_bucket:
        return s3_client().get_object(Bucket=settings.s3_bucket, Key=object_key)['Body'].read()
    return (settings.media_root / object_key).read_bytes()


def delete_object(object_key: str) -> None:
    settings = get_settings()
    if settings.s3_bucket:
        s3_client().delete_object(Bucket=settings.s3_bucket, Key=object_key)
        return
    path = settings.media_root / object_key
    if path.exists():
        path.unlink()


def presigned_upload_url(object_key: str, content_type: str, expires_in: int = 900) -> str:
    settings = get_settings()
    if not settings.s3_bucket:
        return ''
    return s3_client().generate_presigned_url(
        'put_object',
        Params={'Bucket': settings.s3_bucket, 'Key': object_key, 'ContentType': content_type},
        ExpiresIn=expires_in,
    )
