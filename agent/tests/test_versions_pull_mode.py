"""release.env 原子持久化、IMAGE_REGISTRY 保留与拉取模式升级测试。"""

from __future__ import annotations

import json
from pathlib import Path

import executor
from agentlib import versions


def test_persist_env_version_writes_release_env_and_preserves_registry(tmp_path: Path) -> None:
    deploy_dir = tmp_path / "deploy"
    deploy_dir.mkdir(parents=True, exist_ok=True)
    env_file = deploy_dir / ".env"
    original_env = "SECRET_KEY=keep-me\nIMAGE_REGISTRY=registry.example.com/\nAPP_IMAGE_TAG=old\n"
    env_file.write_text(original_env, encoding="utf-8")

    versions.persist_env_version(env_file, "abc123def456", extra={"APP_COMMIT_SHA": "a" * 40})

    # deploy/.env 绝不被覆盖
    assert env_file.read_text(encoding="utf-8") == original_env

    release_file = deploy_dir / "release.env"
    assert release_file.is_file()
    parsed = versions.parse_env_file(release_file)
    assert parsed["APP_IMAGE_TAG"] == "abc123def456"
    assert parsed["APP_VERSION"] == "abc123def456"
    assert parsed["APP_COMMIT_SHA"] == "a" * 40
    assert parsed["IMAGE_REGISTRY"] == "registry.example.com/"

    # 再次调用且不传 image_registry 时，绝不把 IMAGE_REGISTRY 清空为 ""
    versions.persist_env_version(env_file, "nexttag")
    parsed_again = versions.parse_env_file(release_file)
    assert parsed_again["APP_IMAGE_TAG"] == "nexttag"
    assert parsed_again["IMAGE_REGISTRY"] == "registry.example.com/"


def test_compose_command_includes_release_env_only_when_present(tmp_path: Path) -> None:
    deploy_dir = tmp_path / "deploy"
    deploy_dir.mkdir(parents=True, exist_ok=True)
    (deploy_dir / ".env").write_text("HTTP_PORT=8081\n", encoding="utf-8")
    version_dir = tmp_path / "versions" / "aaaaaaaaaaaa"
    config = {"deploy_dir": str(deploy_dir), "env_file": ".env", "compose_project": "ventasync"}

    cmd_without = versions.compose_command(config, version_dir)
    assert cmd_without.count("--env-file") == 1

    release_file = deploy_dir / "release.env"
    release_file.write_text("APP_IMAGE_TAG=v1\n", encoding="utf-8")
    cmd_with = versions.compose_command(config, version_dir)
    assert cmd_with.count("--env-file") == 2
    assert str(release_file) in cmd_with


def test_executor_upgrade_and_deploy_use_pull_when_registry_configured(tmp_path: Path) -> None:
    commit = "b" * 40
    deploy_dir = tmp_path / "deploy"
    deploy_dir.mkdir(parents=True, exist_ok=True)
    (deploy_dir / "backup.sh").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    (deploy_dir / ".env").write_text(
        "SECRET_KEY=keep\nIMAGE_REGISTRY=registry.example.com/\n", encoding="utf-8"
    )
    (deploy_dir / "release.env").write_text(
        "APP_IMAGE_TAG=prev\nIMAGE_REGISTRY=registry.example.com/\n", encoding="utf-8"
    )

    calls: list[list[str]] = []

    class Runner:
        def run(self, args, cwd, *, timeout=300, env=None):  # noqa: ANN001
            cmd = [str(item) for item in args]
            calls.append(cmd)
            joined = " ".join(cmd)
            if "rev-parse" in joined:
                return 0, commit
            if "cat-file" in joined or "worktree" in joined:
                return 0, ""
            if cmd[:2] == ["docker", "compose"] and "ps" in cmd:
                return 0, json.dumps(
                    [{"Service": "api", "State": "running"}, {"Service": "nginx", "State": "running"}]
                )
            if "readyz" in joined:
                return 0, '{"ready":{"status":"ready"},"app":{"ok":true}}'
            return 0, ""

    config = {
        "deploy_dir": str(deploy_dir),
        "env_file": ".env",
        "repo_dir": str(tmp_path / "repo"),
    }
    res_upgrade = executor.execute(
        {"job_type": "upgrade", "target_version": commit[:12], "payload": {"commit": commit}},
        config,
        lambda *a, **k: None,
        runner=Runner(),
    )
    assert res_upgrade["ok"] is True
    joined_calls = [" ".join(c) for c in calls]
    assert any("pull api nginx" in item for item in joined_calls)
    assert not any(" build " in item for item in joined_calls)
    assert all(str(deploy_dir / "release.env") in item for item in joined_calls if "docker compose" in item)
    assert versions.parse_env_file(deploy_dir / "release.env")["IMAGE_REGISTRY"] == "registry.example.com/"

    calls.clear()
    res_deploy = executor.execute(
        {"job_type": "deploy", "target_version": "v2"},
        config,
        lambda *a, **k: None,
        runner=Runner(),
    )
    assert res_deploy["ok"] is True
    deploy_joined = [" ".join(c) for c in calls]
    assert any("pull api nginx" in item for item in deploy_joined)
    assert any("up -d --remove-orphans" in item for item in deploy_joined)
