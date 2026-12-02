"""租户开通流水线各步骤实现（建库、Alembic 迁移、初始数据、订阅、邀请、激活）。"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy import text

from app.core.errors import AppError, ErrorCode
from app.core.security import decrypt_secret, encrypt_secret, random_token, sha256_hex
from app.db.base import utcnow
from app.db.session import tenant_engines
from app.modules.access.service import ensure_tenant_settings
from app.modules.identity import repository as repo
from app.modules.identity.constants import (
    DEFAULT_STOCK_PLACE_CODE,
    DEFAULT_STOCK_PLACE_NAME,
    TENANT_DATABASE_READY,
    InvitationStatus,
    MembershipStatus,
    ProvisioningStep,
    TenantStatus,
)
from app.modules.identity.models_center import TenantDatabase, TenantInvitation
from app.modules.identity.provisioning_jobs import (
    _DB_IDENTIFIER_PATTERN,
    BACKEND_DIR,
    DEFAULT_FEATURE_CODES,
    _ensure_job_rows,
    _ensure_owner_membership,
    _ensure_user,
    _mask_url,
    _ProvisionContext,
)
from app.modules.identity.service import (
    RoleBindingChoice,
    ScopeChoice,
    run_in_transaction,
    seed_predefined_roles,
)
from app.shared.quotas import init_default_subscription

logger = logging.getLogger(__name__)


def _prov():
    from app.modules.identity import provisioning

    return provisioning


def _step_register(context: _ProvisionContext) -> None:
    """中心库登记校验：确认租户行、负责人成员与开通任务行存在。"""
    tenant = context.tenant
    if tenant.owner_user_id is None:
        if not context.owner_email:
            raise AppError(ErrorCode.VALIDATION_ERROR, "缺少租户负责人")
        owner = _ensure_user(context.center, context.owner_email)
        with run_in_transaction(context.center):
            tenant.owner_user_id = int(owner.id)
            context.center.add(tenant)
    owner = repo.get_user(context.center, int(tenant.owner_user_id))
    if owner is None:
        raise AppError(ErrorCode.VALIDATION_ERROR, "负责人账号不存在")
    context.owner_email = owner.email
    with run_in_transaction(context.center):
        _ensure_owner_membership(context.center, int(tenant.id), int(owner.id))
        _ensure_job_rows(context.center, int(tenant.id))


def _tenant_database_name(code: str) -> str:
    suffix = re.sub(r"[^a-z0-9_]", "_", (code or "").lower())
    return _ensure_identifier(f"{_prov().settings.tenant_db_prefix}{suffix}")


def _tenant_database_username(tenant_id: int) -> str:
    return _ensure_identifier(f"{_prov().settings.tenant_db_user_prefix}{tenant_id}")


def _ensure_identifier(value: str) -> str:
    candidate = (value or "").strip()
    if not _DB_IDENTIFIER_PATTERN.match(candidate):
        raise AppError(ErrorCode.VALIDATION_ERROR, f"非法数据库标识: {candidate}")
    return candidate


def _create_database_and_user(database_name: str, username: str, password: str) -> None:
    """运维身份执行建库建号；账号只授予本库 DML 权限。"""
    database_name = _ensure_identifier(database_name)
    username = _ensure_identifier(username)
    engine = _prov().provisioner_engine()
    statements = [
        f"CREATE DATABASE IF NOT EXISTS `{database_name}` "
        "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci",
        f"CREATE USER IF NOT EXISTS '{username}'@'%' IDENTIFIED BY '{password}'",
        f"ALTER USER '{username}'@'%' IDENTIFIED BY '{password}'",
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON `{database_name}`.* TO '{username}'@'%'",
        "FLUSH PRIVILEGES",
    ]
    with engine.connect() as connection:
        for statement in statements:
            connection.execute(text(statement))


def _step_create_database(context: _ProvisionContext) -> None:
    """创建业务库与受限账号（幂等：库 / 账号已存在时只更新凭据）。"""
    app_settings = _prov().settings
    tenant = context.tenant
    database = repo.get_tenant_database(context.center, int(tenant.id))
    database_name = _tenant_database_name(tenant.code)
    username = _tenant_database_username(int(tenant.id))
    if database is not None and database.status == TENANT_DATABASE_READY and database.password_cipher:
        # 已存在可用路由：沿用原凭据并重放幂等 DDL（库被误删时也能恢复）
        try:
            password = decrypt_secret(database.password_cipher)
        except Exception:  # noqa: BLE001 - 密文失效时重建凭据
            logger.warning("租户 %s 数据库凭据失效，重新生成", tenant.id)
        else:
            _create_database_and_user(database.database_name, database.username, password)
            context.state["route_ready"] = True
            return
    password = random_token(24)
    _create_database_and_user(database_name, username, password)
    with run_in_transaction(context.center):
        if database is None:
            database = TenantDatabase(
                tenant_id=int(tenant.id),
                host=app_settings.tenant_db_host,
                port=int(app_settings.tenant_db_port),
                database_name=database_name,
                username=username,
                password_cipher=encrypt_secret(password),
                credentials_version=1,
                schema_version="",
                status=TENANT_DATABASE_READY,
                last_migrated_at=None,
            )
            context.center.add(database)
        else:
            database.host = app_settings.tenant_db_host
            database.port = int(app_settings.tenant_db_port)
            database.database_name = database_name
            database.username = username
            database.password_cipher = encrypt_secret(password)
            database.credentials_version = int(database.credentials_version or 1) + 1
            database.status = TENANT_DATABASE_READY
            context.center.add(database)
        context.center.flush()
    tenant_engines.invalidate_tenant(int(tenant.id))


def _migration_url(database_name: str) -> str:
    """迁移使用运维身份连接目标租户库（业务账号没有 DDL 权限）。"""
    from urllib.parse import urlsplit, urlunsplit

    app_settings = _prov().settings
    base_url = app_settings.provisioner_database_url or app_settings.center_database_url
    parts = urlsplit(base_url)
    return urlunsplit((parts.scheme, parts.netloc, f"/{database_name}", parts.query, ""))


def _read_schema_version(database_name: str) -> str:
    try:
        with _prov().provisioner_engine().connect() as connection:
            value = connection.execute(
                text(f"SELECT version_num FROM `{_ensure_identifier(database_name)}`.alembic_version LIMIT 1")
            ).scalar()
        return str(value or "")
    except Exception:  # noqa: BLE001 - 版本读取失败不影响开通
        logger.warning("读取租户库 schema 版本失败 db=%s", database_name, exc_info=True)
        return ""


def _step_run_migrations(context: _ProvisionContext) -> None:
    """执行租户库迁移（独立子进程，使用运维身份连接）。"""
    tenant = context.tenant
    database = repo.get_tenant_database(context.center, int(tenant.id))
    if database is None:
        raise AppError(ErrorCode.TENANT_DATABASE_UNAVAILABLE, "缺少租户数据库路由")
    db_url = _migration_url(database.database_name)
    command = [
        sys.executable,
        "-m",
        "alembic",
        "-c",
        "alembic/tenant.ini",
        "upgrade",
        "head",
    ]
    env = os.environ.copy()
    env["TENANT_DATABASE_URL"] = db_url
    completed = subprocess.run(
        command,
        cwd=str(BACKEND_DIR),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=600,
        check=False,
    )
    if completed.returncode != 0:
        tail = (completed.stderr or completed.stdout or "").strip().splitlines()[-8:]
        raise AppError(
            ErrorCode.INTERNAL_ERROR,
            "租户库迁移失败：" + _mask_url(" | ".join(tail))[:800],
        )
    schema_version = _read_schema_version(database.database_name)
    with run_in_transaction(context.center):
        database.schema_version = schema_version
        database.last_migrated_at = utcnow()
        database.status = TENANT_DATABASE_READY
        context.center.add(database)


def _tenant_db_session(context: _ProvisionContext):
    """按中心库路由打开租户库会话（流水线内部使用）。"""
    from app.core.context import TenantDbRoute

    tenant = context.tenant
    database = repo.get_tenant_database(context.center, int(tenant.id))
    if database is None:
        raise AppError(ErrorCode.TENANT_DATABASE_UNAVAILABLE, "缺少租户数据库路由")
    route = TenantDbRoute(
        tenant_id=int(database.tenant_id),
        host=database.host,
        port=int(database.port),
        database=database.database_name,
        username=database.username,
        password=decrypt_secret(database.password_cipher),
        credentials_version=int(database.credentials_version or 1),
    )
    return _prov().tenant_session(route)


def _step_init_settings(context: _ProvisionContext) -> None:
    """初始化租户设置（权限版本、时区、同步开关）与功能开关。"""
    tenant = context.tenant
    with _tenant_db_session(context) as db:
        with run_in_transaction(db):
            ensure_tenant_settings(db, int(tenant.id), timezone=tenant.timezone or "Asia/Shanghai")
            from app.modules.access.models_tenant import FeatureSetting

            enabled_codes: set[str] = set(
                db.execute(
                    text("SELECT feature_code FROM feature_settings WHERE tenant_id = :tenant_id"),
                    {"tenant_id": int(tenant.id)},
                ).scalars()
            )
            for feature_code in DEFAULT_FEATURE_CODES:
                if feature_code in enabled_codes:
                    continue
                db.add(
                    FeatureSetting(
                        tenant_id=int(tenant.id),
                        feature_code=feature_code,
                        enabled=feature_code != "stock_push",
                        config=None,
                    )
                )


def _step_init_roles(context: _ProvisionContext) -> None:
    """写入预置角色，并给负责人绑定 owner 角色（全部数据范围）。"""
    tenant = context.tenant
    if tenant.owner_user_id is None:
        raise AppError(ErrorCode.VALIDATION_ERROR, "缺少租户负责人")
    membership = repo.get_membership(context.center, int(tenant.id), int(tenant.owner_user_id))
    if membership is None:
        raise AppError(ErrorCode.VALIDATION_ERROR, "负责人成员关系不存在")
    with _tenant_db_session(context) as db:
        with run_in_transaction(db):
            roles = seed_predefined_roles(db, int(tenant.id))
            owner_role = roles.get("owner")
            if owner_role is None:
                raise AppError(ErrorCode.INTERNAL_ERROR, "预置所有者角色缺失")
            existing = [
                row[1]
                for row in repo.list_member_role_rows(db, int(tenant.id), [int(membership.id)])
            ]
            if not existing:
                from app.modules.identity.service import _write_bindings

                _write_bindings(
                    db,
                    tenant_id=int(tenant.id),
                    member_id=int(membership.id),
                    bindings=[
                        RoleBindingChoice(
                            role_id=int(owner_role.id),
                            scopes=(ScopeChoice(scope_type="all", scope_ids=()),),
                        )
                    ],
                    assigned_by=context.operator_user_id,
                )


def _step_init_stock_place(context: _ProvisionContext) -> None:
    """创建默认库存地点（幂等；库存地点表由 catalog/inventory 迁移创建）。"""
    tenant = context.tenant
    with _tenant_db_session(context) as db:
        with run_in_transaction(db):
            existing = db.execute(
                text("SELECT id FROM stock_places WHERE tenant_id = :tenant_id AND code = :code LIMIT 1"),
                {"tenant_id": int(tenant.id), "code": DEFAULT_STOCK_PLACE_CODE},
            ).first()
            if existing is not None:
                return
            db.execute(
                text(
                    "INSERT INTO stock_places (tenant_id, code, name, is_default, status) "
                    "VALUES (:tenant_id, :code, :name, :is_default, :status)"
                ),
                {
                    "tenant_id": int(tenant.id),
                    "code": DEFAULT_STOCK_PLACE_CODE,
                    "name": DEFAULT_STOCK_PLACE_NAME,
                    "is_default": True,
                    "status": "active",
                },
            )


def _step_init_subscription(context: _ProvisionContext) -> None:
    """绑定套餐与订阅；已有有效订阅时不重复创建。"""
    with run_in_transaction(context.center):
        init_default_subscription(context.center, context.tenant)


def _utc_after_seconds(seconds: int) -> datetime:
    return utcnow() + timedelta(seconds=seconds)


def _step_invite_owner(context: _ProvisionContext) -> None:
    """撤销旧邀请并发出新的负责人邀请（令牌原文只返回一次）。"""
    app_settings = _prov().settings
    tenant = context.tenant
    if tenant.owner_user_id is None:
        raise AppError(ErrorCode.VALIDATION_ERROR, "缺少租户负责人")
    owner = repo.get_user(context.center, int(tenant.owner_user_id))
    if owner is None:
        raise AppError(ErrorCode.VALIDATION_ERROR, "负责人账号不存在")
    membership = repo.get_membership(context.center, int(tenant.id), int(owner.id))
    if membership is None:
        raise AppError(ErrorCode.VALIDATION_ERROR, "负责人成员关系不存在")
    token = random_token()
    with _tenant_db_session(context) as db:
        roles = {role.code: role for role in repo.list_roles(db, int(tenant.id), include_disabled=True)}
        owner_role = roles.get("owner")
        role_binding_json = (
            [
                {
                    "role_id": int(owner_role.id),
                    "scopes": [{"scope_type": "all", "scope_ids": []}],
                }
            ]
            if owner_role is not None
            else []
        )
    with run_in_transaction(context.center):
        for stale in repo.list_pending_invitations(context.center, int(tenant.id), owner.email):
            stale.status = InvitationStatus.REVOKED.value
            context.center.add(stale)
        context.center.add(
            TenantInvitation(
                tenant_id=int(tenant.id),
                email=owner.email,
                token_hash=sha256_hex(token),
                role_ids=role_binding_json,
                status=InvitationStatus.PENDING.value,
                expires_at=_utc_after_seconds(int(app_settings.invitation_ttl_seconds)),
                invited_by=context.operator_user_id,
            )
        )
        context.center.flush()
    if context.result is not None:
        context.result.owner_invitation_token = token
    context.state["owner_invitation_token"] = token
    # 邀请已发出，负责人成员关系保持 invited，等待激活后变为 active
    # 已激活的负责人（重试开通）不回退成员状态
    if membership.status != MembershipStatus.ACTIVE.value:
        with run_in_transaction(context.center):
            membership.status = MembershipStatus.INVITED.value
            context.center.add(membership)


def _step_activate(context: _ProvisionContext) -> None:
    """标记租户 active（所有步骤成功后才会执行到这里）。"""
    tenant = repo.get_tenant(context.center, int(context.tenant.id))
    if tenant is None:
        raise AppError(ErrorCode.TENANT_NOT_FOUND)
    with run_in_transaction(context.center):
        tenant.status = TenantStatus.ACTIVE.value
        tenant.suspended_at = None
        tenant.suspended_reason = None
        context.center.add(tenant)


_STEP_HANDLERS: dict[ProvisioningStep, Callable[[_ProvisionContext], None]] = {
    ProvisioningStep.REGISTER: _step_register,
    ProvisioningStep.CREATE_DATABASE: _step_create_database,
    ProvisioningStep.RUN_MIGRATIONS: _step_run_migrations,
    ProvisioningStep.INIT_SETTINGS: _step_init_settings,
    ProvisioningStep.INIT_ROLES: _step_init_roles,
    ProvisioningStep.INIT_STOCK_PLACE: _step_init_stock_place,
    ProvisioningStep.INIT_SUBSCRIPTION: _step_init_subscription,
    ProvisioningStep.INVITE_OWNER: _step_invite_owner,
    ProvisioningStep.ACTIVATE: _step_activate,
}
