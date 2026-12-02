"""身份与租户服务门面：向后兼容地聚合认证、邀请、绑定、成员与角色子服务。

固定契约（``app/api/deps.py`` 依赖，签名不得修改，见 docs/architecture.md）：

* ``load_authenticated_user(center, user_id) -> AuthenticatedUser | None``
* ``load_tenant_access(center, tenant_id, user_id) -> TenantAccessInfo | None``
* ``load_tenant_db_route(center, tenant_id) -> TenantDbRoute | None``
* ``is_platform_admin(center, user_id) -> bool``
"""

from __future__ import annotations

from app.core.permissions import Permission
from app.core.redis import revoke_user_sessions
from app.db.session import tenant_session
from app.modules.identity.auth_service import (
    RoleBindingChoice,
    ScopeChoice,
    authenticate,
    change_password,
    is_platform_admin,
    is_platform_ops,
    list_user_tenants,
    load_authenticated_user,
    load_tenant_access,
    load_tenant_db_route,
    platform_roles,
    record_login,
    run_in_transaction,
    user_payload,
    verify_step_up_password,
)
from app.modules.identity.auth_service import (
    _token_hash as _token_hash,
)
from app.modules.identity.binding_service import (
    _assemble_member_bindings as _assemble_member_bindings,
)
from app.modules.identity.binding_service import (
    _bindings_from_json as _bindings_from_json,
)
from app.modules.identity.binding_service import (
    _bindings_to_json as _bindings_to_json,
)
from app.modules.identity.binding_service import (
    _delete_bindings as _delete_bindings,
)
from app.modules.identity.binding_service import (
    _effective_for_bindings as _effective_for_bindings,
)
from app.modules.identity.binding_service import (
    _insert_binding as _insert_binding,
)
from app.modules.identity.binding_service import (
    _owner_role as _owner_role,
)
from app.modules.identity.binding_service import (
    _scope_payload as _scope_payload,
)
from app.modules.identity.binding_service import (
    _validate_bindings as _validate_bindings,
)
from app.modules.identity.binding_service import (
    _write_bindings as _write_bindings,
)
from app.modules.identity.binding_service import (
    member_bindings_payload,
)
from app.modules.identity.constants import (
    DEFAULT_STOCK_PLACE_CODE,
    PLATFORM_ROLE_ADMIN,
    PLATFORM_ROLE_OPS,
)
from app.modules.identity.invitation_service import (
    INVITATION_ACTIVATION_PATH,
    OWNER_INVITATION_AUDIT_ACTION,
    RESEND_INVITATION_AUDIT_ACTION,
    accept_invitation,
    apply_invitation_acceptance_tenant,
    apply_resend_invitation_tenant,
    create_member_invitation,
    finalize_invitation_acceptance_center,
    invitation_payload,
    invitation_url,
    issue_owner_invitation,
    latest_owner_invitation,
    preview_invitation,
    resend_invitation,
)
from app.modules.identity.invitation_service import (
    _accept_invitation_locked as _accept_invitation_locked,
)
from app.modules.identity.invitation_service import (
    _invitation_expired as _invitation_expired,
)
from app.modules.identity.invitation_service import (
    _load_invitation_by_token as _load_invitation_by_token,
)
from app.modules.identity.invitation_service import (
    _owner_email as _owner_email,
)
from app.modules.identity.invitation_service import (
    _owner_role_bindings_json as _owner_role_bindings_json,
)
from app.modules.identity.member_service import (
    apply_member_status_tenant,
    apply_transfer_owner_tenant,
    list_members,
    owner_removal_blocked,
    replace_member_bindings,
    transfer_owner,
    update_member_status,
)
from app.modules.identity.role_service import (
    _ROLE_DESCRIPTIONS as _ROLE_DESCRIPTIONS,
)
from app.modules.identity.role_service import (
    _ROLE_NAMES as _ROLE_NAMES,
)
from app.modules.identity.role_service import (
    _tenant_list_row_payload as _tenant_list_row_payload,
)
from app.modules.identity.role_service import (
    _validate_permission_codes as _validate_permission_codes,
)
from app.modules.identity.role_service import (
    bootstrap_payload,
    create_role,
    delete_role,
    list_roles,
    permission_codes_catalog,
    seed_predefined_roles,
    tenant_detail_payload,
    tenant_list_payload,
    tenant_list_payloads,
    update_role,
)
from app.shared.formatting import iso_utc, normalize_email

__all__ = [
    "DEFAULT_STOCK_PLACE_CODE",
    "INVITATION_ACTIVATION_PATH",
    "OWNER_INVITATION_AUDIT_ACTION",
    "PLATFORM_ROLE_ADMIN",
    "PLATFORM_ROLE_OPS",
    "Permission",
    "RESEND_INVITATION_AUDIT_ACTION",
    "RoleBindingChoice",
    "ScopeChoice",
    "accept_invitation",
    "apply_invitation_acceptance_tenant",
    "apply_member_status_tenant",
    "apply_resend_invitation_tenant",
    "apply_transfer_owner_tenant",
    "authenticate",
    "bootstrap_payload",
    "change_password",
    "create_member_invitation",
    "create_role",
    "delete_role",
    "finalize_invitation_acceptance_center",
    "invitation_payload",
    "invitation_url",
    "is_platform_admin",
    "is_platform_ops",
    "iso_utc",
    "issue_owner_invitation",
    "latest_owner_invitation",
    "list_members",
    "list_roles",
    "list_user_tenants",
    "load_authenticated_user",
    "load_tenant_access",
    "load_tenant_db_route",
    "member_bindings_payload",
    "normalize_email",
    "owner_removal_blocked",
    "permission_codes_catalog",
    "platform_roles",
    "preview_invitation",
    "record_login",
    "replace_member_bindings",
    "resend_invitation",
    "revoke_user_sessions",
    "run_in_transaction",
    "seed_predefined_roles",
    "tenant_detail_payload",
    "tenant_list_payload",
    "tenant_list_payloads",
    "tenant_session",
    "transfer_owner",
    "update_member_status",
    "update_role",
    "user_payload",
    "verify_step_up_password",
]
