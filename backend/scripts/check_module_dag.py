#!/usr/bin/env python3
"""后端模块架构 DAG 门禁脚本（严格单向无环 + 共享层零反向依赖）。

规则：
1. ``app/shared/**`` 禁止导入任何 ``app.modules.*``；
2. ``app/modules/gateway`` 必须完全独立（既不导入其他业务模块，也不被其他业务模块导入）；
3. ``app/modules/*`` 之间不得存在强连通环（SCC 数量为 0，即零双向/多跳循环依赖）；
4. 所有跨模块依赖必须严格满足分层序：``layer(src) > layer(dst)``。
"""

from __future__ import annotations

import ast
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
MODULES_ROOT = BACKEND_ROOT / "app" / "modules"
SHARED_ROOT = BACKEND_ROOT / "app" / "shared"

MODULE_LAYERS: dict[str, int] = {
    "audit": 0,
    "storage": 0,
    "email": 0,
    "access": 1,
    "identity": 2,
    "catalog": 3,
    "inventory": 4,
    "tasks": 5,
    "channels": 6,
    "sales": 7,
    "after_sales": 8,
    "platform": 8,
    "ops": 8,
}
STANDALONE_MODULES: frozenset[str] = frozenset({"gateway"})


@dataclass(frozen=True, slots=True)
class DagReport:
    modules: tuple[str, ...]
    edges: dict[str, dict[str, int]]
    shared_violations: tuple[str, ...]
    gateway_violations: tuple[str, ...]
    layer_violations: tuple[str, ...]
    sccs: tuple[tuple[str, ...], ...]

    @property
    def ok(self) -> bool:
        return (
            not self.shared_violations
            and not self.gateway_violations
            and not self.layer_violations
            and not self.sccs
        )


def _extract_module_imports(py_file: Path, known_modules: set[str]) -> list[tuple[str, int, str]]:
    tree = ast.parse(py_file.read_text(encoding="utf-8-sig"), filename=str(py_file))
    hits: list[tuple[str, int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("app.modules."):
                    parts = alias.name.split(".")
                    if len(parts) >= 3 and parts[2] in known_modules:
                        hits.append((parts[2], node.lineno, f"import {alias.name}"))
        elif isinstance(node, ast.ImportFrom):
            if node.module and node.module.startswith("app.modules."):
                parts = node.module.split(".")
                if len(parts) >= 3 and parts[2] in known_modules:
                    names = ",".join(a.name for a in node.names[:4])
                    hits.append((parts[2], node.lineno, f"from {node.module} import {names}"))
    return hits


def analyze_module_dag(
    modules_root: Path = MODULES_ROOT,
    shared_root: Path = SHARED_ROOT,
) -> DagReport:
    modules = sorted(
        p.name for p in modules_root.iterdir() if p.is_dir() and not p.name.startswith("_")
    )
    known = set(modules)

    shared_violations: list[str] = []
    if shared_root.exists():
        for py in sorted(shared_root.rglob("*.py")):
            rel = py.relative_to(BACKEND_ROOT).as_posix()
            for dst, ln, stmt in _extract_module_imports(py, known):
                shared_violations.append(f"{rel}:{ln} 禁止 app.shared 导入 app.modules.{dst} ({stmt})")

    edge_map: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    gateway_violations: list[str] = []
    layer_violations: list[str] = []

    for mod in modules:
        if mod not in MODULE_LAYERS and mod not in STANDALONE_MODULES:
            layer_violations.append(f"未知模块未在 MODULE_LAYERS 注册：{mod}")
            continue
        for py in sorted((modules_root / mod).rglob("*.py")):
            rel = py.relative_to(BACKEND_ROOT).as_posix()
            for dst, ln, stmt in _extract_module_imports(py, known):
                if dst == mod:
                    continue
                edge_map[mod][dst] += 1
                if mod in STANDALONE_MODULES or dst in STANDALONE_MODULES:
                    gateway_violations.append(
                        f"{rel}:{ln} 独立模块 {mod} -> {dst} 禁止交叉依赖 ({stmt})"
                    )
                    continue
                src_layer = MODULE_LAYERS.get(mod)
                dst_layer = MODULE_LAYERS.get(dst)
                if src_layer is None or dst_layer is None:
                    layer_violations.append(f"{rel}:{ln} 未注册层级 {mod} -> {dst}")
                elif src_layer <= dst_layer:
                    layer_violations.append(
                        f"{rel}:{ln} 层级倒置：{mod}(L{src_layer}) -> {dst}(L{dst_layer}) ({stmt})"
                    )

    # Tarjan 强连通分量检测
    state = {"index": 0}
    stack: list[str] = []
    on_stack: set[str] = set()
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    sccs: list[tuple[str, ...]] = []

    def strongconnect(v: str) -> None:
        indices[v] = lowlink[v] = state["index"]
        state["index"] += 1
        stack.append(v)
        on_stack.add(v)
        for w in sorted(edge_map.get(v, {})):
            if w not in indices:
                strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], indices[w])
        if lowlink[v] == indices[v]:
            scc: list[str] = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                scc.append(w)
                if w == v:
                    break
            if len(scc) > 1:
                sccs.append(tuple(sorted(scc)))

    for mod in modules:
        if mod not in indices:
            strongconnect(mod)

    frozen_edges = {k: dict(sorted(v.items())) for k, v in sorted(edge_map.items()) if v}
    return DagReport(
        modules=tuple(modules),
        edges=frozen_edges,
        shared_violations=tuple(shared_violations),
        gateway_violations=tuple(gateway_violations),
        layer_violations=tuple(layer_violations),
        sccs=tuple(sccs),
    )


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    report = analyze_module_dag()
    total_edges = sum(len(targets) for targets in report.edges.values())
    print(f"模块数量: {len(report.modules)}, 跨模块有向边: {total_edges}, 循环 SCC: {len(report.sccs)}")
    for item in report.shared_violations:
        print(f"[FAIL shared] {item}")
    for item in report.gateway_violations:
        print(f"[FAIL gateway] {item}")
    for item in report.layer_violations:
        print(f"[FAIL layer] {item}")
    for scc in report.sccs:
        print(f"[FAIL cycle] SCC: {scc}")
    if report.ok:
        print("[OK] 后端模块严格满足单向无环 DAG 分层架构")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
