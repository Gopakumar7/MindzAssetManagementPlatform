import asyncio
from contextlib import asynccontextmanager
import logging
from uuid import UUID, uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse

from app.api.v1.router import router as api_router
from app.core.config import settings
from app.core.logging_config import configure_logging
from app.core.security_metrics import security_metrics
from app.core.security_profile import security_profile_service
from app.database import engine
from app.scheduler import run_scheduler_loop

configure_logging()
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(
        'Starting MindZen ALCM with security profile=%s (forwarding=%s, metrics=%s, retention_days=%d)',
        security_profile_service.profile.value,
        security_profile_service.effective_audit_forwarding_mode,
        security_profile_service.metrics_enabled,
        security_profile_service.audit_retention_days,
    )
    stop_event = asyncio.Event()
    scheduler_task = None
    if settings.alert_schedule_enabled:
        scheduler_task = asyncio.create_task(run_scheduler_loop(engine, stop_event))
    try:
        yield
    finally:
        if scheduler_task is not None:
            stop_event.set()
            try:
                await asyncio.wait_for(scheduler_task, timeout=5.0)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                pass


app = FastAPI(
    title=settings.app_title,
    version=settings.app_version,
    description='MindZen ALCM / ITAM backend foundation',
    openapi_url='/openapi.json' if settings.app_env.casefold() in {'development', 'dev'} else None,
    docs_url='/docs' if settings.app_env.casefold() in {'development', 'dev'} else None,
    redoc_url='/redoc' if settings.app_env.casefold() in {'development', 'dev'} else None,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=['*'],
    allow_headers=['Content-Type', 'X-CSRF-Token', 'X-Request-ID', 'Idempotency-Key'],
)


@app.middleware('http')
async def add_request_id(request: Request, call_next):
    requested_id = request.headers.get('x-request-id', '')
    try:
        request_id = str(UUID(requested_id))
    except ValueError:
        request_id = str(uuid4())
    request.state.request_id = request_id
    response = await call_next(request)
    response.headers['X-Request-ID'] = request_id
    security_metrics.record_http_request(request.method, response.status_code)
    return response


@app.exception_handler(HTTPException)
async def http_exception_handler(_: Request, exc: HTTPException) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={'detail': exc.detail})


@app.exception_handler(Exception)
async def general_exception_handler(_: Request, exc: Exception) -> JSONResponse:
    logger.error('Unhandled request exception', exc_info=(type(exc), exc, exc.__traceback__))
    return JSONResponse(status_code=500, content={'detail': 'Internal server error'})


app.include_router(api_router, prefix=settings.api_prefix)


@app.get('/')
async def root() -> dict[str, str]:
    return {'service': settings.app_title, 'status': 'running'}


@app.get('/metrics', include_in_schema=False)
async def prometheus_metrics() -> PlainTextResponse:
    if not security_profile_service.metrics_enabled:
        raise HTTPException(status_code=404, detail='Metrics endpoint is not enabled for this security profile')
    return PlainTextResponse(
        content=security_metrics.render_prometheus(security_profile_service.profile.value),
        media_type='text/plain; version=0.0.4; charset=utf-8',
    )
