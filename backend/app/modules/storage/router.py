"""平台系统配置；全部接口只接受平台管理员会话。"""
from fastapi import APIRouter, Path
from pydantic import BaseModel, ConfigDict

from app.api.deps import CenterDb, PlatformAdmin
from app.core.http import ApiEnvelope, IdStr, success
from app.modules.storage import service
from app.modules.storage.schemas import (
    DefaultStorageInput,
    StorageProfileInput,
    StorageProfileUpdate,
)

router = APIRouter(prefix="/platform", tags=["system-settings"])


class StorageSettingsOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    default_storage_profile_id: IdStr | None = None
    profiles: list[dict] = []


class StorageProfileOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: IdStr


class StorageTestOut(BaseModel):
    model_config = ConfigDict(extra="allow")
    ok: bool = True


@router.get("/system-settings", summary="系统配置与对象存储账号", response_model=ApiEnvelope[StorageSettingsOut])
def get_system_settings(center: CenterDb, _: PlatformAdmin):
    return success(service.get_settings(center))


@router.post("/storage-profiles", summary="新增对象存储账号", response_model=ApiEnvelope[StorageProfileOut])
def create_storage_profile(body: StorageProfileInput, center: CenterDb, admin: PlatformAdmin):
    return success(service.save_profile(center, body, actor_user_id=admin.user_id))


@router.put("/storage-profiles/{profile_id}", summary="更新对象存储账号", response_model=ApiEnvelope[StorageProfileOut])
def update_storage_profile(body: StorageProfileUpdate, center: CenterDb, admin: PlatformAdmin, profile_id: int = Path(gt=0)):
    return success(service.save_profile(center, body, actor_user_id=admin.user_id, profile_id=profile_id))


@router.put("/system-settings/default-storage", summary="切换默认对象存储账号", response_model=ApiEnvelope[StorageSettingsOut])
def set_default_storage(body: DefaultStorageInput, center: CenterDb, admin: PlatformAdmin):
    return success(service.set_default(center, int(body.profile_id), version=body.version, actor_user_id=admin.user_id))


@router.post("/storage-profiles/{profile_id}/test", summary="检查存储桶连接", response_model=ApiEnvelope[StorageTestOut])
def test_storage_profile(center: CenterDb, _: PlatformAdmin, profile_id: int = Path(gt=0)):
    return success(service.test_profile(center, profile_id))
