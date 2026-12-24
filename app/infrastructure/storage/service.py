import hashlib
import hmac
from datetime import UTC, datetime
from functools import lru_cache
from urllib.parse import quote, urlsplit

from app.core.config import get_settings

# boto3 is not available in the Cloudflare Python Workers runtime (bundle size / sync HTTP stack).
# The Worker branch below implements the small S3/R2 surface we use on top of Cloudflare fetch.
try:
    import boto3
except ImportError:  # pragma: no cover - Worker runtime without boto3
    boto3 = None


def _hmac_sha256(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode('utf-8'), hashlib.sha256).digest()


def _signing_key(secret: str, date_stamp: str, region: str) -> bytes:
    k_date = _hmac_sha256(('AWS4' + secret).encode('utf-8'), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, 's3')
    return _hmac_sha256(k_service, 'aws4_request')


def _canonical_query(params: dict[str, str]) -> str:
    return '&'.join(
        f'{quote(str(key), safe="-_.~")}={quote(str(value), safe="-_.~")}' for key, value in sorted(params.items())
    )


class _WorkerS3Client:
    """Minimal SigV4 S3/R2 client using Cloudflare's fetch API (HTTPS-capable in Workers)."""

    def __init__(self) -> None:
        settings = get_settings()
        self.region = settings.s3_region or 'us-east-1'
        self.endpoint = (settings.s3_endpoint_url or f'https://s3.{self.region}.amazonaws.com').rstrip('/')
        self.host = urlsplit(self.endpoint).netloc
        self.access_key = settings.s3_access_key_id or ''
        self.secret_key = settings.s3_secret_access_key or ''

    def _path(self, bucket: str, key: str) -> str:
        return f'/{quote(bucket, safe="-_.~")}/{quote(key, safe="/-_.~")}'

    def _signature(self, method: str, path: str, query: str, headers: dict[str, str], payload_hash: str, amz_date: str):
        date_stamp = amz_date[:8]
        signed_headers = ';'.join(sorted(headers))
        canonical_headers = ''.join(f'{name}:{headers[name]}\n' for name in sorted(headers))
        canonical_request = '\n'.join([method, path, query, canonical_headers, signed_headers, payload_hash])
        scope = f'{date_stamp}/{self.region}/s3/aws4_request'
        string_to_sign = '\n'.join(
            ['AWS4-HMAC-SHA256', amz_date, scope, hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()]
        )
        signature = hmac.new(
            _signing_key(self.secret_key, date_stamp, self.region), string_to_sign.encode('utf-8'), hashlib.sha256
        ).hexdigest()
        authorization = (
            f'AWS4-HMAC-SHA256 Credential={self.access_key}/{scope}, '
            f'SignedHeaders={signed_headers}, Signature={signature}'
        )
        return authorization, signature, scope

    async def _request(self, method: str, bucket: str, key: str, body: bytes | None = None, content_type: str | None = None) -> bytes:
        from app.infrastructure.worker_compat import fetch_bytes

        now = datetime.now(UTC)
        amz_date = now.strftime('%Y%m%dT%H%M%SZ')
        path = self._path(bucket, key)
        payload_hash = hashlib.sha256(body or b'').hexdigest()
        headers = {'host': self.host, 'x-amz-content-sha256': payload_hash, 'x-amz-date': amz_date}
        if content_type:
            headers['content-type'] = content_type
        authorization, _, _ = self._signature(method, path, '', headers, payload_hash, amz_date)
        send_headers = {name: value for name, value in headers.items() if name != 'host'}
        send_headers['authorization'] = authorization
        status, data = await fetch_bytes(
            method,
            f'{self.endpoint}{path}',
            headers=send_headers,
            body=body if method in {'PUT', 'POST'} else None,
            timeout=30.0,
        )
        if status >= 300:
            raise OSError(f'Object storage request failed with HTTP {status}')
        return data

    async def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str) -> None:
        await self._request('PUT', Bucket, Key, body=Body, content_type=ContentType)

    async def get_object(self, *, Bucket: str, Key: str) -> bytes:
        return await self._request('GET', Bucket, Key)

    async def delete_object(self, *, Bucket: str, Key: str) -> None:
        await self._request('DELETE', Bucket, Key)

    def _presign(self, method: str, bucket: str, key: str, expires_in: int) -> str:
        now = datetime.now(UTC)
        amz_date = now.strftime('%Y%m%dT%H%M%SZ')
        date_stamp = amz_date[:8]
        path = self._path(bucket, key)
        scope = f'{date_stamp}/{self.region}/s3/aws4_request'
        params = {
            'X-Amz-Algorithm': 'AWS4-HMAC-SHA256',
            'X-Amz-Credential': f'{self.access_key}/{scope}',
            'X-Amz-Date': amz_date,
            'X-Amz-Expires': str(int(expires_in)),
            'X-Amz-SignedHeaders': 'host',
        }
        query = _canonical_query(params)
        canonical_request = '\n'.join([method, path, query, f'host:{self.host}\n', 'host', 'UNSIGNED-PAYLOAD'])
        string_to_sign = '\n'.join(
            ['AWS4-HMAC-SHA256', amz_date, scope, hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()]
        )
        signature = hmac.new(
            _signing_key(self.secret_key, date_stamp, self.region), string_to_sign.encode('utf-8'), hashlib.sha256
        ).hexdigest()
        return f'{self.endpoint}{path}?{query}&X-Amz-Signature={signature}'

    def generate_presigned_url(self, ClientMethod: str, Params: dict, ExpiresIn: int = 1800) -> str:
        method = {'get_object': 'GET', 'put_object': 'PUT'}.get(ClientMethod, 'GET')
        return self._presign(method, Params['Bucket'], Params['Key'], ExpiresIn)


@lru_cache
def s3_client():
    if boto3 is None:
        return _WorkerS3Client()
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


def save_object(object_key: str, data: bytes, content_type: str):
    settings = get_settings()
    if settings.s3_bucket:
        if boto3 is None:
            return _worker_put_object(settings.s3_bucket, object_key, data, content_type)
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


async def _worker_put_object(bucket: str, object_key: str, data: bytes, content_type: str) -> str:
    await s3_client().put_object(Bucket=bucket, Key=object_key, Body=data, ContentType=content_type)
    return object_key


def read_object(object_key: str):
    settings = get_settings()
    if settings.s3_bucket:
        if boto3 is None:
            return _worker_get_object(settings.s3_bucket, object_key)
        return s3_client().get_object(Bucket=settings.s3_bucket, Key=object_key)['Body'].read()
    return (settings.media_root / object_key).read_bytes()


async def _worker_get_object(bucket: str, object_key: str) -> bytes:
    return await s3_client().get_object(Bucket=bucket, Key=object_key)


def delete_object(object_key: str):
    settings = get_settings()
    if settings.s3_bucket:
        if boto3 is None:
            return _worker_delete_object(settings.s3_bucket, object_key)
        s3_client().delete_object(Bucket=settings.s3_bucket, Key=object_key)
        return None
    path = settings.media_root / object_key
    if path.exists():
        path.unlink()
    return None


async def _worker_delete_object(bucket: str, object_key: str) -> None:
    await s3_client().delete_object(Bucket=bucket, Key=object_key)


def presigned_upload_url(object_key: str, content_type: str, expires_in: int = 900) -> str:
    settings = get_settings()
    if not settings.s3_bucket:
        return ''
    return s3_client().generate_presigned_url(
        'put_object',
        Params={'Bucket': settings.s3_bucket, 'Key': object_key, 'ContentType': content_type},
        ExpiresIn=expires_in,
    )
