#!/usr/bin/env python
"""一次性幂等工具：将存量本地商品媒体（storage_provider='local'）迁至默认云对象存储并回写引用。

默认只执行 ``--dry-run`` 盘点；传入 ``--apply`` 后才执行上传与回写 ``files`` / ``product_images`` / ``product_skus``。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import select, update

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


def _rewrite_media_references(db, *, tenant_id: int, file_id: int, new_url: str) -> int:
    from app.core.config import settings
    from app.modules.catalog.models_tenant import ProductImage, ProductSku

    prefix = settings.api_prefix.rstrip("/")
    old_paths = (
        f"{prefix}/tenants/{int(tenant_id)}/products/media/{int(file_id)}",
        f"{prefix}/tenants/{int(tenant_id)}/products/media/{int(file_id)}/",
    )
    updated = 0
    for old_path in old_paths:
        res_img = db.execute(
            update(ProductImage)
            .where(ProductImage.tenant_id == int(tenant_id), ProductImage.url == old_path)
            .values(url=new_url)
        )
        res_sku = db.execute(
            update(ProductSku)
            .where(ProductSku.tenant_id == int(tenant_id), ProductSku.image_url == old_path)
            .values(image_url=new_url)
        )
        updated += int(res_img.rowcount or 0) + int(res_sku.rowcount or 0)
    return updated


def run_media_migration(
    *,
    apply: bool = False,
    tenant_id: int | None = None,
    batch_size: int = 100,
) -> dict[str, Any]:
    from app.core.config import settings
    from app.core.errors import AppError, ErrorCode
    from app.db.session import center_session, tenant_session
    from app.modules.storage import service as storage_service
    from app.modules.storage.models_tenant import FileRecord
    from app.modules.tasks.tenancy import active_tenant_ids, load_tenant_route

    media_root = Path(settings.catalog_media_dir).resolve()
    batch = max(1, min(int(batch_size), 500))

    with center_session() as center:
        storage_ready = storage_service.has_default_storage(center)
        if apply and not storage_ready:
            raise AppError(ErrorCode.VALIDATION_ERROR, "请先配置并启用默认云对象存储后再执行迁移")

    target_tenants = [int(tenant_id)] if tenant_id is not None else active_tenant_ids()
    report: dict[str, Any] = {
        "apply": bool(apply),
        "storage_ready": storage_ready,
        "tenants": {},
        "totals": {
            "candidates": 0,
            "migrated": 0,
            "missing_files": 0,
            "updated_image_refs": 0,
            "errors": 0,
        },
    }

    for tid in target_tenants:
        stats = {
            "candidates": 0,
            "migrated": 0,
            "missing_files": 0,
            "updated_image_refs": 0,
            "errors": 0,
        }
        try:
            with center_session() as center:
                route = load_tenant_route(center, int(tid))
            with tenant_session(route) as db:
                rows = (
                    db.execute(
                        select(FileRecord)
                        .where(
                            FileRecord.tenant_id == int(tid),
                            FileRecord.status == "active",
                            FileRecord.storage_provider == "local",
                            FileRecord.object_key.startswith(f"catalog/{int(tid)}/"),
                        )
                        .order_by(FileRecord.id.asc())
                        .limit(batch)
                    )
                    .scalars()
                    .all()
                )
                stats["candidates"] = len(rows)
                for row in rows:
                    file_path = (media_root / row.object_key).resolve()
                    if not file_path.is_relative_to(media_root) or not file_path.is_file():
                        stats["missing_files"] += 1
                        continue
                    if not apply:
                        continue
                    try:
                        data = file_path.read_bytes()
                        with center_session() as center:
                            uploaded = storage_service.upload_default(
                                center,
                                int(tid),
                                object_key=row.object_key,
                                data=data,
                                content_type=row.content_type or "application/octet-stream",
                            )
                        row.storage_provider = uploaded.provider
                        row.storage_profile_id = uploaded.profile_id
                        row.object_key = uploaded.object_key
                        row.url = uploaded.url
                        stats["migrated"] += 1
                        if uploaded.url:
                            stats["updated_image_refs"] += _rewrite_media_references(
                                db,
                                tenant_id=int(tid),
                                file_id=int(row.id),
                                new_url=uploaded.url,
                            )
                        db.commit()
                    except Exception:  # noqa: BLE001 - 单文件异常不阻断后续文件
                        db.rollback()
                        stats["errors"] += 1
        except Exception:  # noqa: BLE001
            stats["errors"] += 1

        report["tenants"][str(tid)] = stats
        for key in report["totals"]:
            report["totals"][key] += stats[key]

    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="将本地商品媒体迁至默认云对象存储")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="仅盘点本地待迁移媒体（默认）")
    mode.add_argument("--apply", action="store_true", help="上传至默认对象存储并回写数据库引用")
    parser.add_argument("--tenant-id", type=int, default=None, help="只迁移指定租户ID")
    parser.add_argument("--batch-size", type=int, default=100, help="单租户每批上限")
    args = parser.parse_args(argv)

    result = run_media_migration(
        apply=bool(args.apply),
        tenant_id=args.tenant_id,
        batch_size=args.batch_size,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result["totals"]["errors"] > 0 else 0


if __name__ == "__main__":
    raise SystemExit(main())
