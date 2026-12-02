"""【已废弃 / 非认证来源】把中心租户成员同步为租户本机账号（阶段二历史遗留）。

⚠️ 认证口径（批次2 起）：**中心库账号与成员关系是唯一认证来源**。
``tenant_local_users`` 表没有任何实际认证链路读取，只是早期「租户独立认证」的
历史数据副本；继续同步会产生第二套重复账号，属于安全风险，因此本工具默认禁用。

保留历史数据，不删除表。仅在明确知道影响时手工执行：

    python -m app.ops_tools.sync_local_users --tenant-id 3 --allow-deprecated

不要在任何自动任务/部署脚本中调用本工具；租户模式（deployment_mode=tenant）
的身份仍通过中心库账号与会话校验，绑定租户由 TENANT_ID 固定。
"""

from __future__ import annotations

import argparse
import sys

DEPRECATED_MESSAGE = (
    "已废弃：tenant_local_users 表已移除（不是认证来源），中心库账号/成员关系才是唯一认证来源。"
    "本工具保留作兼容性提示并始终拒绝执行。"
)


def sync(tenant_id: int, *, force_password: bool = False, allow_deprecated: bool = False) -> dict[str, int]:
    """历史遗留同步工具已下线，始终拒绝执行。"""
    del tenant_id, force_password, allow_deprecated
    raise RuntimeError(DEPRECATED_MESSAGE)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="【已废弃】同步中心成员到租户本机账号表（非认证来源，默认禁用）"
    )
    parser.add_argument("--tenant-id", type=int, default=0)
    parser.add_argument("--force-password", action="store_true")
    parser.add_argument(
        "--allow-deprecated",
        action="store_true",
        help="确认这是历史遗留操作、不会被任何认证链路使用后才允许执行",
    )
    args = parser.parse_args()
    if not args.allow_deprecated:
        print(DEPRECATED_MESSAGE, file=sys.stderr)
        return 2
    if not args.tenant_id:
        print("缺少 --tenant-id", file=sys.stderr)
        return 2
    print(sync(args.tenant_id, force_password=args.force_password, allow_deprecated=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
