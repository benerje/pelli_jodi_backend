import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import Counter, Histogram, generate_latest
from sqlalchemy import text

# Observability SDKs are optional in the Cloudflare Python Workers runtime.
try:
    import sentry_sdk
    from sentry_sdk.integrations.fastapi import FastApiIntegration
except ImportError:  # pragma: no cover - Worker runtime without sentry-sdk
    sentry_sdk = None
    FastApiIntegration = None

try:
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
except ImportError:  # pragma: no cover - Worker runtime without OpenTelemetry
    trace = TracerProvider = Resource = OTLPSpanExporter = BatchSpanProcessor = FastAPIInstrumentor = None
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.v1.router import api_router
from app.core.config import IS_WORKER_RUNTIME, get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware
from app.infrastructure.cache.redis import cache
from app.infrastructure.database.session import AsyncSessionLocal, dispose_engines
from app.shared.responses import ok
from app.websocket.handlers import chat_websocket, notifications_websocket

settings = get_settings()
configure_logging(settings.log_level)

REQUEST_COUNT = Counter('pellijodi_http_requests_total', 'HTTP requests', ['method', 'path', 'status'])
REQUEST_LATENCY = Histogram('pellijodi_http_request_duration_seconds', 'HTTP request latency', ['method', 'path'])


@asynccontextmanager
async def lifespan(app: FastAPI):
    if settings.sentry_dsn and sentry_sdk is not None:
        sentry_sdk.init(
            dsn=settings.sentry_dsn,
            integrations=[FastApiIntegration()],
            send_default_pii=False,
            environment=settings.environment,
        )
    if settings.otel_exporter_otlp_endpoint and TracerProvider is not None:
        provider = TracerProvider(resource=Resource.create({'service.name': settings.otel_service_name}))
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=settings.otel_exporter_otlp_endpoint)))
        trace.set_tracer_provider(provider)
        FastAPIInstrumentor.instrument_app(app)
    yield
    if not IS_WORKER_RUNTIME:
        # The workers ASGI adapter runs lifespan per request; Worker isolates own their
        # sockets/connections, so closing shared clients here would break subsequent requests.
        await cache.close()
        await dispose_engines()


app = FastAPI(
    title=settings.app_name,
    version='1.0.0',
    debug=settings.debug,
    lifespan=lifespan,
    docs_url='/docs',
    redoc_url='/redoc',
    openapi_url='/openapi.json',
)

if not IS_WORKER_RUNTIME:
    # Cloudflare's edge already compresses eligible responses; compressing here as well
    # results in double-gzipped bodies that clients cannot decode.
    app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(RequestContextMiddleware)
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=[host.strip() for host in settings.trusted_hosts.split(',') if host.strip()],
)
if settings.cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[origin.strip() for origin in settings.cors_origins.split(',') if origin.strip()],
        allow_credentials=False,
        allow_methods=['*'],
        allow_headers=['*'],
    )


@app.middleware('http')
async def timeout_middleware(request: Request, call_next):
    try:
        return await asyncio.wait_for(call_next(request), timeout=settings.request_timeout_seconds)
    except TimeoutError:
        return JSONResponse(status_code=504, content={'error': {'code': 'request_timeout', 'message': 'Request timed out.', 'details': None}})


@app.middleware('http')
async def metrics_middleware(request: Request, call_next):
    import time

    started = time.monotonic()
    response = await call_next(request)
    route = request.scope.get('route')
    path = getattr(route, 'path', request.url.path)
    REQUEST_COUNT.labels(request.method, path, str(response.status_code)).inc()
    REQUEST_LATENCY.labels(request.method, path).observe(time.monotonic() - started)
    return response


register_exception_handlers(app)
app.include_router(api_router, prefix=settings.api_v1_prefix)
app.add_api_websocket_route('/ws/chat/{conversation_id}', chat_websocket)
app.add_api_websocket_route('/ws/notifications', notifications_websocket)

if not settings.s3_bucket:
    app.mount('/media', StaticFiles(directory=settings.media_root, check_dir=False), name='media')


async def health_payload() -> tuple[dict, int]:
    database_ok = True
    try:
        async with AsyncSessionLocal() as db:
            await db.execute(text('SELECT 1'))
    except Exception:  # noqa: BLE001 - health reports degraded instead of crashing
        database_ok = False
    redis_ok = await cache.ping()
    return (
        {
            'status': 'ok' if database_ok else 'degraded',
            'database': database_ok,
            'redis': redis_ok,
            'cache': cache.metrics,
        },
        200 if database_ok else 503,
    )


@app.get('/health/', tags=['system'])
async def health():
    payload, status = await health_payload()
    return JSONResponse(status_code=status, content=ok(payload))


@app.get(f'{settings.api_v1_prefix}/health/', tags=['system'])
async def api_health():
    payload, status = await health_payload()
    return JSONResponse(status_code=status, content=ok(payload))


@app.get('/health/live/', tags=['system'])
async def liveness():
    return ok({'status': 'ok'})


@app.get('/health/ready/', tags=['system'])
async def readiness():
    payload, status = await health_payload()
    return JSONResponse(status_code=status, content=ok(payload))


@app.get('/metrics', include_in_schema=False)
async def metrics(request: Request):
    if settings.metrics_token and request.headers.get('Authorization') != f'Bearer {settings.metrics_token}':
        return JSONResponse(status_code=401, content={'detail': 'Unauthorized'})
    return PlainTextResponse(generate_latest(), media_type='text/plain; version=0.0.4')
