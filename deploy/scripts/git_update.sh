#!/usr/bin/env bash
# =============================================================================
# 服务器 git 更新部署脚本（在 /opt/ventasync 仓库根目录执行）
#
# 用法：
#   bash deploy/scripts/git_update.sh
#   bash deploy/scripts/git_update.sh --pull
#   bash deploy/scripts/git_update.sh --build
#   bash deploy/scripts/git_update.sh --skip-migrate
#
# 行为：
#   1. git pull --ff-only（只允许快进，避免覆盖服务器改动）
#   2. 拉取镜像或构建镜像（配置 IMAGE_REGISTRY 且未传 --build 时默认 --pull）
#   3. 执行独立迁移发布任务（中心库 + 全部租户库）
#   4. 滚动启动 api/worker/scheduler/nginx（若存在 deploy/release.env 自动加载）
#
# 约定：
#   * deploy/.env 与 deploy/release.env 不入库，pull 不会覆盖服务器配置；
#   * 未配置 IMAGE_REGISTRY 时默认在本地构建镜像（frontend/Dockerfile 多阶段构建）；
#   * 脚本不处理备份，正式更新前请确认备份目录已有当日备份。
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEPLOY_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
REPO_ROOT="$(cd "${DEPLOY_DIR}/.." && pwd)"

SKIP_MIGRATE=0
FORCE_PULL=0
FORCE_BUILD=0
for arg in "$@"; do
    case "$arg" in
        --skip-migrate) SKIP_MIGRATE=1 ;;
        --pull) FORCE_PULL=1 ;;
        --build) FORCE_BUILD=1 ;;
        -h|--help)
            sed -n '2,23p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        *)
            printf '[git_update] 未知参数：%s\n' "$arg" >&2
            exit 2
            ;;
    esac
done

if [[ "${FORCE_PULL}" -eq 1 && "${FORCE_BUILD}" -eq 1 ]]; then
    printf '[git_update] --pull 与 --build 不能同时指定\n' >&2
    exit 2
fi

log() { printf '[git_update] %s\n' "$*"; }

cd "${REPO_ROOT}"

[[ -d .git ]] || { log "错误：${REPO_ROOT} 不是 git 工作树"; exit 2; }
[[ -f "${DEPLOY_DIR}/.env" ]] || { log "错误：缺少 ${DEPLOY_DIR}/.env（服务器配置不入库）"; exit 2; }

log "拉取最新代码（只允许 fast-forward）..."
git pull --ff-only

if [[ -n "$(git status --porcelain)" ]]; then
    log "警告：工作树存在未提交修改，请先检查（git status）"
fi

# 安全读取 .env / release.env，不执行 shell source
IFS=$'\t' read -r IMAGE_REGISTRY_VAL HTTP_PORT_VAL < <(
    python3 - "${DEPLOY_DIR}/.env" "${DEPLOY_DIR}/release.env" <<'PY'
import sys
from pathlib import Path


def parse_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if not key:
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        values[key] = val
    return values


merged = parse_env(Path(sys.argv[1]))
merged.update(parse_env(Path(sys.argv[2])))
registry = merged.get("IMAGE_REGISTRY", "").replace("\t", " ").replace("\n", "").strip()
http_port = merged.get("HTTP_PORT", "8081").replace("\t", " ").replace("\n", "").strip() or "8081"
print(f"{registry}\t{http_port}")
PY
)

cd "${DEPLOY_DIR}"
COMPOSE=(docker compose -f docker-compose.yml -f docker-compose.server.yml --env-file .env)
if [[ -f "${DEPLOY_DIR}/release.env" ]]; then
    COMPOSE+=(--env-file release.env)
fi

if [[ "${FORCE_PULL}" -eq 1 ]] || [[ "${FORCE_BUILD}" -eq 0 && -n "${IMAGE_REGISTRY_VAL}" ]]; then
    log "拉取镜像（api / nginx）..."
    "${COMPOSE[@]}" pull api nginx
else
    log "构建镜像..."
    "${COMPOSE[@]}" build
fi

if [[ "${SKIP_MIGRATE}" -eq 0 ]]; then
    log "执行迁移发布任务（先升级中心库 / 租户库 schema）..."
    "${COMPOSE[@]}" --profile release run --rm migrate
fi

log "滚动启动服务..."
"${COMPOSE[@]}" up -d

log "当前状态："
"${COMPOSE[@]}" ps

log "健康检查："
curl -fsS "http://127.0.0.1:${HTTP_PORT_VAL:-8081}/healthz" || true
echo
log "完成"
