"""模块依赖 DAG 契约测试：禁止跨模块循环依赖与层级倒置。"""

from __future__ import annotations

from scripts.check_module_dag import analyze_module_dag


def test_backend_modules_form_strict_acyclic_dag() -> None:
    report = analyze_module_dag()
    assert report.shared_violations == (), f"app.shared 禁止反向导入业务模块: {report.shared_violations}"
    assert report.gateway_violations == (), f"gateway 模块必须完全独立: {report.gateway_violations}"
    assert report.sccs == (), f"发现跨模块循环依赖环: {report.sccs}"
    assert report.layer_violations == (), f"发现层级倒置依赖: {report.layer_violations}"
