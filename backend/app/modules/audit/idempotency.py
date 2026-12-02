"""租户级 HTTP 写接口防重幂等执行器（使用 idempotency_records，零外键）。"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import AppError, ErrorCode
from app.core.http import get_request_id
from app.db.base import utcnow
from app.modules.audit import repository as audit_repo
from app.modules.audit.models_tenant import IdempotencyRecord

IDEMPOTENCY_HEADER = "x-idempotency-key"
_STALE_PROCESSING_SECONDS = 300


def _canonical_request_hash(endpoint: str, payload: Any) -> str:
    encoded = jsonable_encoder(payload) if payload is not None else None
    raw = json.dumps(
        {"endpoint": endpoint, "payload": encoded},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def extract_idempotency_key(request: Request) -> str:
    key = (request.headers.get(IDEMPOTENCY_HEADER) or "").strip()
    if len(key) > 128:
        raise AppError(ErrorCode.VALIDATION_ERROR, "X-Idempotency-Key 长度不能超过 128 个字符")
    return key


def execute_idempotent(
    db: Session,
    *,
    tenant_id: int,
    idempotency_key: str,
    endpoint: str,
    payload: Any,
    fn: Callable[[], dict[str, Any]],
    status_code: int = 200,
    ttl_hours: int = 24,
) -> dict[str, Any] | JSONResponse:
    """执行幂等操作：

    * 若请求未携带 ``X-Idempotency-Key``，直接透传执行 ``fn()``（完全兼容既有客户端）；
    * 若携带幂等键：利用 ``(tenant_id, idempotency_key)`` 唯一约束防重，
      相同 ``request_hash`` 命中已完成记录时直接回放首次响应；不同载荷返回 ``409``。
    """
    if not idempotency_key:
        result = fn()
        return JSONResponse(status_code=status_code, content=result) if status_code != 200 else result

    req_hash = _canonical_request_hash(endpoint, payload)
    now = utcnow()
    expires_at = now + timedelta(hours=max(1, ttl_hours))

    row = IdempotencyRecord(
        tenant_id=int(tenant_id),
        idempotency_key=idempotency_key,
        endpoint=endpoint[:255],
        request_hash=req_hash,
        status="processing",
        expires_at=expires_at,
    )
    try:
        db.add(row)
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = audit_repo.get_idempotency_record(db, tenant_id, idempotency_key, lock=True)
        if existing is None:
            raise AppError(ErrorCode.CONFLICT, "相同幂等请求正在处理中，请稍后重试") from None
        if existing.expires_at is not None and existing.expires_at < now:
            existing.endpoint = endpoint[:255]
            existing.request_hash = req_hash
            existing.status = "processing"
            existing.response_code = None
            existing.response_body = None
            existing.expires_at = expires_at
            db.add(existing)
            db.commit()
            row = existing
        else:
            if existing.request_hash != req_hash:
                db.rollback()
                raise AppError(ErrorCode.CONFLICT, "同一幂等键不能用于不同请求内容") from None
            if existing.status == "completed" and existing.response_body is not None:
                cached = dict(existing.response_body)
                cached["request_id"] = get_request_id()
                code = int(existing.response_code or status_code)
                db.rollback()
                return JSONResponse(status_code=code, content=cached) if code != 200 else cached
            stale_cutoff = now - timedelta(seconds=_STALE_PROCESSING_SECONDS)
            if existing.updated_at is not None and existing.updated_at >= stale_cutoff:
                db.rollback()
                raise AppError(ErrorCode.CONFLICT, "相同幂等请求正在处理中，请稍后重试") from None
            existing.status = "processing"
            existing.expires_at = expires_at
            db.add(existing)
            db.commit()
            row = existing

    try:
        result = fn()
        # fn() 内部通常已提交业务事务，将结果落入幂等表
        target = db.get(IdempotencyRecord, int(row.id))
        if target is not None:
            target.status = "completed"
            target.response_code = int(status_code)
            target.response_body = jsonable_encoder(result)
            target.expires_at = utcnow() + timedelta(hours=max(1, ttl_hours))
            db.add(target)
            db.commit()
        return JSONResponse(status_code=status_code, content=result) if status_code != 200 else result
    except Exception:
        db.rollback()
        stale = db.get(IdempotencyRecord, int(row.id))
        if stale is not None and stale.status == "processing":
            db.delete(stale)
            db.commit()
        raise
