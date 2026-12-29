"""RFC 7807 problem+json errors with stable `type` codes.

Responses never echo request input: validation errors keep only `loc`, `msg` and `type`,
because request bodies can contain the raw research question.
"""

from collections.abc import Mapping
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from kenya_case_research.logs import get_logger
from starlette.exceptions import HTTPException as StarletteHTTPException

log = get_logger(__name__)
PROBLEM_JSON = "application/problem+json"

_HTTP_TYPES = {404: "route.not_found", 405: "route.method_not_allowed"}


class ProblemError(Exception):
    def __init__(
        self,
        type: str,
        title: str,
        status: int,
        detail: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(type)
        self.type, self.title, self.status = type, title, status
        self.detail, self.headers = detail, headers


def problem_response(
    request: Request,
    type: str,
    title: str,
    status: int,
    detail: str | None = None,
    headers: Mapping[str, str] | None = None,
    **extra: Any,
) -> JSONResponse:
    body = {
        "type": type,
        "title": title,
        "status": status,
        "detail": detail,
        "instance": request.url.path,
        **extra,
    }
    return JSONResponse(
        jsonable_encoder(body), status_code=status, media_type=PROBLEM_JSON, headers=headers
    )


async def _problem(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ProblemError)
    return problem_response(request, exc.type, exc.title, exc.status, exc.detail, exc.headers)


async def _http(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, StarletteHTTPException)
    title = HTTPStatus(exc.status_code).phrase
    code = _HTTP_TYPES.get(exc.status_code, f"http.{exc.status_code}")
    # exc.detail is deliberately not echoed.
    return problem_response(request, code, title, exc.status_code, headers=exc.headers)


async def _validation(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    issues = [{"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]} for e in exc.errors()]
    log.info("request_validation_failed", path=request.url.path, n_errors=len(issues))
    return problem_response(
        request, "request.validation", "Request validation failed", 422, errors=issues
    )


async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
    log.error("unhandled_exception", path=request.url.path, exc_info=exc)
    return problem_response(request, "server.error", "Internal Server Error", 500)


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ProblemError, _problem)
    app.add_exception_handler(StarletteHTTPException, _http)
    app.add_exception_handler(RequestValidationError, _validation)
    app.add_exception_handler(Exception, _unhandled)
