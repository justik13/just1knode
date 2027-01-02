"""Unit tests for idempotent PUT /v1/node/links and apply_v2_hub_configuration."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from _xray_api_loader import load_xray_api_app

REPO_ROOT = Path(__file__).resolve().parents[1]
BASE_SH = REPO_ROOT / "modules" / "roles" / "base.sh"


def test_update_node_links_skips_queue_when_unchanged_and_last_apply_ok(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = load_xray_api_app()
    state_path = tmp_path / "state.json"
    links_path = tmp_path / "links.json"
    last_apply_path = tmp_path / "last_apply.json"
    pending_path = tmp_path / ".apply_pending"

    payload = {"standard": {"bridges": [{"code": "de1", "ip": "198.51.100.10"}]}}
    state_path.write_text(json.dumps({"role": "ru_hub"}), encoding="utf-8")
    links_path.write_text(json.dumps(payload), encoding="utf-8")
    last_apply_path.write_text(json.dumps({"ok": True, "rc": 0}), encoding="utf-8")

    monkeypatch.setattr(app, "STATE_FILE_PATH", state_path)
    monkeypatch.delenv("LINKS_FILE_PATH", raising=False)
    monkeypatch.delenv("APPLY_PENDING_PATH", raising=False)
    monkeypatch.setattr(app, "get_node_state_metadata", lambda: {"role": "ru_hub"})

    res = app.update_node_links(app.NodeLinksUpdateRequest(**payload), True)
    assert res["status"] == "ok"
    assert res["unchanged"] is True
    assert res["apply_queued"] is False
    assert not pending_path.exists()


def test_update_node_links_queues_apply_when_links_change_or_last_apply_failed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = load_xray_api_app()
    state_path = tmp_path / "state.json"
    links_path = tmp_path / "links.json"
    last_apply_path = tmp_path / "last_apply.json"
    pending_path = tmp_path / ".apply_pending"

    old_payload = {"standard": {"bridges": [{"code": "de1", "ip": "198.51.100.10"}]}}
    new_payload = {"standard": {"bridges": [{"code": "nl1", "ip": "198.51.100.20"}]}}
    state_path.write_text(json.dumps({"role": "ru_hub"}), encoding="utf-8")
    links_path.write_text(json.dumps(old_payload), encoding="utf-8")
    last_apply_path.write_text(json.dumps({"ok": True, "rc": 0}), encoding="utf-8")

    monkeypatch.setattr(app, "STATE_FILE_PATH", state_path)
    monkeypatch.delenv("LINKS_FILE_PATH", raising=False)
    monkeypatch.delenv("APPLY_PENDING_PATH", raising=False)
    monkeypatch.setattr(app, "get_node_state_metadata", lambda: {"role": "ru_hub"})

    res = app.update_node_links(app.NodeLinksUpdateRequest(**new_payload), True)
    assert res["status"] == "ok"
    assert res["apply_queued"] is True
    assert pending_path.exists()
    assert json.loads(links_path.read_text(encoding="utf-8")) == new_payload

    # Same payload again, but last_apply failed -> must re-queue apply.
    pending_path.unlink()
    last_apply_path.write_text(json.dumps({"ok": False, "rc": 1}), encoding="utf-8")
    res2 = app.update_node_links(app.NodeLinksUpdateRequest(**new_payload), True)
    assert res2["status"] == "ok"
    assert res2["apply_queued"] is True
    assert pending_path.exists()


def _posix_bash_available() -> bool:
    if os.name != "posix":
        return False
    return bool(shutil.which("bash") and shutil.which("sha256sum"))


def _run_apply_v2_hub(
    tmp_path: Path,
    *,
    initial_xray_cfg: str,
    rendered_xray_cfg: str,
    initial_nginx_cfg: str,
    rendered_nginx_cfg: str,
    write_applied_hash: bool,
    xray_initially_active: bool = True,
    nginx_initially_active: bool = True,
    defer_xray_restart: bool = False,
    post_apply_write_hash: str | None = None,
) -> tuple[list[str], Path]:
    state_dir = tmp_path / "state"
    xray_dir = tmp_path / "xray"
    nginx_dir = tmp_path / "nginx"
    (nginx_dir / "sites-available").mkdir(parents=True)
    (nginx_dir / "sites-enabled").mkdir(parents=True)
    (nginx_dir / "conf.d").mkdir(parents=True)
    state_dir.mkdir(parents=True)
    xray_dir.mkdir(parents=True)

    xray_cfg = xray_dir / "config.json"
    xray_cfg.write_text(initial_xray_cfg, encoding="utf-8")
    hub_conf = nginx_dir / "sites-available" / "just1k-ru-hub.conf"
    hub_conf.write_text(initial_nginx_cfg, encoding="utf-8")
    (nginx_dir / "sites-enabled" / "just1k-ru-hub.conf").symlink_to(hub_conf)
    (nginx_dir / "nginx.conf").write_text("events { worker_connections 4096; }\n", encoding="utf-8")

    applied_hash_file = state_dir / ".applied_xray_hash"
    if write_applied_hash:
        digest = hashlib.sha256(initial_xray_cfg.encode("utf-8")).hexdigest()
        applied_hash_file.write_text(f"{digest}\n", encoding="utf-8")

    rendered_xray_path = tmp_path / "rendered_xray.json"
    rendered_xray_path.write_text(rendered_xray_cfg, encoding="utf-8")
    rendered_nginx_path = tmp_path / "rendered_nginx.conf"
    rendered_nginx_path.write_text(rendered_nginx_cfg, encoding="utf-8")

    log_file = tmp_path / "systemctl.log"
    xray_active_flag = tmp_path / "xray_active"
    if xray_initially_active:
        xray_active_flag.write_text("1", encoding="utf-8")
    nginx_active_flag = tmp_path / "nginx_active"
    if nginx_initially_active:
        nginx_active_flag.write_text("1", encoding="utf-8")

    post_apply_cmd = f'_write_applied_xray_hash "{post_apply_write_hash}"' if post_apply_write_hash else ""

    script = f"""
set -euo pipefail
source "{BASE_SH}"
export STATE_DIR="{state_dir}"
export XRAY_CONFIG="{xray_cfg}"
export NGINX_CONF_DIR="{nginx_dir}"
export JUST1KNODE_DEFER_XRAY_RESTART="{"1" if defer_xray_restart else "0"}"

get_state_val() {{
    if [[ "$1" == "role" ]]; then
        echo "ru_hub"
    else
        echo "${{2:-}}"
    fi
}}
log() {{ :; }}
warn() {{ :; }}
apply_node_sysctl_hardening() {{ :; }}
_sync_all_role_certs() {{ :; }}
deploy_xray_systemd_service() {{ :; }}
ensure_xray_api_healthy() {{ return 0; }}
ping_xray_api_health() {{ return 0; }}
heal_node_firewall_and_stealth() {{ :; }}
apply_antiabuse_protection() {{ :; }}
nginx() {{ return 0; }}
assemble_v2_hub_config() {{
    cp -f "{rendered_xray_path}" "{xray_cfg}"
    cp -f "{rendered_nginx_path}" "{hub_conf}"
    return 0
}}
systemctl() {{
    echo "$*" >> "{log_file}"
    if [[ "$1" == "is-active" ]]; then
        local svc="${{3:-$2}}"
        if [[ "$svc" == "xray" ]]; then
            [[ -f "{xray_active_flag}" ]] && return 0 || return 3
        elif [[ "$svc" == "nginx" ]]; then
            [[ -f "{nginx_active_flag}" ]] && return 0 || return 3
        fi
        return 0
    fi
    if [[ "$1" == "restart" && "$2" == "xray" ]]; then
        echo "1" > "{xray_active_flag}"
    fi
    if [[ ( "$1" == "restart" || "$1" == "reload" ) && "$2" == "nginx" ]]; then
        echo "1" > "{nginx_active_flag}"
    fi
    return 0
}}

apply_v2_hub_configuration
{post_apply_cmd}
"""
    proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"bash failed: stdout={proc.stdout}\nstderr={proc.stderr}"
    calls = log_file.read_text(encoding="utf-8").splitlines() if log_file.exists() else []
    return calls, applied_hash_file


@pytest.mark.skipif(not _posix_bash_available(), reason="POSIX bash + sha256sum required")
@pytest.mark.parametrize("write_applied_hash", [True, False])
def test_apply_v2_hub_skips_restart_and_reload_when_configs_unchanged(
    tmp_path: Path, write_applied_hash: bool
) -> None:
    cfg = '{"inbounds": [], "outbounds": []}\n'
    ngx = "server { listen 127.0.0.1:8080; }\n"
    calls, applied_hash_file = _run_apply_v2_hub(
        tmp_path,
        initial_xray_cfg=cfg,
        rendered_xray_cfg=cfg,
        initial_nginx_cfg=ngx,
        rendered_nginx_cfg=ngx,
        write_applied_hash=write_applied_hash,
        xray_initially_active=True,
        nginx_initially_active=True,
    )
    assert "restart xray" not in calls
    assert "reload nginx" not in calls
    assert "restart nginx" not in calls
    assert applied_hash_file.exists()
    assert applied_hash_file.read_text(encoding="utf-8").strip() == hashlib.sha256(cfg.encode()).hexdigest()


@pytest.mark.skipif(not _posix_bash_available(), reason="POSIX bash + sha256sum required")
def test_apply_v2_hub_restarts_xray_and_reloads_nginx_when_configs_change(tmp_path: Path) -> None:
    old_cfg = '{"inbounds": [], "outbounds": [{"tag": "a"}]}\n'
    new_cfg = '{"inbounds": [], "outbounds": [{"tag": "b"}]}\n'
    old_ngx = "server { listen 127.0.0.1:8080; }\n"
    new_ngx = "server { listen 127.0.0.1:8080; location /x {} }\n"
    calls, applied_hash_file = _run_apply_v2_hub(
        tmp_path,
        initial_xray_cfg=old_cfg,
        rendered_xray_cfg=new_cfg,
        initial_nginx_cfg=old_ngx,
        rendered_nginx_cfg=new_ngx,
        write_applied_hash=True,
        xray_initially_active=True,
        nginx_initially_active=True,
    )
    assert "restart xray" in calls
    assert "reload nginx" in calls
    assert applied_hash_file.read_text(encoding="utf-8").strip() == hashlib.sha256(new_cfg.encode()).hexdigest()


@pytest.mark.skipif(not _posix_bash_available(), reason="POSIX bash + sha256sum required")
def test_apply_v2_hub_restarts_xray_when_inactive_even_if_hash_matches(tmp_path: Path) -> None:
    cfg = '{"inbounds": [], "outbounds": []}\n'
    ngx = "server { listen 127.0.0.1:8080; }\n"
    calls, _ = _run_apply_v2_hub(
        tmp_path,
        initial_xray_cfg=cfg,
        rendered_xray_cfg=cfg,
        initial_nginx_cfg=ngx,
        rendered_nginx_cfg=ngx,
        write_applied_hash=True,
        xray_initially_active=False,
        nginx_initially_active=True,
    )
    assert "restart xray" in calls
    assert "reload nginx" not in calls


@pytest.mark.skipif(not _posix_bash_available(), reason="POSIX bash + sha256sum required")
def test_apply_v2_hub_defers_xray_restart_when_requested(tmp_path: Path) -> None:
    old_cfg = '{"inbounds": [], "outbounds": [{"tag": "a"}]}\n'
    new_cfg = '{"inbounds": [], "outbounds": [{"tag": "b"}]}\n'
    old_ngx = "server { listen 127.0.0.1:8080; }\n"
    new_ngx = "server { listen 127.0.0.1:8080; location /x {} }\n"
    old_hash = hashlib.sha256(old_cfg.encode()).hexdigest()
    new_hash = hashlib.sha256(new_cfg.encode()).hexdigest()

    calls, applied_hash_file = _run_apply_v2_hub(
        tmp_path / "defer_only",
        initial_xray_cfg=old_cfg,
        rendered_xray_cfg=new_cfg,
        initial_nginx_cfg=old_ngx,
        rendered_nginx_cfg=new_ngx,
        write_applied_hash=True,
        xray_initially_active=True,
        nginx_initially_active=True,
        defer_xray_restart=True,
    )
    assert "restart xray" not in calls
    assert "reload nginx" not in calls
    assert "restart nginx" not in calls
    assert applied_hash_file.read_text(encoding="utf-8").strip() == old_hash

    # Simulate update_xray_core calling _write_applied_xray_hash after apply_v2_hub_configuration
    # has already returned, under set -euo pipefail (must not fail with unbound variable).
    calls_post, applied_hash_file_post = _run_apply_v2_hub(
        tmp_path / "defer_then_write_hash",
        initial_xray_cfg=old_cfg,
        rendered_xray_cfg=new_cfg,
        initial_nginx_cfg=old_ngx,
        rendered_nginx_cfg=new_ngx,
        write_applied_hash=True,
        xray_initially_active=True,
        nginx_initially_active=True,
        defer_xray_restart=True,
        post_apply_write_hash=new_hash,
    )
    assert "restart xray" not in calls_post
    assert "reload nginx" not in calls_post
    assert "restart nginx" not in calls_post
    assert applied_hash_file_post.read_text(encoding="utf-8").strip() == new_hash

    # Also verify standalone invocation (e.g., direct update_xray_core without prior apply_v2_hub_configuration).
    standalone_state = tmp_path / "standalone_state"
    standalone_script = f"""
set -euo pipefail
source "{BASE_SH}"
export STATE_DIR="{standalone_state}"
warn() {{ :; }}
_write_applied_xray_hash "{new_hash}"
"""
    proc = subprocess.run(["bash", "-c", standalone_script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"standalone _write_applied_xray_hash failed: stdout={proc.stdout}\nstderr={proc.stderr}"
    assert (standalone_state / ".applied_xray_hash").read_text(encoding="utf-8").strip() == new_hash
