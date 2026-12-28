import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_all_production_files_are_tracked_sources() -> None:
    expected = [
        "Dockerfile",
        "docker-compose.yml",
        ".env-example",
        "deploy.conf",
        "scripts/docker-entrypoint.sh",
        "scripts/lib-production.sh",
        "scripts/deploy.sh",
        "scripts/rollback.sh",
        "scripts/status.sh",
        "scripts/smoke-test.sh",
        "scripts/systemd/telegram-bot-deploy.service",
        "scripts/systemd/telegram-bot-deploy.timer",
        "scripts/systemd/telegram-bot-rebuild.service",
        "scripts/systemd/telegram-bot-rebuild.timer",
    ]
    assert all((ROOT / path).is_file() for path in expected)


def test_docker_hardening_and_no_runtime_pip() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    deploy_conf = (ROOT / "deploy.conf").read_text(encoding="utf-8")
    assert "FROM python:3.12-slim" in dockerfile
    assert "USER 10001:10001" in dockerfile
    assert "ARG REBUILD_STAMP" in dockerfile
    assert "read_only: true" in compose
    assert "no-new-privileges:true" in compose
    assert "OUTPUT_FOLDER: /app/data/downloads" in compose
    assert "${APP_IMAGE_TAG:-local}" in compose
    assert 'REBUILD_VERSION_CMD="python -m yt_dlp --version"' in deploy_conf
    assert '"$health" == "healthy"' in (ROOT / "scripts/lib-production.sh").read_text(encoding="utf-8")
    assert "/tmp/videodownloaderbot.healthy" in (ROOT / "app/healthcheck.py").read_text(encoding="utf-8")


def test_main_is_import_safe() -> None:
    source = (ROOT / "main.py").read_text(encoding="utf-8")
    assert 'if __name__ == "__main__":' in source
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import main, threading; assert main.bot is None; assert len(threading.enumerate()) == 1",
        ],
        cwd=ROOT,
        timeout=5,
        check=False,
    )
    assert result.returncode == 0


def test_installer_preserves_existing_environment_and_uses_main() -> None:
    installer = (ROOT / "install.sh").read_text(encoding="utf-8")
    assert "set -Eeuo pipefail" in installer
    assert 'if [[ ! -f "$env_file" ]]' in installer
    assert 'chmod 600 "$env_file"' in installer
    assert "status --porcelain --untracked-files=no" in installer
    assert "write_docker_files" not in installer
    assert "systemctl enable --now docker" in installer
    assert "docker info" in installer
    assert "release_commit" in installer
    assert "yt-dlp-update" in installer


def _run_entrypoint(tmp_path: Path, *, uid: int = 0, tc_exit: int = 0, **env: str) -> tuple[list[str], str]:
    calls = tmp_path / "calls"
    calls.write_text("", encoding="utf-8")
    stubs = {
        "tc": f'echo "tc $*" >> "{calls}"; exit {tc_exit}',
        "chown": "exit 0",
        "id": f"echo {uid}",
        "gosu": 'shift; exec "$@"',
        "setpriv": 'while [ "${1#--}" != "$1" ]; do shift; done; exec "$@"',
        "bot-command": f'echo "bot $*" >> "{calls}"',
    }
    for name, body in stubs.items():
        stub = tmp_path / name
        stub.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        stub.chmod(0o755)
    result = subprocess.run(
        ["/bin/sh", str(ROOT / "scripts/docker-entrypoint.sh"), "bot-command", "start"],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", **env},
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    return calls.read_text(encoding="utf-8").splitlines(), result.stderr


def test_compose_lets_the_entrypoint_configure_the_container_network() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")

    assert "cap_add:\n      - NET_ADMIN\n" in compose
    assert "iproute2" in dockerfile


@pytest.mark.skipif(sys.platform == "win32", reason="the entrypoint runs only in a Linux container")
def test_entrypoint_delays_packets_and_starts_the_bot_whatever_happens(tmp_path: Path) -> None:
    delay = "tc qdisc replace dev eth0 root netem delay {}ms limit 10000"

    calls, errors = _run_entrypoint(tmp_path)
    assert calls == [delay.format(8), "bot start"]
    assert "delayed by 8 ms" in errors
    assert _run_entrypoint(tmp_path, EGRESS_DELAY_MS="20")[0] == [delay.format(20), "bot start"]
    assert _run_entrypoint(tmp_path, EGRESS_DELAY_MS="0")[0] == ["bot start"]

    calls, errors = _run_entrypoint(tmp_path, EGRESS_DELAY_MS="8ms; reboot")
    assert calls == ["bot start"]
    assert "invalid EGRESS_DELAY_MS" in errors

    calls, errors = _run_entrypoint(tmp_path, tc_exit=2)
    assert calls == [delay.format(8), "bot start"]
    assert "cannot delay" in errors


@pytest.mark.skipif(sys.platform == "win32", reason="the entrypoint runs only in a Linux container")
def test_entrypoint_leaves_an_unprivileged_container_alone(tmp_path: Path) -> None:
    assert _run_entrypoint(tmp_path, uid=10001) == (["bot start"], "")
