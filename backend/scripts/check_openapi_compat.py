#!/usr/bin/env python
"""OpenAPI 向后兼容性门禁：对比当前路由契约与 backend/tests/contract/openapi-baseline.json，阻断破坏性变更。

检测的破坏性变更：
1. 删除既有路由或既有 HTTP 方法；
2. 既有接口新增必填查询/路径/请求头参数或必填请求体字段；
3. 删除既有 2xx 成功状态码；
4. 删除既有响应体顶层或 ``data.*`` 契约字段。

允许向后兼容的增量演进（新增路由、新增可选入参、新增响应字段）。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BASELINE_PATH = BACKEND_ROOT / "tests" / "contract" / "openapi-baseline.json"
_METHODS = ("get", "post", "put", "patch", "delete")

if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


def _resolve_schema(schema: Any, components: dict[str, Any], *, depth: int = 0) -> dict[str, Any]:
    if not isinstance(schema, dict) or depth > 6:
        return {}
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
        name = ref.rsplit("/", 1)[-1]
        target = components.get(name)
        if isinstance(target, dict):
            return _resolve_schema(target, components, depth=depth + 1)
    for key in ("allOf", "anyOf", "oneOf"):
        variants = schema.get(key)
        if isinstance(variants, list):
            for item in variants:
                resolved = _resolve_schema(item, components, depth=depth + 1)
                if resolved.get("type") == "object" or resolved.get("properties"):
                    return resolved
    return schema


def _collect_response_fields(schema: Any, components: dict[str, Any]) -> list[str]:
    resolved = _resolve_schema(schema, components)
    props = resolved.get("properties")
    if not isinstance(props, dict):
        return []
    fields: set[str] = set()
    for name, sub in props.items():
        fields.add(str(name))
        if name == "data":
            sub_resolved = _resolve_schema(sub, components)
            sub_props = sub_resolved.get("properties")
            if isinstance(sub_props, dict):
                for nested in sub_props:
                    fields.add(f"data.{nested}")
    return sorted(fields)


def extract_contract_snapshot(openapi_schema: dict[str, Any]) -> dict[str, Any]:
    """从完整 OpenAPI JSON 提取稳定精简的契约快照。"""
    components = dict((openapi_schema.get("components") or {}).get("schemas") or {})
    routes: dict[str, dict[str, Any]] = {}
    paths = openapi_schema.get("paths") or {}

    for path in sorted(paths):
        path_item = paths[path]
        if not isinstance(path_item, dict):
            continue
        shared_params = [
            p for p in (path_item.get("parameters") or []) if isinstance(p, dict)
        ]
        ops: dict[str, Any] = {}
        for method in _METHODS:
            op = path_item.get(method)
            if not isinstance(op, dict):
                continue
            params = shared_params + [
                p for p in (op.get("parameters") or []) if isinstance(p, dict)
            ]
            required_params = sorted(
                {
                    f"{p.get('in', 'query')}:{p.get('name', '')}"
                    for p in params
                    if p.get("required") and p.get("name")
                }
            )
            req_body_schema = (
                ((op.get("requestBody") or {}).get("content") or {})
                .get("application/json", {})
                .get("schema")
            )
            resolved_body = _resolve_schema(req_body_schema, components)
            required_body_fields = sorted(
                str(x) for x in (resolved_body.get("required") or [])
            )

            responses = op.get("responses") or {}
            success_codes = sorted(
                str(code) for code in responses if str(code).startswith("2")
            )
            response_fields: dict[str, list[str]] = {}
            for code in success_codes:
                resp_obj = responses.get(code) or {}
                resp_schema = (
                    ((resp_obj.get("content") or {}).get("application/json") or {})
                    .get("schema")
                )
                response_fields[code] = _collect_response_fields(resp_schema, components)

            ops[method.upper()] = {
                "required_params": required_params,
                "required_body_fields": required_body_fields,
                "success_codes": success_codes,
                "response_fields": response_fields,
            }
        if ops:
            routes[path] = ops

    return {
        "version": 1,
        "routes": routes,
    }


def diff_contract_snapshots(
    baseline: dict[str, Any],
    current: dict[str, Any],
) -> list[str]:
    """返回所有破坏性变更描述列表；空列表表示完全向后兼容。"""
    breaking: list[str] = []
    base_routes = baseline.get("routes") or {}
    curr_routes = current.get("routes") or {}

    for path, base_ops in sorted(base_routes.items()):
        curr_ops = curr_routes.get(path)
        if curr_ops is None:
            breaking.append(f"删除路由: {path}")
            continue
        for method, base_spec in sorted(base_ops.items()):
            curr_spec = curr_ops.get(method)
            if curr_spec is None:
                breaking.append(f"删除方法: {method} {path}")
                continue
            new_req_params = set(curr_spec.get("required_params") or []) - set(
                base_spec.get("required_params") or []
            )
            for item in sorted(new_req_params):
                breaking.append(f"新增必填参数: {method} {path} -> {item}")
            new_req_body = set(curr_spec.get("required_body_fields") or []) - set(
                base_spec.get("required_body_fields") or []
            )
            for field in sorted(new_req_body):
                breaking.append(f"新增必填请求体字段: {method} {path} -> {field}")

            base_codes = set(base_spec.get("success_codes") or [])
            curr_codes = set(curr_spec.get("success_codes") or [])
            for code in sorted(base_codes - curr_codes):
                breaking.append(f"移除成功响应码: {method} {path} -> {code}")

            base_resp_fields = base_spec.get("response_fields") or {}
            curr_resp_fields = curr_spec.get("response_fields") or {}
            for code in sorted(base_codes & curr_codes):
                removed_fields = set(base_resp_fields.get(code) or []) - set(
                    curr_resp_fields.get(code) or []
                )
                for field in sorted(removed_fields):
                    breaking.append(f"移除响应字段: {method} {path} ({code}) -> {field}")
    return breaking


def current_openapi_snapshot() -> dict[str, Any]:
    os.environ.setdefault("APP_ENV", "test")
    from app.main import create_app

    app = create_app()
    return extract_contract_snapshot(app.openapi())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="检查 OpenAPI 向后兼容性")
    parser.add_argument(
        "--baseline",
        default=str(DEFAULT_BASELINE_PATH),
        help="基线 JSON 路径（默认 docs/openapi-baseline.json）",
    )
    parser.add_argument(
        "--write-baseline",
        action="store_true",
        help="生成或刷新 OpenAPI 契约基线文件",
    )
    args = parser.parse_args(argv)

    snapshot = current_openapi_snapshot()
    baseline_path = Path(args.baseline)
    if args.write_baseline:
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        baseline_path.write_text(
            json.dumps(snapshot, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        print(f"[OK] 已写入 OpenAPI 基线：{baseline_path}（路由数={len(snapshot['routes'])}）")
        return 0

    if not baseline_path.is_file():
        print(f"[FAIL] 缺少 OpenAPI 基线文件：{baseline_path}", file=sys.stderr)
        return 1
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    breaking = diff_contract_snapshots(baseline, snapshot)
    if breaking:
        print(f"[FAIL] 检测到 {len(breaking)} 项 OpenAPI 破坏性变更：", file=sys.stderr)
        for item in breaking:
            print(f"  - {item}", file=sys.stderr)
        return 1
    print(f"[OK] OpenAPI 向后兼容性检查通过（路由数={len(snapshot['routes'])}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
