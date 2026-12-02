"""HTTP 响应封装与分页。

成功响应：``{"data": ..., "request_id": "..."}``
分页响应：``{"data": {"items": [...], "total": n, "page": p, "page_size": s}, "request_id": "..."}``
异步任务：返回 ``202`` + ``{"data": {"task_id": "..."}, "request_id": "..."}``
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import Query, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, WithJsonSchema

from app.core.context import get_request_id


def _coerce_id_str(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("ID 不能为布尔值")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return value.strip()
    return value


def _coerce_id_int(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("ID 不能为布尔值")
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned.isdigit():
            return int(cleaned)
    return value


IdStr = Annotated[
    str,
    BeforeValidator(_coerce_id_str),
    WithJsonSchema({"type": "string", "pattern": "^[0-9]+$"}),
]
IdInt = Annotated[
    int,
    BeforeValidator(_coerce_id_int),
    Field(gt=0),
]


class PageParams:
    """查询分页参数依赖。"""

    def __init__(
        self,
        page: int = Query(default=1, ge=1, description="页码，从 1 开始"),
        page_size: int = Query(default=20, ge=1, le=200, description="每页条数"),
    ) -> None:
        from app.core.config import settings

        self.page = page
        self.page_size = min(page_size, settings.max_page_size)


class PageMeta(BaseModel):
    total: int = Field(description="总条数")
    page: int = Field(description="当前页码")
    page_size: int = Field(description="每页条数")


class PageResult[T](BaseModel):
    items: list[T]
    total: int
    page: int
    page_size: int


class ApiEnvelope[T](BaseModel):
    """统一成功响应外包结构。"""

    model_config = ConfigDict(extra="allow")
    data: T
    request_id: str


class PagedData[T](BaseModel):
    """统一分页载体。"""

    model_config = ConfigDict(extra="allow")
    items: list[T]
    total: int
    page: int
    page_size: int


class PagedEnvelope[T](BaseModel):
    """统一分页响应外包结构。"""

    model_config = ConfigDict(extra="allow")
    data: PagedData[T]
    request_id: str


class ErrorDetail(BaseModel):
    model_config = ConfigDict(extra="allow")
    code: str
    message: str
    details: Any = None


class ErrorEnvelope(BaseModel):
    """统一错误响应结构。"""

    model_config = ConfigDict(extra="allow")
    error: ErrorDetail
    request_id: str


def success(data: Any = None) -> dict[str, Any]:
    return {"data": data, "request_id": get_request_id()}


def paged(items: list[Any], total: int, page: int, page_size: int) -> dict[str, Any]:
    return success({"items": items, "total": total, "page": page, "page_size": page_size})


def accepted(data: Any) -> JSONResponse:
    return JSONResponse(status_code=202, content=success(data))


def error_body(code: str, message: str, details: Any = None) -> dict[str, Any]:
    return {
        "error": {"code": code, "message": message, "details": details},
        "request_id": get_request_id(),
    }


def paginate_meta(total: int, page: int, page_size: int) -> dict[str, int]:
    return {"total": total, "page": page, "page_size": page_size}


def apply_deprecation_headers(
    response: Response,
    *,
    sunset: str,
    successor_url: str = "",
) -> None:
    """为即将下线的接口写入 RFC 8594 ``Deprecation`` / ``Sunset`` 与后继链接响应头。"""
    response.headers["Deprecation"] = "true"
    if sunset and sunset.strip():
        response.headers["Sunset"] = sunset.strip()
    if successor_url and successor_url.strip():
        response.headers["Link"] = f'<{successor_url.strip()}>; rel="successor-version"'
