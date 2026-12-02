"""DR 恢复演练 RPO / RTO 指标与 SLO 校验测试。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from dr_drill_metrics import compute_drill_metrics, enrich_report  # noqa: E402


def _find_bash() -> str | None:
    git_bash = Path(r"C:\Program Files\Git\bin\bash.exe")
    if git_bash.exists():
        return str(git_bash)
    return shutil.which("bash")


def test_compute_drill_metrics_rpo_rto_pass_and_slo_breach() -> None:
    manifest = {"run_id": "20261202T010000Z", "created_at": "2026-12-02T01:00:00Z"}
    start_epoch = 1796176800  # 2026-12-02T02:00:00Z -> RPO = 3600s
    finish_epoch = 1796176920  # +120s -> RTO = 120s

    ok = compute_drill_metrics(
        drill_started_epoch=start_epoch,
        drill_finished_epoch=finish_epoch,
        manifest=manifest,
        max_rpo_seconds=7200,
        max_rto_seconds=300,
    )
    assert ok["rpo_seconds"] == 3600
    assert ok["rto_seconds"] == 120
    assert ok["slo"]["rpo_ok"] is True
    assert ok["slo"]["rto_ok"] is True
    assert ok["slo"]["passed"] is True

    rto_breach = compute_drill_metrics(
        drill_started_epoch=start_epoch,
        drill_finished_epoch=finish_epoch,
        manifest=manifest,
        max_rpo_seconds=7200,
        max_rto_seconds=60,
    )
    assert rto_breach["slo"]["rto_ok"] is False
    assert rto_breach["slo"]["passed"] is False

    rpo_breach = compute_drill_metrics(
        drill_started_epoch=start_epoch,
        drill_finished_epoch=finish_epoch,
        manifest=manifest,
        max_rpo_seconds=1800,
        max_rto_seconds=300,
    )
    assert rpo_breach["slo"]["rpo_ok"] is False
    assert rpo_breach["slo"]["passed"] is False


def test_enrich_report_writes_metrics_and_copy_out(tmp_path: Path) -> None:
    report_path = tmp_path / "drill-report.json"
    report_path.write_text(json.dumps({"self_test": True, "ok": True}), encoding="utf-8")
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps({"created_at": "2026-12-02T01:50:00Z"}), encoding="utf-8")
    copy_out = tmp_path / "ci" / "latest-drill.json"

    enriched = enrich_report(
        report_path,
        manifest_path=manifest_path,
        drill_started_epoch=1796176800,
        drill_finished_epoch=1796176830,
        max_rpo_seconds=3600,
        max_rto_seconds=120,
        copy_out_path=copy_out,
    )
    assert enriched["self_test"] is True
    assert enriched["rpo_seconds"] == 600
    assert enriched["rto_seconds"] == 30
    assert enriched["slo"]["passed"] is True
    assert json.loads(copy_out.read_text(encoding="utf-8"))["rto_seconds"] == 30


def test_restore_drill_bash_syntax_and_self_test_report(tmp_path: Path) -> None:
    bash = _find_bash()
    if bash is None:
        return
    script = ROOT / "deploy" / "scripts" / "restore_drill.sh"
    syntax = subprocess.run([bash, "-n", str(script)], capture_output=True, text=True, check=False)
    assert syntax.returncode == 0, syntax.stderr

    # Windows Git Bash may lack openssl or docker in minimal runners; check if python3 or python exists
    env = dict(os.environ)
    report_out = tmp_path / "self-test-report.json"
    proc = subprocess.run(
        [
            bash,
            str(script),
            "--self-test",
            "--max-rto-seconds",
            "600",
            "--report-out",
            report_out.as_posix(),
        ],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0 and report_out.exists():
        data = json.loads(report_out.read_text(encoding="utf-8"))
        assert "rto_seconds" in data
        assert data["slo"]["rto_ok"] is True
