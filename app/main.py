"""FastAPI application factory for #2413 (S3-SALES-030)."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api import router
from app.config import app_timezone
from app.config import database_url as env_database_url
from app.db import make_engine, make_session_factory
from app.iam import AuthError, resolve_auth_config
from app.price_rules import Conflict, Forbidden, Invalid, NotFound

OPENAPI_TAGS = [
    {"name": "价格规则集", "description": "草稿维护、发布校验与版本对比（S3-SALES-030）"},
]

FIELD_LABELS = {
    "site_id": "站点",
    "effective_from": "生效日",
    "copy_from": "复制来源版本",
    "details": "明细",
    "note": "备注",
    "limit": "每页条数",
    "offset": "偏移量",
    "status": "状态",
}


def _human(field: Any) -> str:
    text = ".".join(str(part) for part in field) if isinstance(field, (list, tuple)) else str(field)
    return FIELD_LABELS.get(text.split(".")[-1], text)


def _validation_message(error: dict[str, Any]) -> str:
    kind = error.get("type")
    if kind == "missing":
        return "缺少必填字段"
    if kind == "date_from_datetime_parsing" or kind == "date_parsing":
        return "日期格式必须为 YYYY-MM-DD"
    if kind in {"uuid_parsing", "uuid_type"}:
        return "必须是合法的 UUID"
    if kind == "string_pattern_mismatch":
        return "取值不在允许范围内"
    if kind in {"int_parsing", "int_type", "float_parsing"}:
        return "必须是数字"
    if kind in {"string_too_long", "string_too_short"}:
        return "长度不合法"
    if kind in {"greater_than_equal", "less_than_equal"}:
        return "超出允许范围"
    return str(error.get("msg") or "参数不合法")


async def invalid_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, Invalid)
    return JSONResponse(
        status_code=422,
        content={"detail": "价格规则校验失败，请逐条修正后重新发布", "errors": exc.errors},
    )


async def conflict_handler(_: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(exc)})


async def forbidden_handler(_: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=403, content={"detail": str(exc)})


async def not_found_handler(_: Request, exc: Exception) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": str(exc)})


async def request_validation_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    errors = [
        {
            "path": ".".join(str(part) for part in error.get("loc", ()) if part not in {"body", "query", "path"}),
            "message": _validation_message(error),
        }
        for error in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": "请求参数校验失败", "errors": errors})


async def auth_handler(_: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, AuthError)
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


def create_app(database_url: str | None = None, auth_mode: str | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        # Identity is resolved before serving: a misconfigured auth mode (stub in
        # production, missing HMAC secret) must stop the process, not degrade silently.
        mode, secret = resolve_auth_config(application.state.auth_mode_override)
        application.state.auth_mode = mode
        application.state.iam_secret = secret
        url = application.state.database_url or env_database_url()
        engine = make_engine(url)
        application.state.engine = engine
        application.state.session_factory = make_session_factory(engine)
        try:
            yield
        finally:
            engine.dispose()

    application = FastAPI(
        title="会员空间平台 · 价格规则集服务",
        description=(
            "价格规则集（draft/published/archived）的维护接口：列表、详情、新建（可复制版本）、"
            "整组替换、发布校验（6 条规则，422 逐条列路径）、版本对比，以及仅限草稿的删除。"
            "身份默认由网关签名（X-Principal + X-IAM-Signature，AUTH_MODE=hmac）；"
            "明文 X-Role 只在 AUTH_MODE=stub 的本地开发/测试模式生效，且生产环境拒绝启动。"
        ),
        version="1.0.0",
        openapi_tags=OPENAPI_TAGS,
        lifespan=lifespan,
        contact={"name": "S3-SALES-030 delivery"},
        license_info={"name": "Proprietary - delivered for the client"},
    )
    application.state.database_url = database_url
    application.state.auth_mode_override = auth_mode
    application.state.auth_mode = None
    application.state.iam_secret = None
    application.state.timezone = str(app_timezone()) if os.environ.get("APP_TIMEZONE") else "Asia/Shanghai"
    application.include_router(router)
    application.add_exception_handler(Invalid, invalid_handler)
    application.add_exception_handler(Conflict, conflict_handler)
    application.add_exception_handler(Forbidden, forbidden_handler)
    application.add_exception_handler(NotFound, not_found_handler)
    application.add_exception_handler(AuthError, auth_handler)
    application.add_exception_handler(RequestValidationError, request_validation_handler)

    @application.get("/healthz", tags=["运维"], summary="存活检查（不访问数据库）")
    def healthz() -> dict[str, str]:
        return {"status": "ok", "version": application.version}

    return application


app = create_app()
