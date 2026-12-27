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
STATE_SH = REPO_ROOT / "lib" / "state.sh"
BUILDER_SH = REPO_ROOT / "lib" / "builder.sh"
BASE_SH = REPO_ROOT / "modules" / "roles" / "base.sh"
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


def _run_builder_with_meta(
    tmp_path: Path, state: dict[str, Any], links: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    state_path = tmp_path / "state.json"
    clients_path = tmp_path / "clients.json"
    links_path = tmp_path / "links.json"
    cur_cfg_path = tmp_path / "current_config.json"
    out_xray_path = tmp_path / "xray_config.json"
    out_nginx_path = tmp_path / "nginx.conf"

    state_path.write_text(json.dumps(state), encoding="utf-8")
    clients_path.write_text(json.dumps({"clients": {}}), encoding="utf-8")
    links_path.write_text(json.dumps(links), encoding="utf-8")

    proc = subprocess.run(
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
    return (
        json.loads(out_xray_path.read_text(encoding="utf-8")),
        json.loads(proc.stdout.strip()),
    )


def test_eu_hub_vision_has_h2_and_http11_fallbacks_and_xhttp_disables_fallback80(
    tmp_path: Path,
) -> None:
    route_uid = str(uuid.uuid4())
    links = {
        "routes": [{"code": "r1", "ingress_uuid": route_uid}],
        "exit_nodes": [
            {
                "code": "nl1",
                "ip": "203.0.113.10",
                "port": 443,
                "uuid": str(uuid.uuid4()),
                "sni": "exit-nl1.example.net",
                "is_default": True,
            }
        ],
    }

    vis_dir = tmp_path / "vision"
    vis_dir.mkdir()
    vis_cfg, vis_meta = _run_builder_with_meta(
        vis_dir,
        {
            "role": "eu_hub",
            "domain": "eu1.example.net",
            "tunnel_uuid": str(uuid.uuid4()),
            "bridge_transport": "vision",
        },
        links,
    )
    assert vis_meta["fallback80_needed"] is True
    vis_ib = next(ib for ib in vis_cfg["inbounds"] if ib["tag"] == "inbound-tls")
    assert vis_ib["streamSettings"]["network"] == "tcp"
    assert vis_ib["streamSettings"]["tlsSettings"]["alpn"] == ["h2", "http/1.1"]
    assert vis_ib["settings"]["clients"][0]["flow"] == "xtls-rprx-vision"
    assert vis_ib["settings"]["fallbacks"] == [
        {"alpn": "h2", "dest": "127.0.0.1:81"},
        {"dest": "127.0.0.1:80"},
    ]

    xh_dir = tmp_path / "xhttp"
    xh_dir.mkdir()
    xh_cfg, xh_meta = _run_builder_with_meta(
        xh_dir,
        {
            "role": "eu_hub",
            "domain": "eu1.example.net",
            "tunnel_uuid": str(uuid.uuid4()),
            "bridge_transport": "xhttp",
            "bridge_xhttp_path": "/assets_abcd1234/",
        },
        links,
    )
    assert xh_meta["fallback80_needed"] is False
    assert xh_meta["bridge_xhttp_path"] == "/assets_abcd1234"
    xh_ib = next(ib for ib in xh_cfg["inbounds"] if ib["tag"] == "inbound-tls")
    assert xh_ib["streamSettings"]["network"] == "xhttp"
    assert xh_ib["streamSettings"]["xhttpSettings"] == {
        "mode": "stream-one",
        "path": "/assets_abcd1234",
    }
    assert xh_ib["streamSettings"]["tlsSettings"]["alpn"] == ["h2", "http/1.1"]
    assert "flow" not in xh_ib["settings"]["clients"][0]
    assert "fallbacks" not in xh_ib["settings"]

    # Too-long bridge_xhttp_path (> 128) is rejected and replaced with generated /assets_<hex>
    long_dir = tmp_path / "long_path"
    long_dir.mkdir()
    _long_cfg, long_meta = _run_builder_with_meta(
        long_dir,
        {
            "role": "eu_hub",
            "domain": "eu1.example.net",
            "tunnel_uuid": str(uuid.uuid4()),
            "bridge_transport": "xhttp",
            "bridge_xhttp_path": "/" + "a" * 130,
        },
        links,
    )
    assert long_meta["bridge_xhttp_path"].startswith("/assets_")
    assert len(long_meta["bridge_xhttp_path"]) <= 128


def test_ru_hub_bridge_xhttp_fp_and_dedup_invariants(tmp_path: Path) -> None:
    shared_uuid = str(uuid.uuid4())
    bi_only_uuid = str(uuid.uuid4())
    links = {
        "standard": {
            "bridges": [
                {
                    "code": "de1",
                    "location_code": "de",
                    "ip": "198.51.100.10",
                    "port": 8443,
                    "uuid": shared_uuid,
                    "sni": "eu-de1.example.net",
                    "is_default": True,
                    "transport": "xhttp",
                    "xhttp_path": "/assets_11223344/",
                    "fp": "firefox",
                },
                {
                    "code": "de2",
                    "location_code": "de",
                    "ip": "198.51.100.11",
                    "port": 443,
                    "uuid": str(uuid.uuid4()),
                    "sni": "eu-de2.example.net",
                    "is_default": False,
                    "transport": "vision",
                    "fp": "chrome",
                },
            ]
        },
        "bi": {
            "bridges": [
                {
                    "code": "de1",
                    "location_code": "de",
                    "ip": "198.51.100.10",
                    "port": 8443,
                    "uuid": shared_uuid,
                    "sni": "eu-de1.example.net",
                    "is_default": True,
                    "transport": "xhttp",
                    "xhttp_path": "/assets_11223344",
                    "fp": "firefox",
                },
                {
                    "code": "nl1",
                    "location_code": "nl",
                    "ip": "198.51.100.20",
                    "port": 443,
                    "uuid": bi_only_uuid,
                    "sni": "eu-nl1.example.net",
                    "is_default": False,
                    "transport": "vision",
                    "fp": "chrome",
                },
            ]
        },
    }
    cfg, _meta = _run_builder_with_meta(
        tmp_path,
        {"role": "ru_hub", "domain": "ru1.example.net", "modules": {"vless_tls": {"enabled": True}}},
        links,
    )
    bridge_outs = [ob for ob in cfg["outbounds"] if ob.get("tag", "").startswith("bridge-")]
    # Identical std + bi de1 bridge deduplicated into 1; de2 and bi-only nl1 create 2 more -> 3 total
    assert len(bridge_outs) == 3
    by_tag = {ob["tag"]: ob for ob in bridge_outs}
    std_ob = by_tag["bridge-std-de1"]
    assert std_ob["streamSettings"]["network"] == "xhttp"
    assert std_ob["streamSettings"]["tlsSettings"]["alpn"] == ["h2", "http/1.1"]
    assert std_ob["streamSettings"]["tlsSettings"]["fingerprint"] == "firefox"
    assert std_ob["streamSettings"]["xhttpSettings"]["path"] == "/assets_11223344"
    assert std_ob["streamSettings"]["xhttpSettings"]["mode"] == "stream-one"
    assert std_ob["streamSettings"]["xhttpSettings"]["extra"]["xmux"]["maxConnections"] == 0
    assert "flow" not in std_ob["settings"]
    assert "vnext" not in std_ob["settings"]
    assert std_ob["settings"]["address"] == "198.51.100.10"
    assert std_ob["settings"]["port"] == 8443
    assert std_ob["settings"]["id"] == shared_uuid
    assert std_ob["settings"]["encryption"] == "none"

    bi_ob = by_tag["bridge-bi-nl1"]
    assert bi_ob["streamSettings"]["network"] == "tcp"
    assert bi_ob["streamSettings"]["tlsSettings"]["fingerprint"] == "chrome"
    assert bi_ob["streamSettings"]["tlsSettings"]["alpn"] == ["h2", "http/1.1"]
    assert bi_ob["settings"]["flow"] == "xtls-rprx-vision"
    assert "vnext" not in bi_ob["settings"]
    assert bi_ob["settings"]["address"] == "198.51.100.20"
    assert bi_ob["settings"]["port"] == 443
    assert bi_ob["settings"]["id"] == bi_only_uuid
    assert bi_ob["settings"]["encryption"] == "none"

    # Observatory probe interval and subjectSelector
    assert cfg["observatory"]["probeInterval"] == "120s"
    assert sorted(cfg["observatory"]["subjectSelector"]) == ["bridge-std-de1", "bridge-std-de2"]


def test_bridge_spec_validation() -> None:
    pytest.importorskip("pydantic")
    import importlib.util
    from pydantic import ValidationError

    schemas_spec = importlib.util.spec_from_file_location(
        "schemas_under_test", REPO_ROOT / "scripts" / "xray_api" / "schemas.py"
    )
    assert schemas_spec is not None and schemas_spec.loader is not None
    schemas_mod = importlib.util.module_from_spec(schemas_spec)
    schemas_spec.loader.exec_module(schemas_mod)
    BridgeSpec = schemas_mod.BridgeSpec

    # Empty string xhttp_path under vision is normalized to None instead of raising 422
    spec_vision = BridgeSpec(
        code="de1",
        ip="198.51.100.10",
        port=443,
        sni="eu1.example.net",
        uuid=str(uuid.uuid4()),
        transport="vision",
        xhttp_path="",
        fp="chrome",
    )
    assert spec_vision.xhttp_path is None

    spec_xhttp = BridgeSpec(
        code="de1",
        ip="198.51.100.10",
        port=443,
        sni="eu1.example.net",
        uuid=str(uuid.uuid4()),
        transport="xhttp",
        xhttp_path="/assets_12345678/",
        fp="firefox",
    )
    assert spec_xhttp.xhttp_path == "/assets_12345678"

    with pytest.raises(ValidationError):
        BridgeSpec(
            code="de1",
            ip="198.51.100.10",
            port=443,
            sni="eu1.example.net",
            uuid=str(uuid.uuid4()),
            transport="xhttp",
            xhttp_path="",
        )


def test_node_status_bridge_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    app = load_xray_api_app()

    meta: dict[str, Any] = {
        "role": "eu_hub",
        "domain": "eu1.example.net",
        "modules": {},
        "bridge_transport": "xhttp",
        "bridge_xhttp_path": "/assets_abcd1234/",
        "bridge_fp": "FIREFOX",
    }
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

    payload = app._build_node_status_payload(include_health_fields=False, system_load_info={})
    assert payload["bridge_transport"] == "xhttp"
    assert payload["bridge_xhttp_path"] == "/assets_abcd1234"
    assert payload["bridge_fp"] == "firefox"


@pytest.mark.skipif(not _posix_bash_available(), reason="POSIX bash required")
def test_eu_hub_toggle_transport_and_fp_confirm_and_rollback(tmp_path: Path) -> None:
    actions_log = tmp_path / "actions.log"
    script = f"""
set -euo pipefail
source "{EU_HUB_SH}"
BOLD="" CYAN="" YELLOW="" NC="" DIM=""
log() {{ :; }}
warn() {{ echo "WARN:$*" >> "{actions_log}"; }}
get_state_val() {{
    case "$1" in
        bridge_transport) echo "vision" ;;
        bridge_fp) echo "hellochrome_155" ;;
        bridge_xhttp_path) echo "" ;;
        *) echo "${{2:-}}" ;;
    esac
}}
set_state_val() {{ echo "set:$1=$2" >> "{actions_log}"; }}
apply_v2_hub_configuration() {{ echo "apply_fail" >> "{actions_log}"; return 1; }}

printf 'n\\n' | _eu_hub_toggle_bridge_transport
printf 'y\\n' | _eu_hub_toggle_bridge_transport && exit 1 || true
printf '3\\n' | _eu_hub_change_bridge_fp && exit 1 || true
"""
    proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    lines = actions_log.read_text(encoding="utf-8").splitlines()
    assert any("WARN:" in ln for ln in lines)
    assert "set:bridge_transport=xhttp" in lines
    assert "set:bridge_transport=vision" in lines
    assert "set:bridge_xhttp_path=" in lines
    assert "set:bridge_fp=firefox" in lines
    assert "set:bridge_fp=hellochrome_155" in lines


def test_node_links_update_request_real_pydantic_validation() -> None:
    pytest.importorskip("pydantic")
    import importlib.util
    from pydantic import ValidationError

    # Load under an isolated name so _xray_api_loader's sys.modules["schemas"] stub stays untouched
    schemas_spec = importlib.util.spec_from_file_location(
        "schemas_under_test_full", REPO_ROOT / "scripts" / "xray_api" / "schemas.py"
    )
    assert schemas_spec is not None and schemas_spec.loader is not None
    schemas_mod = importlib.util.module_from_spec(schemas_spec)
    schemas_spec.loader.exec_module(schemas_mod)
    NodeLinksUpdateRequest = schemas_mod.NodeLinksUpdateRequest

    req = NodeLinksUpdateRequest(
        standard={
            "bridges": [
                {
                    "code": "de1",
                    "ip": "198.51.100.10",
                    "port": 443,
                    "sni": "eu1.example.net",
                    "uuid": str(uuid.uuid4()),
                    "transport": "vision",
                    "xhttp_path": "",
                    "fp": "hellochrome_155",
                }
            ]
        },
        bi={
            "bridges": [
                {
                    "code": "de2",
                    "ip": "198.51.100.11",
                    "port": 8443,
                    "sni": "eu2.example.net",
                    "uuid": str(uuid.uuid4()),
                    "transport": "xhttp",
                    "xhttp_path": " /assets_abcd1234/ ",
                    "fp": "chrome",
                }
            ]
        },
        probe_bridges=[
            {
                "code": "de2",
                "ip": "198.51.100.11",
                "port": 8443,
                "sni": "eu2.example.net",
                "uuid": str(uuid.uuid4()),
                "transport": "xhttp",
                "xhttp_path": "/assets_abcd1234",
                "fp": "firefox",
            }
        ],
    )
    assert req.standard is not None
    assert req.standard.bridges[0].xhttp_path is None
    assert req.bi is not None
    assert req.bi.bridges[0].xhttp_path == "/assets_abcd1234"
    assert req.probe_bridges is not None
    assert req.probe_bridges[0].fp == "firefox"

    for bad_path in ("http://bad", "/sub/leak", "/../etc", "/x"):
        with pytest.raises(ValidationError):
            NodeLinksUpdateRequest(
                bi={
                    "bridges": [
                        {
                            "code": "de2",
                            "ip": "198.51.100.11",
                            "port": 443,
                            "sni": "eu2.example.net",
                            "uuid": str(uuid.uuid4()),
                            "transport": "xhttp",
                            "xhttp_path": bad_path,
                        }
                    ]
                }
            )


@pytest.mark.skipif(not _posix_bash_available(), reason="POSIX bash required")
def test_deploy_v2_fallback80_nginx_renders_h2_for_1_24_and_1_25_plus(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    ngx_dir = tmp_path / "nginx"
    (ngx_dir / "sites-available").mkdir(parents=True)
    (ngx_dir / "sites-enabled").mkdir(parents=True)
    (ngx_dir / "sites-available" / "default").write_text("server {}\n", encoding="utf-8")
    (ngx_dir / "sites-enabled" / "default").symlink_to(ngx_dir / "sites-available" / "default")

    fake_nginx = bin_dir / "nginx"
    fake_nginx.write_text('#!/usr/bin/env bash\necho "nginx version: nginx/1.24.0" >&2\n', encoding="utf-8")
    fake_nginx.chmod(0o755)

    script = f"""
set -euo pipefail
export PATH="{bin_dir}:$PATH"
export NGINX_CONF_DIR="{ngx_dir}"
source "{BASE_SH}"
install_nginx_if_missing() {{ :; }}
deploy_v2_fallback80_nginx
"""
    proc1 = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
    assert proc1.returncode == 0, f"stdout={proc1.stdout}\nstderr={proc1.stderr}"
    conf_path = ngx_dir / "sites-available" / "just1k-fallback80.conf"
    enabled_path = ngx_dir / "sites-enabled" / "just1k-fallback80.conf"
    conf_124 = conf_path.read_text(encoding="utf-8")
    assert "listen 127.0.0.1:80 default_server;" in conf_124
    assert "listen 127.0.0.1:81 http2 default_server;" in conf_124
    assert "http2 on;" not in conf_124
    assert enabled_path.is_symlink()
    assert not (ngx_dir / "sites-enabled" / "default").exists()
    assert (ngx_dir / "sites-available" / "default.user.bak").exists()

    fake_nginx.write_text('#!/usr/bin/env bash\necho "nginx version: nginx/1.26.2" >&2\n', encoding="utf-8")
    fake_nginx.chmod(0o755)
    proc2 = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
    assert proc2.returncode == 0, f"stdout={proc2.stdout}\nstderr={proc2.stderr}"
    conf_126 = conf_path.read_text(encoding="utf-8")
    assert "listen 127.0.0.1:80 default_server;" in conf_126
    assert "listen 127.0.0.1:81 default_server;" in conf_126
    assert "http2 on;" in conf_126


@pytest.mark.skipif(not _posix_bash_available(), reason="POSIX bash required")
def test_assemble_v2_hub_config_persists_and_normalizes_bridge_xhttp_path(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    state_dir = tmp_path / "state"
    ngx_dir = tmp_path / "nginx"
    le_dir = tmp_path / "letsencrypt"
    xray_dir = tmp_path / "xray"
    state_dir.mkdir()
    ngx_dir.mkdir()
    (le_dir / "live" / "eu1.example.net").mkdir(parents=True)
    (le_dir / "live" / "eu1.example.net" / "fullchain.pem").write_text("CERT\n", encoding="utf-8")
    (le_dir / "live" / "eu1.example.net" / "privkey.pem").write_text("KEY\n", encoding="utf-8")
    xray_dir.mkdir()
    (ngx_dir / "nginx.conf").write_text("events { worker_connections 768; }\nhttp {}\n", encoding="utf-8")

    fake_nginx = bin_dir / "nginx"
    fake_nginx.write_text(
        '#!/usr/bin/env bash\nif [[ "${1:-}" == "-v" ]]; then echo "nginx version: nginx/1.26.2" >&2; fi\nexit 0\n',
        encoding="utf-8",
    )
    fake_nginx.chmod(0o755)
    fake_xray = bin_dir / "xray"
    fake_xray.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    fake_xray.chmod(0o755)

    state_file = state_dir / "state.json"
    clients_file = state_dir / "clients.json"
    links_file = state_dir / "links.json"
    xray_cfg = xray_dir / "config.json"

    state_file.write_text(
        json.dumps(
            {
                "role": "eu_hub",
                "domain": "eu1.example.net",
                "relay_port": "443",
                "bridge_transport": "xhttp",
                "bridge_xhttp_path": "",
                "bridge_fp": "firefox",
                "tunnel_uuid": str(uuid.uuid4()),
            }
        ),
        encoding="utf-8",
    )
    clients_file.write_text(json.dumps({"clients": {}}), encoding="utf-8")
    links_file.write_text(json.dumps({"exit_nodes": []}), encoding="utf-8")

    script = f"""
set -euo pipefail
export PATH="{bin_dir}:$PATH"
export SCRIPT_DIR="{REPO_ROOT}"
export STATE_DIR="{state_dir}"
export STATE_FILE="{state_file}"
export CLIENTS_FILE="{clients_file}"
export LINKS_FILE="{links_file}"
export XRAY_CONFIG_DIR="{xray_dir}"
export XRAY_CONFIG="{xray_cfg}"
export XRAY_BIN="{fake_xray}"
export NGINX_CONF_DIR="{ngx_dir}"
export LETSENCRYPT_DIR="{le_dir}"
BROKEN_MODULE_IDS=()
source "{STATE_SH}"
source "{BUILDER_SH}"
source "{BASE_SH}"
install_nginx_if_missing() {{ :; }}
ensure_xray_config_permissions() {{ :; }}
sync_xhttp_upstreams_conf() {{ :; }}
setup_base_api_nginx() {{ :; }}
warn() {{ echo "WARN:$*" >&2; }}

assemble_v2_hub_config
echo "GENERATED_PATH=$(get_state_val bridge_xhttp_path '')"
echo "FB_ON=$(test -e "{ngx_dir}/sites-enabled/just1k-fallback80.conf" && echo yes || echo no)"

set_state_val "bridge_xhttp_path" "/assets_abcd1234/"
assemble_v2_hub_config
echo "NORMALIZED_PATH=$(get_state_val bridge_xhttp_path '')"

set_state_val "bridge_transport" "vision"
assemble_v2_hub_config
"""
    proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"

    saved_state = json.loads(state_file.read_text(encoding="utf-8"))
    assert saved_state["bridge_xhttp_path"] == "/assets_abcd1234"
    assert (ngx_dir / "sites-enabled" / "just1k-fallback80.conf").exists()
    assert "GENERATED_PATH=/assets_" in proc.stdout
    assert "FB_ON=no" in proc.stdout
    assert "NORMALIZED_PATH=/assets_abcd1234" in proc.stdout


@pytest.mark.skipif(not _posix_bash_available(), reason="POSIX bash required")
def test_eu_hub_toggle_transport_and_fp_success_and_whitelist_display(tmp_path: Path) -> None:
    actions_log = tmp_path / "actions.log"
    state_dir = tmp_path / "state"
    state_file = state_dir / "state.json"
    links_file = state_dir / "links.json"
    state_dir.mkdir()
    state_file.write_text(
        json.dumps(
            {
                "role": "eu_hub",
                "domain": "eu1.example.net",
                "relay_port": "443",
                "bridge_transport": "vision",
                "bridge_fp": "hellochrome_155",
                "bridge_xhttp_path": "",
                "tunnel_uuid": "11111111-1111-1111-1111-111111111111",
            }
        ),
        encoding="utf-8",
    )
    links_file.write_text(json.dumps({"allowed_ru_ips": ["192.0.2.10"]}), encoding="utf-8")

    script = f"""
set -euo pipefail
export STATE_DIR="{state_dir}"
export STATE_FILE="{state_file}"
export LINKS_FILE="{links_file}"
source "{STATE_SH}"
source "{EU_HUB_SH}"
BOLD="" CYAN="" YELLOW="" NC="" DIM=""
clear() {{ :; }}
title() {{ echo "TITLE:$*"; }}
log() {{ echo "LOG:$*" >> "{actions_log}"; }}
warn() {{ echo "WARN:$*" >> "{actions_log}"; }}
get_public_ipv4() {{ echo "198.51.100.10"; }}
apply_v2_hub_configuration() {{ echo "apply_ok" >> "{actions_log}"; return 0; }}

printf 'y\\n' | _eu_hub_toggle_bridge_transport
echo "AFTER_XHTTP=$(get_state_val bridge_transport '')|$(get_state_val bridge_xhttp_path '')"
printf '3\\n' | _eu_hub_change_bridge_fp
echo "AFTER_FP=$(get_state_val bridge_fp '')"
printf '\\n' | _eu_hub_show_ru_whitelist
printf 'y\\n' | _eu_hub_toggle_bridge_transport
echo "AFTER_VISION=$(get_state_val bridge_transport '')"
"""
    proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "AFTER_XHTTP=xhttp|/assets_" in proc.stdout
    assert "AFTER_FP=firefox" in proc.stdout
    assert "AFTER_VISION=vision" in proc.stdout
    assert "192.0.2.10" in proc.stdout
    assert "Транспорт:" in proc.stdout
    assert "XHTTP Path:" in proc.stdout
    assert "uTLS FP:" in proc.stdout
    assert "WARN:" not in actions_log.read_text(encoding="utf-8")
