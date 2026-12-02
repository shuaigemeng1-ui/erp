#!/usr/bin/env bash
# 发布当前 Git 提交：构建、推送镜像、写入 release.env、执行迁移并滚动更新服务。
# 用法（在中心服务器仓库根目录）：bash deploy/publish.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

VERSION="$(git rev-parse HEAD)"
COMMIT_SHORT="$(git rev-parse --short=12 HEAD)"
BUILD_SUMMARY="$(sha256sum deploy/docker-compose.yml deploy/docker-compose.server.yml deploy/nginx/nginx.conf backend/Dockerfile backend/requirements.txt backend/requirements.lock frontend/Dockerfile frontend/package-lock.json | sha256sum | cut -c1-16)"

if [[ -x "$ROOT/backend/.venv/bin/python3" ]]; then
  PYTHON_BIN="$ROOT/backend/.venv/bin/python3"
elif [[ -x "$ROOT/backend/.venv/Scripts/python.exe" ]]; then
  PYTHON_BIN="$ROOT/backend/.venv/Scripts/python.exe"
else
  PYTHON_BIN="python3"
fi

read -r CENTER_DB_VERSION TENANT_DB_VERSION < <("$PYTHON_BIN" - "$ROOT" <<'PY'
import ast
import sys
from pathlib import Path


def resolve_head(versions_dir: Path) -> str:
    revisions: dict[str, tuple[str, ...]] = {}
    referenced: set[str] = set()
    for path in sorted(versions_dir.glob("*.py")):
        if path.name.startswith("__"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        rev = ""
        down: object = None
        for node in tree.body:
            if isinstance(node, ast.Assign):
                names = [t.id for t in node.targets if isinstance(t, ast.Name)]
                val = ast.literal_eval(node.value) if any(n in {"revision", "down_revision"} for n in names) else None
                if "revision" in names and isinstance(val, str):
                    rev = val
                elif "down_revision" in names:
                    down = val
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                if node.target.id == "revision" and node.value is not None:
                    val = ast.literal_eval(node.value)
                    if isinstance(val, str):
                        rev = val
                elif node.target.id == "down_revision" and node.value is not None:
                    down = ast.literal_eval(node.value)
        if not rev:
            continue
        parents = (
            (down,)
            if isinstance(down, str)
            else tuple(item for item in down if isinstance(item, str))
            if isinstance(down, (list, tuple))
            else ()
        )
        revisions[rev] = parents
        referenced.update(parents)
    heads = [rev for rev in revisions if rev not in referenced]
    return heads[-1] if heads else ""


root = Path(sys.argv[1]).resolve()
center_head = resolve_head(root / "backend/alembic/center/versions")
tenant_head = resolve_head(root / "backend/alembic/tenant/versions")
print(center_head, tenant_head)
PY
)

CLI_REGISTRY="${REGISTRY:-}"
CLI_PUBLISH_PUSH="${PUBLISH_PUSH:-}"
CLI_BUILD_STATUS="${APP_BUILD_STATUS:-}"
CLI_MIN_AGENT_PROTOCOL="${APP_MIN_AGENT_PROTOCOL:-}"

cd deploy
if [[ ! -f .env ]]; then
  echo "缺少 deploy/.env，请先从 deploy/.env.example 复制并配置" >&2
  exit 1
fi

# 安全解析 deploy/.env，严禁将其作为 shell 脚本执行
IFS=$'\t' read -r REGISTRY_VALUE PUBLISH_PUSH APP_BUILD_STATUS_VAL APP_MIN_AGENT_PROTOCOL_VAL TIKTOK_REFRESH_PROFILE < <(
  python3 - "$CLI_REGISTRY" "$CLI_PUBLISH_PUSH" "$CLI_BUILD_STATUS" "$CLI_MIN_AGENT_PROTOCOL" <<'PY'
import os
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


def clean(val: str) -> str:
    return val.replace("\t", " ").replace("\r", "").replace("\n", "").strip()


cli_registry, cli_push, cli_status, cli_proto = sys.argv[1:5]
env_data = parse_env(Path(".env"))
rel_data = parse_env(Path("release.env"))

registry = clean(
    cli_registry
    or env_data.get("REGISTRY")
    or env_data.get("IMAGE_REGISTRY")
    or os.environ.get("IMAGE_REGISTRY")
    or rel_data.get("IMAGE_REGISTRY")
    or ""
)
push = clean(cli_push or env_data.get("PUBLISH_PUSH") or "true").lower()
if push not in ("true", "false", "1", "0"):
    push = "true"
push = "true" if push in ("true", "1") else "false"
status = clean(cli_status or env_data.get("APP_BUILD_STATUS") or "verified")
proto = clean(cli_proto or env_data.get("APP_MIN_AGENT_PROTOCOL") or "2")
profiles = clean(os.environ.get("COMPOSE_PROFILES") or env_data.get("COMPOSE_PROFILES") or "")
tiktok_enabled = "true" if "tiktok-refresh" in [p.strip() for p in profiles.split(",") if p.strip()] else "false"

print("\t".join([registry, push, status, proto, tiktok_enabled]))
PY
)

if [[ -z "${REGISTRY_VALUE}" ]]; then
  echo "请设置 REGISTRY 或 IMAGE_REGISTRY（镜像仓库域名，例如在 deploy/.env 中配置）" >&2
  exit 1
fi
IMAGE_PREFIX="${REGISTRY_VALUE%/}/"

export APP_IMAGE_TAG="$VERSION"
export IMAGE_REGISTRY="$IMAGE_PREFIX"
export APP_VERSION="$VERSION"
export APP_COMMIT_SHA="$VERSION"
export APP_BUILD_CONFIG_SUMMARY="$BUILD_SUMMARY"
export APP_BUILD_STATUS="$APP_BUILD_STATUS_VAL"
export APP_MIN_AGENT_PROTOCOL="$APP_MIN_AGENT_PROTOCOL_VAL"
export APP_CENTER_DB_VERSION="$CENTER_DB_VERSION"
export APP_TENANT_DB_VERSION="$TENANT_DB_VERSION"

echo "==> 发布版本 $VERSION (${COMMIT_SHORT}) build=${BUILD_SUMMARY}"
# 串行构建 api 与 nginx，避免 2C2G 主机并行构建引发内存 OOM
docker compose -f docker-compose.yml -f docker-compose.server.yml --env-file .env build api
docker compose -f docker-compose.yml -f docker-compose.server.yml --env-file .env build nginx
# 兼容 compose 构建时未带前缀的镜像标签
docker tag "ventasync-backend:${VERSION}" "${IMAGE_PREFIX}ventasync-backend:${VERSION}" 2>/dev/null || true
docker tag "ventasync-frontend:${VERSION}" "${IMAGE_PREFIX}ventasync-frontend:${VERSION}" 2>/dev/null || true

if [[ "${PUBLISH_PUSH}" == "true" ]]; then
  echo "==> 推送不可变镜像到 ${IMAGE_PREFIX}"
  docker push "${IMAGE_PREFIX}ventasync-backend:${VERSION}"
  docker push "${IMAGE_PREFIX}ventasync-frontend:${VERSION}"
fi

# 原子写入 deploy/release.env（绝不修改 deploy/.env）
python3 - <<'PY'
import os
import tempfile
from pathlib import Path

keys = {
    "APP_IMAGE_TAG": os.environ["APP_IMAGE_TAG"],
    "APP_VERSION": os.environ["APP_VERSION"],
    "IMAGE_REGISTRY": os.environ["IMAGE_REGISTRY"],
    "APP_COMMIT_SHA": os.environ["APP_COMMIT_SHA"],
    "APP_BUILD_CONFIG_SUMMARY": os.environ.get("APP_BUILD_CONFIG_SUMMARY", ""),
    "APP_BUILD_STATUS": os.environ.get("APP_BUILD_STATUS", "verified"),
    "APP_MIN_AGENT_PROTOCOL": os.environ.get("APP_MIN_AGENT_PROTOCOL", "2"),
    "APP_CENTER_DB_VERSION": os.environ.get("APP_CENTER_DB_VERSION", ""),
    "APP_TENANT_DB_VERSION": os.environ.get("APP_TENANT_DB_VERSION", ""),
}

target = Path("release.env")
payload = "\n".join(f"{k}={v}" for k, v in keys.items()) + "\n"
fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".release.env.")
try:
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(payload)
    os.chmod(tmp_name, 0o644)
    os.replace(tmp_name, target)
finally:
    if os.path.exists(tmp_name):
        os.unlink(tmp_name)
PY

COMPOSE=(docker compose -f docker-compose.yml -f docker-compose.server.yml --env-file .env --env-file release.env)
"${COMPOSE[@]}" --profile release run --rm migrate

SERVICES=(api worker scheduler nginx)
if [[ "${TIKTOK_REFRESH_PROFILE}" == "true" ]] || [[ -n "$("${COMPOSE[@]}" ps -q tiktok-refresh-worker 2>/dev/null || true)" ]]; then
  "${COMPOSE[@]}" --profile tiktok-refresh up -d "${SERVICES[@]}" tiktok-refresh-worker
else
  "${COMPOSE[@]}" up -d "${SERVICES[@]}"
fi

echo "==> 完成：$VERSION"
echo "租户实例可点击升级到 ${VERSION}"
