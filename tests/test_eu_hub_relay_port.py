"""Unit tests for EU hub relay_port exposure, config_builder, UFW cleanup, and eu_hub.sh menu."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest

from _xray_api_loader import load_xray_api_app

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_BUILDER = REPO_ROOT / "scripts" / "config_builder.py"
COMMON_SH = REPO_ROOT / "lib" / "common.sh"
EU_HUB_SH = REPO_ROOT / "modules" / "roles" / "eu_hub.sh"


def _posix_bash_available() -> bool:
    return os.name == "posix" and bool(shutil.which("bash"))


def _build_eu_hub_config(tmp_path: Path, state: dict[str, Any]) -> dict[str, Any]:
    state_path = tmp_path / "state.json"
    clients_path = tmp_path / "clients.json"
    links_path = tmp_path / "links.json"
    cur_cfg_path = tmp_path / "current_config.json"
    out_xray_path = tmp_path / "xray_config.json"
    out_nginx_path = tmp_path / "nginx.conf"

    state_path.write_text(json.dumps(state), encoding="utf-8")
    clients_path.write_text(json.dumps({"clients": {}}), encoding="utf-8")
    links_path.write_text(
        json.dumps(
            {
                "exit_nodes": [
                    {
                        "code": "nl1",
                        "ip": "203.0.113.10",
                        "port": 443,
                        "uuid": str(uuid.uuid4()),
                        "sni": "exit-nl1.example.net",
                        "is_default": True,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    subprocess.run(
        [
            sys.executable,
            str(CONFIG_BUILDER),
            str(state_path),
            str(clients_path),
            "_",
            str(links_path),
            str(cur_cfg_path),
            str(out_xray_path),
            str(out_nginx_path),
            str(tmp_path / "tls"),
            str(tmp_path / "le"),
            "{}",
            "",
            "true",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(out_xray_path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("raw_port", "expected"),
    [
        (8443, 8443),
        ("8443", 8443),
        (" 10443 ", 10443),
        (None, 443),
        ("", 443),
        ("abc", 443),
        (0, 443),
        (-1, 443),
        (65536, 443),
        (True, 443),
    ],
)
def test_node_status_and_health_expose_validated_relay_port(
    monkeypatch: pytest.MonkeyPatch, raw_port: Any, expected: int
) -> None:
    app = load_xray_api_app()
    meta: dict[str, Any] = {"role": "eu_hub", "domain": "eu1.example.net", "modules": {}}
    if raw_port is not None:
        meta["relay_port"] = raw_port

    monkeypatch.setattr(app, "get_node_state_metadata", lambda: meta)
    monkeypatch.setattr(app, "get_bot_status", lambda: {"connected": True, "last_seen_at": 1})
    monkeypatch.setattr(app, "_load_links_data", lambda: {})
    monkeypatch.setattr(app, "_load_module_errors", lambda: {})
    monkeypatch.setattr(app, "_load_last_apply", lambda: None)
    monkeypatch.setattr(app, "_load_ssl_cert_info", lambda _d: None)
    monkeypatch.setattr(app, "_get_sni_routes", lambda _l: [])
    monkeypatch.setattr(app, "_get_xhttp_location_routes", lambda: [])
    monkeypatch.setattr(app, "get_all_managed_inbounds", lambda: ["inbound-tls"])
    monkeypatch.setattr(app, "get_cdn_domain", lambda: "")
    monkeypatch.setattr(app, "get_cdn_domains", lambda: [])
    monkeypatch.setattr(app, "get_sub_path_prefix", lambda: "/sub/wl")
    monkeypatch.setattr(app, "get_secret_base_path", lambda: "")

    status_payload = app._build_node_status_payload(include_health_fields=False, system_load_info={})
    health_payload = app._build_node_status_payload(include_health_fields=True, system_load_info={})

    assert status_payload["relay_port"] == expected
    assert health_payload["relay_port"] == expected


@pytest.mark.parametrize(
    ("raw_port", "expected"),
    [
        (8443, 8443),
        ("9443", 9443),
        (None, 443),
        ("invalid", 443),
        (0, 443),
        (70000, 443),
    ],
)
def test_config_builder_eu_hub_relay_port(tmp_path: Path, raw_port: Any, expected: int) -> None:
    state: dict[str, Any] = {
        "role": "eu_hub",
        "domain": "eu1.example.net",
        "tunnel_uuid": str(uuid.uuid4()),
    }
    if raw_port is not None:
        state["relay_port"] = raw_port

    cfg = _build_eu_hub_config(tmp_path, state)
    inbounds = {ib["tag"]: ib for ib in cfg["inbounds"]}
    assert inbounds["inbound-tls"]["port"] == expected


@pytest.mark.skipif(not _posix_bash_available(), reason="POSIX bash required")
def test_ufw_sync_whitelist_port_deletes_stale_port_rules_on_relay_port_change(tmp_path: Path) -> None:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    links_file = state_dir / "links.json"
    state_file = state_dir / "state.json"
    links_file.write_text(json.dumps({"allowed_ru_ips": ["198.51.100.10"]}), encoding="utf-8")
    state_file.write_text(
        json.dumps({"role": "eu_hub", "relay_port": 8443, "bot_ip": "198.51.100.50"}),
        encoding="utf-8",
    )
    ufw_log = tmp_path / "ufw.log"

    script = f"""
set -euo pipefail
source "{COMMON_SH}"
export STATE_DIR="{state_dir}"
export STATE_FILE="{state_file}"
export LINKS_FILE="{links_file}"

log() {{ :; }}
warn() {{ :; }}
is_ssh_port() {{ [[ "$1" == "22" ]]; }}
command() {{
    if [[ "${{1:-}}" == "-v" && "${{2:-}}" == "ufw" ]]; then
        return 0
    fi
    if [[ "${{1:-}}" == "-v" && "${{2:-}}" == "certbot" ]]; then
        return 1
    fi
    builtin command "$@"
}}
ufw() {{
    if [[ "$1" == "status" && "${{2:-}}" == "numbered" ]]; then
        cat <<'EOF'
Status: active

     To                         Action      From
     --                         ------      ----
[ 1] 22/tcp                     ALLOW IN    Anywhere
[ 2] 8444/tcp                   ALLOW IN    198.51.100.50              # just1knode api
[ 3] 443/tcp                    ALLOW IN    198.51.100.10              # just1knode eu_hub bridge
[ 4] 443/tcp                    ALLOW IN    Anywhere
EOF
        return 0
    elif [[ "$1" == "status" ]]; then
        cat <<'EOF'
Status: active
22/tcp                     ALLOW       Anywhere
8444/tcp                   ALLOW       198.51.100.50              # just1knode api
443/tcp                    ALLOW       198.51.100.10              # just1knode eu_hub bridge
443/tcp                    ALLOW       Anywhere
EOF
        return 0
    fi
    echo "$*" >> "{ufw_log}"
    return 0
}}

heal_node_firewall_and_stealth
"""
    proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    calls = ufw_log.read_text(encoding="utf-8").splitlines() if ufw_log.exists() else []
    assert "delete 3" in calls
    assert "delete allow 443/tcp" in calls
    assert any(
        "allow from 198.51.100.10 to any port 8443 proto tcp comment just1knode eu_hub bridge" in c
        for c in calls
    )
    assert "delete 1" not in calls
    assert "delete 2" not in calls


@pytest.mark.skipif(not _posix_bash_available(), reason="POSIX bash required")
def test_eu_hub_change_relay_port_validation_and_apply(tmp_path: Path) -> None:
    actions_log = tmp_path / "actions.log"
    script = f"""
set -euo pipefail
source "{EU_HUB_SH}"
BOLD="" CYAN="" YELLOW="" NC="" DIM=""
log() {{ :; }}
warn() {{ :; }}
get_state_val() {{
    if [[ "$1" == "relay_port" ]]; then
        echo "443"
    else
        echo "${{2:-}}"
    fi
}}
is_ssh_port() {{ [[ "$1" == "22" ]]; }}
set_state_val() {{ echo "set_state_val:$1=$2" >> "{actions_log}"; }}
apply_v2_hub_configuration() {{ echo "apply_called" >> "{actions_log}"; return 0; }}

for bad in "80" "8444" "22" "0" "65536" "abc"; do
    if printf '%s\\n' "$bad" | _eu_hub_change_relay_port; then
        echo "UNEXPECTED_ACCEPT:$bad"
        exit 1
    fi
done

printf '8443\\n' | _eu_hub_change_relay_port
"""
    proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    lines = actions_log.read_text(encoding="utf-8").splitlines()
    assert lines == ["set_state_val:relay_port=8443", "apply_called"]


@pytest.mark.skipif(not _posix_bash_available(), reason="POSIX bash required")
def test_eu_hub_change_relay_port_rolls_back_state_on_apply_failure(tmp_path: Path) -> None:
    actions_log = tmp_path / "actions.log"
    warn_log = tmp_path / "warn.log"
    script = f"""
set -euo pipefail
source "{EU_HUB_SH}"
BOLD="" CYAN="" YELLOW="" NC="" DIM=""
log() {{ :; }}
warn() {{ echo "$*" >> "{warn_log}"; }}
get_state_val() {{
    if [[ "$1" == "relay_port" ]]; then
        echo "443"
    else
        echo "${{2:-}}"
    fi
}}
is_ssh_port() {{ [[ "$1" == "22" ]]; }}
set_state_val() {{ echo "set_state_val:$1=$2" >> "{actions_log}"; }}
apply_v2_hub_configuration() {{ echo "apply_failed" >> "{actions_log}"; return 1; }}

if printf '8443\\n' | _eu_hub_change_relay_port; then
    echo "UNEXPECTED_SUCCESS"
    exit 1
fi
"""
    proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    lines = actions_log.read_text(encoding="utf-8").splitlines()
    assert lines == [
        "set_state_val:relay_port=8443",
        "apply_failed",
        "set_state_val:relay_port=443",
    ]
    warns = warn_log.read_text(encoding="utf-8")
    assert "443" in warns and "8443" in warns
