import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

logger = logging.getLogger(__name__)


class DomainError(Exception):
    def __init__(self, code: str, message: str, status_code: int = 400, details: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details


class AuthenticationError(DomainError):
    def __init__(self, message: str = 'Authentication is required or the session has expired.'):
        super().__init__('not_authenticated', message, 401)


class PermissionDeniedError(DomainError):
    def __init__(self, message: str = 'You do not have permission to perform this action.'):
        super().__init__('permission_denied', message, 403)


class NotFoundError(DomainError):
    def __init__(self, message: str = 'Resource not found.'):
        super().__init__('not_found', message, 404)


class RateLimitError(DomainError):
    def __init__(self, message: str = 'Too many attempts. Please try again later.'):
        super().__init__('rate_limited', message, 429)


def error_body(code: str, message: str, details: Any = None) -> dict:
    return {'error': {'code': code, 'message': message, 'details': details}}


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(DomainError)
    async def domain_handler(_request: Request, exc: DomainError):
        return JSONResponse(status_code=exc.status_code, content=error_body(exc.code, exc.message, exc.details))

    @app.exception_handler(RequestValidationError)
    async def validation_handler(_request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content=error_body('validation_error', 'Please correct the highlighted fields.', jsonable_encoder(exc.errors())),
        )

    @app.exception_handler(HTTPException)
    async def http_handler(_request: Request, exc: HTTPException):
        code = {401: 'not_authenticated', 403: 'permission_denied', 404: 'not_found'}.get(exc.status_code, 'http_error')
        return JSONResponse(status_code=exc.status_code, content=error_body(code, str(exc.detail)), headers=exc.headers)

    @app.exception_handler(Exception)
    async def unhandled_handler(request: Request, exc: Exception):
        logger.exception('Unhandled API error', extra={'path': request.url.path})
        return JSONResponse(status_code=500, content=error_body('server_error', 'An unexpected error occurred.'))
