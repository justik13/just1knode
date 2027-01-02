#!/usr/bin/env python3
"""Unified Xray, Nginx & XHTTP upstream configuration builder for Just1kNode v2."""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import stat
import sys
import uuid as uuid_lib
from pathlib import Path
from typing import Any

_XRAY_API_DIR = str(Path(__file__).resolve().parent / "xray_api")
if _XRAY_API_DIR not in sys.path:
    sys.path.insert(0, _XRAY_API_DIR)

from validators import (  # noqa: E402
    clean_code,
    is_valid_fqdn,
    is_valid_ipv4,
    is_valid_nginx_path,
    is_valid_route_user,
    is_valid_secret_base_path,
    is_valid_uuid,
    normalize_bridge_direction,
    normalize_bridge_fp,
    normalize_bridge_transport,
    normalize_bridge_xhttp_path,
    normalize_relay_port,
)

try:
    import fcntl
except ImportError:
    fcntl = None

_FOREIGN_PUBLIC_DNS_SERVERS = frozenset({
    "8.8.8.8",
    "8.8.4.4",
    "1.1.1.1",
    "1.0.0.1",
    "1.1.1.2",
    "1.1.1.3",
    "9.9.9.9",
    "9.9.9.10",
    "9.9.9.11",
    "149.112.112.112",
    "208.67.222.222",
    "208.67.220.220",
    "94.140.14.14",
    "94.140.15.15",
})
_RU_LOCAL_FALLBACK_DNS_SERVERS = ("77.88.8.8", "77.88.8.1")
_VALID_BI_PRESET_SLOTS = ("primary", "backup", "backup2")
_DEFAULT_BRIDGE_XHTTP_XMUX = {
    "maxConcurrency": "16-32",
    "maxConnections": 0,
    "hMaxRequestTimes": "600-900",
    "hMaxReusableSecs": "1800-3000",
}


def load_json(path: str, default: Any, fail_closed: bool = False) -> Any:
    if not path or not os.path.exists(path):
        return default
    lock_file = path + ".lock"
    lock_fd = None
    try:
        if fcntl is not None:
            flags = os.O_CREAT | os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(lock_file, flags, 0o600)
            lock_fd = os.fdopen(fd, "a", encoding="utf-8")
            fcntl.flock(lock_fd.fileno(), fcntl.LOCK_SH)
        open_flags = (
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
        )
        data_fd = os.open(path, open_flags)
        try:
            st = os.fstat(data_fd)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"Refusing to read non-regular file: {path}")
        except Exception:
            os.close(data_fd)
            raise
        with os.fdopen(data_fd, "r", encoding="utf-8", errors="replace") as fp:
            return json.load(fp)
    except Exception as exc:
        if fail_closed:
            sys.stderr.write(f"ERROR: failed to read {path}: {exc}\n")
            sys.exit(1)
        return default
    finally:
        if lock_fd:
            try:
                fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
            except Exception:
                pass
            finally:
                with contextlib.suppress(Exception):
                    lock_fd.close()


def _parse_resolv_conf_ipv4(path: str) -> list[str]:
    servers: list[str] = []
    if not path or not os.path.exists(path):
        return servers
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fp:
            for line in fp:
                stripped = line.strip()
                if not stripped or stripped.startswith(("#", ";")):
                    continue
                parts = stripped.split()
                if len(parts) >= 2 and parts[0] == "nameserver" and is_valid_ipv4(parts[1]):
                    if parts[1] not in servers:
                        servers.append(parts[1])
    except Exception:
        pass
    return servers


def resolve_nginx_dns_servers(
    resolv_conf_path: str = "/etc/resolv.conf",
    *,
    role: str = "ru_hub",
    systemd_resolv_conf_path: str = "/run/systemd/resolve/resolv.conf",
) -> list[str]:
    """Collect valid IPv4 nameservers for nginx runtime resolver."""
    servers = _parse_resolv_conf_ipv4(resolv_conf_path)

    if str(role or "").strip().lower() == "ru_hub":
        servers = [s for s in servers if s != "0.0.0.0"]
        local_stubs = [s for s in servers if s.startswith("127.")]
        if "127.0.0.53" in local_stubs:
            systemd_upstreams = _parse_resolv_conf_ipv4(systemd_resolv_conf_path)
            if systemd_upstreams and all(
                s == "0.0.0.0" or s in _FOREIGN_PUBLIC_DNS_SERVERS
                for s in systemd_upstreams
            ):
                return list(_RU_LOCAL_FALLBACK_DNS_SERVERS)
        non_foreign_other = [
            s
            for s in servers
            if not s.startswith("127.") and s not in _FOREIGN_PUBLIC_DNS_SERVERS
        ]
        ru_candidates = local_stubs + non_foreign_other
        if not ru_candidates:
            return list(_RU_LOCAL_FALLBACK_DNS_SERVERS)
        if len(ru_candidates) == 1 and not ru_candidates[0].startswith("127."):
            fallback = _RU_LOCAL_FALLBACK_DNS_SERVERS[0]
            if fallback == ru_candidates[0]:
                fallback = _RU_LOCAL_FALLBACK_DNS_SERVERS[1]
            ru_candidates.append(fallback)
        return ru_candidates

    return servers or ["127.0.0.53"]


def _load_service_clients(clients_db: Any) -> tuple[dict[str, dict], dict[str, dict], set[str], set[str]]:
    vless_clients: dict[str, dict] = {}
    wl_clients: dict[str, dict] = {}
    revoked_vless: set[str] = set()
    revoked_wl: set[str] = set()

    raw_clients_entries = (
        clients_db["clients"]
        if isinstance(clients_db, dict) and isinstance(clients_db.get("clients"), dict)
        else {}
    )

    for cid, meta in raw_clients_entries.items():
        if not isinstance(meta, dict):
            continue
        ss = meta.get("service_states") if isinstance(meta.get("service_states"), dict) else {}
        svc_emails = meta.get("service_emails") if isinstance(meta.get("service_emails"), dict) else {}
        st_v = ss.get("vless")
        if isinstance(st_v, dict):
            if st_v.get("is_active"):
                cand_v = st_v.get("email") or svc_emails.get("vless") or meta.get("email")
                cand_v_str = str(cand_v).strip() if cand_v else ""
                if (
                    cand_v_str
                    and (":" in cand_v_str or "@" in cand_v_str)
                    and not cand_v_str.endswith(":wi")
                    and not cand_v_str.lower().endswith(":revbridge")
                ):
                    email_val = cand_v_str
                else:
                    email_val = f"{cid}:std"
                vless_clients[cid] = {"id": cid, "email": email_val, "flow": "xtls-rprx-vision"}
            else:
                revoked_vless.add(cid)
        st_w = ss.get("white_internet")
        if isinstance(st_w, dict):
            if st_w.get("is_active"):
                cand_w = st_w.get("email") or svc_emails.get("white_internet") or meta.get("email")
                cand_w_str = str(cand_w).strip() if cand_w else ""
                if (
                    cand_w_str
                    and (":" in cand_w_str or "@" in cand_w_str)
                    and not cand_w_str.endswith(":std")
                    and not cand_w_str.lower().endswith(":revbridge")
                ):
                    w_email_val = cand_w_str
                else:
                    w_email_val = f"{cid}:wi"
                wl_clients[cid] = {"id": cid, "email": w_email_val}
            else:
                revoked_wl.add(cid)

    return vless_clients, wl_clients, revoked_vless, revoked_wl


def _active_clients_list(primary_map: dict[str, dict], flow_val: str | None = None, revoked_set: set[str] | None = None) -> list[dict]:
    revoked = revoked_set or set()
    result: list[dict] = []
    for cid, c in primary_map.items():
        if cid in revoked:
            continue
        item = dict(c)
        if flow_val is not None:
            if flow_val:
                item["flow"] = flow_val
            else:
                item.pop("flow", None)
        result.append(item)
    return result


def _cert_pair(domain: str, xray_tls_dir: str, le_dir: str, target_dom: str | None = None) -> tuple[str, str]:
    t_dom = (target_dom or domain or "").strip().lower().lstrip("*.")
    if t_dom and is_valid_fqdn(t_dom):
        le_pem = os.path.join(le_dir, "live", t_dom, "fullchain.pem")
        le_key = os.path.join(le_dir, "live", t_dom, "privkey.pem")
        if os.path.exists(le_pem) and os.path.exists(le_key):
            return le_pem, le_key
    return os.path.join(xray_tls_dir, "fullchain.pem"), os.path.join(xray_tls_dir, "privkey.pem")


def _build_tls_settings(
    domain: str,
    xray_tls_dir: str,
    le_dir: str,
    c_file: str,
    k_file: str,
    target_dom: str | None = None,
    alpn: list[str] | None = None,
    reject_unknown_sni: bool = False,
) -> dict[str, Any]:
    certificates = [{"certificateFile": c_file, "keyFile": k_file}]
    if target_dom and target_dom != domain:
        dc, dk = _cert_pair(domain, xray_tls_dir, le_dir, domain)
        if (dc, dk) != (c_file, k_file) and os.path.exists(dc) and os.path.exists(dk):
            certificates.append({"certificateFile": dc, "keyFile": dk})
    return {
        "rejectUnknownSni": bool(reject_unknown_sni),
        "minVersion": "1.2",
        "alpn": list(alpn) if alpn else ["http/1.1"],
        "certificates": certificates,
    }


def _build_block_outbound(tag: str = "just1k-wl-block") -> dict[str, Any]:
    return {
        "tag": tag,
        "protocol": "freedom",
        "settings": {
            "firewall": [
                {"action": "block", "delay": 0, "logLevel": "none"},
            ]
        },
    }


def _build_xhttp_inbound(tag: str, port: int, path: str, spec: dict[str, Any], clients_list: list[dict]) -> dict[str, Any]:
    xs: dict[str, Any] = {
        "mode": "packet-up",
        "path": path,
        "uplinkHTTPMethod": spec["uplinkHTTPMethod"],
        "uplinkDataPlacement": spec["uplinkDataPlacement"],
        "scMaxEachPostBytes": 1000000,
        "scMaxBufferedPosts": 100,
        "scMinPostsIntervalMs": 10,
        "serverMaxHeaderBytes": 65536,
        "xPaddingObfsMode": True,
        "xPaddingKey": "dc",
        "xPaddingHeader": "X-Cache",
        "xPaddingMethod": "tokenish",
        "xPaddingPlacement": spec["xPaddingPlacement"],
    }
    if spec.get("uplinkDataKey"):
        xs["uplinkDataKey"] = spec["uplinkDataKey"]
    return {
        "tag": tag,
        "listen": "127.0.0.1",
        "port": int(port),
        "protocol": "vless",
        "settings": {
            "users": clients_list,
            "decryption": "none",
        },
        "streamSettings": {
            "network": "xhttp",
            "sockopt": {"trustedXForwardedFor": ["X-Forwarded-For"]},
            "xhttpSettings": xs,
        },
        "sniffing": {
            "enabled": True,
            "destOverride": ["tls", "http", "quic"],
            "routeOnly": True,
        },
    }


def _build_bridge_outbound(
    ob_tag: str,
    peer: dict[str, Any],
    flow: str = "xtls-rprx-vision",
    use_utls: bool = True,
    alpn: list[str] | None = None,
) -> dict[str, Any] | None:
    ip = str(peer.get("ip") or "").strip()
    uid = str(peer.get("uuid") or "").strip()
    sni = str(peer.get("sni") or "").strip()
    try:
        port = int(peer.get("port") or 443)
    except (TypeError, ValueError):
        port = 443
    if not is_valid_ipv4(ip) or not is_valid_uuid(uid) or not is_valid_fqdn(sni) or not (1 <= port <= 65535):
        return None
    settings_cfg: dict[str, Any] = {
        "address": ip,
        "port": port,
        "id": uid,
        "encryption": "none",
    }
    transport = normalize_bridge_transport(peer.get("transport")) if use_utls else "vision"
    tls_cfg: dict[str, Any] = {
        "serverName": sni,
        "alpn": list(alpn) if alpn else (["h2", "http/1.1"] if use_utls else ["http/1.1"]),
        "fingerprint": normalize_bridge_fp(peer.get("fp") or peer.get("bridge_fp")) if use_utls else "unsafe",
    }
    sockopt_cfg = {
        "tcpKeepAliveIdle": 300,
        "tcpKeepAliveInterval": 60,
    }
    if transport == "xhttp":
        xhttp_path = normalize_bridge_xhttp_path(peer.get("xhttp_path") or peer.get("path") or "")
        if not xhttp_path:
            return None
        stream_settings: dict[str, Any] = {
            "network": "xhttp",
            "security": "tls",
            "tlsSettings": tls_cfg,
            "xhttpSettings": {
                "host": sni,
                "path": xhttp_path,
                "mode": "stream-one",
                "extra": {
                    "xmux": dict(_DEFAULT_BRIDGE_XHTTP_XMUX),
                },
            },
            "sockopt": sockopt_cfg,
        }
    else:
        if flow:
            settings_cfg["flow"] = flow
        stream_settings = {
            "network": "tcp",
            "security": "tls",
            "tlsSettings": tls_cfg,
            "sockopt": sockopt_cfg,
        }

    return {
        "tag": ob_tag,
        "protocol": "vless",
        "settings": settings_cfg,
        "streamSettings": stream_settings,
    }


def _antiabuse_rules() -> list[dict[str, Any]]:
    return [
        {
            "type": "field",
            "ip": [
                "0.0.0.0/8",
                "10.0.0.0/8",
                "100.64.0.0/10",
                "127.0.0.0/8",
                "169.254.0.0/16",
                "172.16.0.0/12",
                "192.0.0.0/24",
                "192.0.2.0/24",
                "192.168.0.0/16",
                "198.18.0.0/15",
                "198.51.100.0/24",
                "203.0.113.0/24",
                "224.0.0.0/4",
                "240.0.0.0/4",
                "::/128",
                "::1/128",
                # ::ffff:0:0/96 omitted: Xray 26.12.22/Go net.ParseCIDR converts IPv4-mapped IPv6 to 4-byte IPv4 and rejects /96; IPv4 rules above + ip6tables cover it.
                "64:ff9b::/96",
                "fc00::/7",
                "fe80::/10",
                "ff00::/8",
            ],
            "outboundTag": "just1k-wl-block",
        },
        {"type": "field", "protocol": ["bittorrent"], "outboundTag": "just1k-wl-block"},
        {"type": "field", "port": "25", "outboundTag": "just1k-wl-block"},
        {"type": "field", "port": "6881-6889", "outboundTag": "just1k-wl-block"},
        {"type": "field", "port": "443", "network": "udp", "outboundTag": "just1k-wl-block"},
    ]


def build_xhttp_upstreams(xray_cfg: dict[str, Any]) -> str:
    """Render Nginx keepalive upstream blocks directly from the generated Xray config."""
    lines = [
        "# =============================================================================",
        "# Persistent Keepalive Upstream Pools for Xray XHTTP (Zero TIME_WAIT)",
        "# =============================================================================",
    ]
    inbound_ports: dict[str, int] = {}
    for ib in xray_cfg.get("inbounds") or []:
        if isinstance(ib, dict) and ib.get("tag") and ib.get("port"):
            inbound_ports[str(ib["tag"])] = int(ib["port"])

    def _emit_upstream(name: str, port_num: int) -> None:
        lines.extend([
            f"upstream {name} {{",
            f"    server 127.0.0.1:{port_num};",
            "    keepalive 64;",
            "    keepalive_requests 50000;",
            "    keepalive_timeout 120s;",
            "}",
            "",
        ])

    if "just1k-wl-default" in inbound_ports:
        _emit_upstream("xray_xhttp_default", inbound_ports["just1k-wl-default"])

    seen_codes: set[str] = set()
    for tag, port_num in inbound_ports.items():
        if tag.startswith("just1k-wl-inbound-"):
            c_tag = tag[len("just1k-wl-inbound-"):].strip().lower()
            if c_tag and re.fullmatch(r"^[a-z0-9_-]+$", c_tag) and c_tag not in seen_codes:
                seen_codes.add(c_tag)
                _emit_upstream(f"xray_xhttp_loc_{c_tag}", port_num)
        elif tag.startswith("just1k-wl-") and tag not in ("just1k-wl-default", "just1k-wl-api-grpc"):
            m_tag = tag[len("just1k-wl-"):].strip().lower()
            if m_tag and re.fullmatch(r"^[a-z0-9_-]+$", m_tag):
                _emit_upstream(f"xray_xhttp_{m_tag}", port_num)

    return "\n".join(lines) + "\n"


def build_ru_hub_nginx(
    *,
    state: dict[str, Any],
    domain: str,
    bot_domain: str,
    sub_prefix: str,
    secret_base: str,
    has_vless_tls: bool,
    ssl_reject_avail: bool,
    active_cdns: list[str],
    cdn_provider_specs: dict[str, Any],
    modules: dict[str, Any],
    preset_nginx_routes: list[tuple[str, str, dict[str, Any]]],
    xray_tls_dir: str,
    le_dir: str,
    http2_dir_avail: bool = False,
) -> str:
    """Render Nginx HTTP server config for ru_hub XHTTP & /sub/ proxying."""
    c_file, k_file = _cert_pair(domain, xray_tls_dir, le_dir, domain)
    h2_listen_8081 = (
        "    listen 127.0.0.1:8081 proxy_protocol;\n    http2 on;\n"
        if http2_dir_avail
        else "    listen 127.0.0.1:8081 http2 proxy_protocol;\n"
    )
    h2_default_8081 = (
        "    listen 127.0.0.1:8081 default_server proxy_protocol;\n    http2 on;\n"
        if http2_dir_avail
        else "    listen 127.0.0.1:8081 http2 default_server proxy_protocol;\n"
    )
    h2_listen_443 = (
        "    listen 443 ssl;\n    http2 on;\n"
        if http2_dir_avail
        else "    listen 443 ssl http2;\n"
    )
    h2_default_443 = (
        "    listen 443 ssl default_server;\n    http2 on;\n"
        if http2_dir_avail
        else "    listen 443 ssl http2 default_server;\n"
    )
    listen_block = (
        "    listen 127.0.0.1:8080 proxy_protocol;\n"
        if has_vless_tls
        else h2_listen_443
        + f"    ssl_certificate {c_file};\n"
        f"    ssl_certificate_key {k_file};\n"
        "    ssl_protocols TLSv1.2 TLSv1.3;\n"
        "    ssl_ciphers ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384:ECDHE-ECDSA-CHACHA20-POLY1305:ECDHE-RSA-CHACHA20-POLY1305;\n"
    )
    if has_vless_tls:
        catchall_block = (
            "server {\n"
            "    listen 127.0.0.1:8080 default_server proxy_protocol;\n"
            "    server_name _;\n"
            "    server_tokens off;\n"
            "    access_log off;\n"
            "    return 444;\n"
            "}\n\n"
            "server {\n"
            + h2_default_8081
            + "    server_name _;\n"
            "    server_tokens off;\n"
            "    access_log off;\n"
            "    return 444;\n"
            "}\n\n"
        )
    elif ssl_reject_avail:
        catchall_block = (
            "server {\n"
            + h2_default_443
            + "    server_name _;\n"
            "    server_tokens off;\n"
            "    access_log off;\n"
            "    ssl_reject_handshake on;\n"
            "}\n\n"
        )
    else:
        catchall_block = (
            "server {\n"
            + h2_default_443
            + "    server_name _;\n"
            "    server_tokens off;\n"
            "    access_log off;\n"
            f"    ssl_certificate {c_file};\n"
            f"    ssl_certificate_key {k_file};\n"
            "    return 444;\n"
            "}\n\n"
        )

    cidr_lines: list[str] = []
    seen_cidr: set[str] = set()
    cdn_only_cidrs: list[str] = []
    yandex_only_cidrs: list[str] = []
    seen_yandex_cidr: set[str] = set()
    if has_vless_tls:
        seen_cidr.add("127.0.0.1")
        cidr_lines.append("    set_real_ip_from 127.0.0.1;")
    use_xff = False
    use_xri = False
    for ck in active_cdns:
        sp = cdn_provider_specs[ck]
        if sp.get("real_ip_header") == "X-Forwarded-For":
            use_xff = True
        else:
            use_xri = True
        for cidr in sp.get("cidrs", []):
            if ck == "cdn_yandex" and cidr not in seen_yandex_cidr:
                seen_yandex_cidr.add(cidr)
                yandex_only_cidrs.append(cidr)
            if cidr not in seen_cidr:
                seen_cidr.add(cidr)
                cdn_only_cidrs.append(cidr)
                cidr_lines.append(f"    set_real_ip_from {cidr};")
    real_ip_hdr = "X-Forwarded-For" if use_xff or not use_xri else "X-Real-IP"

    geo_peer_var = "$proxy_protocol_addr" if has_vless_tls else "$realip_remote_addr"
    geo_entries = ["    default 0;"] + [f"    {cidr} 1;" for cidr in cdn_only_cidrs]
    geo_map_block = (
        f"geo {geo_peer_var} $just1k_is_trusted_cdn_peer {{\n"
        + "\n".join(geo_entries) + "\n"
        "}\n\n"
        "map $just1k_is_trusted_cdn_peer $just1k_xhttp_client_ip {\n"
        "    1       $remote_addr;\n"
        f"    default {geo_peer_var};\n"
        "}\n\n"
        "map $just1k_is_trusted_cdn_peer $just1k_xhttp_xff {\n"
        "    1       $proxy_add_x_forwarded_for;\n"
        f"    default {geo_peer_var};\n"
        "}\n\n"
    )
    if bot_domain:
        if yandex_only_cidrs:
            yandex_geo_entries = ["    default 0;"] + [f"    {cidr} 1;" for cidr in yandex_only_cidrs]
            v4_part = r"(?:(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])\.){3}(?:25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])"
            h_part = r"[0-9a-fA-F]{1,4}"
            # Strict, linear-time (disjoint branches, no nested unbounded quantifiers) RFC 4291 IPv6 pattern.
            v6_part = (
                rf"(?:{h_part}:){{7}}{h_part}"
                rf"|(?:{h_part}:){{1,7}}:"
                rf"|(?:{h_part}:){{6}}:{h_part}"
                rf"|(?:{h_part}:){{5}}(?::{h_part}){{1,2}}"
                rf"|(?:{h_part}:){{4}}(?::{h_part}){{1,3}}"
                rf"|(?:{h_part}:){{3}}(?::{h_part}){{1,4}}"
                rf"|(?:{h_part}:){{2}}(?::{h_part}){{1,5}}"
                rf"|{h_part}:(?::{h_part}){{1,6}}"
                rf"|:(?::{h_part}){{1,7}}"
                rf"|::"
                rf"|(?:{h_part}:){{6}}{v4_part}"
                rf"|(?:{h_part}:){{5}}:{v4_part}"
                rf"|(?:{h_part}:){{4}}:(?:{h_part}:)?{v4_part}"
                rf"|(?:{h_part}:){{3}}:(?:{h_part}:){{0,2}}{v4_part}"
                rf"|(?:{h_part}:){{2}}:(?:{h_part}:){{0,3}}{v4_part}"
                rf"|{h_part}::(?:{h_part}:){{0,4}}{v4_part}"
                rf"|::(?:{h_part}:){{0,5}}{v4_part}"
            )
            geo_map_block += (
                f"geo {geo_peer_var} $just1k_is_yandex_cdn_peer {{\n"
                + "\n".join(yandex_geo_entries) + "\n"
                "}\n\n"
                "map $http_x_forwarded_for_y $just1k_yff_ip {\n"
                f'    "~(?:,|\\s|^)({v4_part}|{v6_part})\\s*$" $1;\n'
                '    default "";\n'
                "}\n\n"
                'map "${just1k_is_trusted_cdn_peer}:${just1k_is_yandex_cdn_peer}:${just1k_yff_ip}" $just1k_sub_client_ip {\n'
                '    "~^1:1:(.+)$" $1;\n'
                '    "~^1:"        $remote_addr;\n'
                f"    default       {geo_peer_var};\n"
                "}\n\n"
                'map "${just1k_is_trusted_cdn_peer}:${just1k_is_yandex_cdn_peer}:${just1k_yff_ip}" $just1k_sub_xff {\n'
                f'    "~^1:1:(.+)$" "$1, {geo_peer_var}";\n'
                f'    "~^1:"        "$remote_addr, {geo_peer_var}";\n'
                f"    default       {geo_peer_var};\n"
                "}\n\n"
            )
        else:
            geo_map_block += (
                "map $just1k_is_trusted_cdn_peer $just1k_sub_client_ip {\n"
                "    1       $remote_addr;\n"
                f"    default {geo_peer_var};\n"
                "}\n\n"
                "map $just1k_is_trusted_cdn_peer $just1k_sub_xff {\n"
                f'    1       "$remote_addr, {geo_peer_var}";\n'
                f"    default {geo_peer_var};\n"
                "}\n\n"
            )

    loc_blocks: list[str] = []
    if bot_domain:
        def _make_sub_proxy_loc(loc_prefix: str) -> str:
            clean_p = loc_prefix.rstrip("/") or "/sub"
            return (
                f"    location ^~ {clean_p}/ {{\n"
                + r'        if ($request_uri ~* "(%2e|%2f|%5c|%252e|%252f|%255c|%00|\\\\|\.\.)") {' + "\n"
                + "            return 400;\n"
                "        }\n"
                '        if ($request_method !~ "^(GET|HEAD|POST)$") {\n'
                "            return 405;\n"
                "        }\n"
                "        client_max_body_size 64k;\n"
                f'        set $just1k_bot_upstream "https://{bot_domain}";\n'
                "        proxy_pass $just1k_bot_upstream$request_uri;\n"
                "        proxy_http_version 1.1;\n"
                "        proxy_ssl_server_name on;\n"
                f"        proxy_ssl_name {bot_domain};\n"
                "        proxy_ssl_verify on;\n"
                "        proxy_ssl_trusted_certificate /etc/ssl/certs/ca-certificates.crt;\n"
                "        proxy_ssl_verify_depth 5;\n"
                "        proxy_connect_timeout 5s;\n"
                "        proxy_read_timeout 15s;\n"
                "        proxy_send_timeout 15s;\n"
                f"        proxy_set_header Host {bot_domain};\n"
                "        proxy_set_header X-Real-IP $just1k_sub_client_ip;\n"
                "        proxy_set_header X-Forwarded-For $just1k_sub_xff;\n"
                "        proxy_buffering off;\n"
                "        proxy_request_buffering off;\n"
                "        access_log off;\n"
                "    }\n"
            )

        loc_blocks.append(_make_sub_proxy_loc("/sub"))
        if sub_prefix != "/sub" and not sub_prefix.startswith("/sub/") and is_valid_nginx_path(sub_prefix):
            loc_blocks.append(_make_sub_proxy_loc(sub_prefix))

    def _make_xhttp_loc(c_path_raw: str, upstream_name: str) -> str:
        cp = str(c_path_raw or "").rstrip("/")
        if not is_valid_nginx_path(cp):
            sys.stderr.write(f"ERROR: unsafe nginx location path rejected: {c_path_raw!r}\n")
            sys.exit(1)
        return (
            f"    location ^~ {cp} {{\n"
            f"        rewrite ^{re.escape(cp)}/?$ {cp}/ break;\n"
            f"        proxy_pass http://{upstream_name};\n"
            "        proxy_http_version 1.1;\n"
            '        proxy_set_header Connection "";\n'
            "        proxy_pass_request_headers on;\n"
            "        proxy_set_header Host $host;\n"
            "        proxy_set_header X-Real-IP $just1k_xhttp_client_ip;\n"
            "        proxy_set_header X-Forwarded-For $just1k_xhttp_xff;\n"
            "        proxy_buffering off;\n"
            "        proxy_request_buffering off;\n"
            "        proxy_max_temp_file_size 0;\n"
            "        proxy_read_timeout 86400s;\n"
            "        proxy_send_timeout 86400s;\n"
            "        proxy_next_upstream off;\n"
            "        access_log off;\n"
            '        add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;\n'
            '        add_header X-Content-Type-Options "nosniff" always;\n'
            '        add_header Cache-Control "no-store, no-cache" always;\n'
            '        add_header CDN-Cache-Control "no-store" always;\n'
            '        add_header Pragma "no-cache" always;\n'
            '        add_header Expires "0" always;\n'
            '        add_header X-Accel-Buffering no always;\n'
            '        add_header Accept-Ranges none always;\n'
            "    }\n"
        )

    seen_loc_paths: set[str] = set()
    for ck in active_cdns:
        sp = cdn_provider_specs[ck]
        m_cfg = modules.get(ck, {})
        c_path = str(m_cfg.get("path") or f"{secret_base}/{sp['subpath']}").rstrip("/")
        seen_loc_paths.add(c_path)
        loc_blocks.append(_make_xhttp_loc(c_path, sp["upstream"]))
    for r_path, r_upstream, _r_sp in preset_nginx_routes:
        cp = str(r_path).rstrip("/")
        if cp and cp not in seen_loc_paths:
            seen_loc_paths.add(cp)
            loc_blocks.append(_make_xhttp_loc(cp, r_upstream))

    cdn_doms = [str(state.get("cdn_domain") or "").strip()]
    for ck in active_cdns:
        m_cfg = modules.get(ck, {})
        if isinstance(m_cfg, dict):
            cdn_doms.append(str(m_cfg.get("cdn_domain") or m_cfg.get("domain") or "").strip())
    safe_srv_names = [
        x for x in dict.fromkeys([domain] + cdn_doms)
        if x and x != "-" and is_valid_fqdn(x)
    ]
    srv_names = " ".join(safe_srv_names) or "localhost"
    resolver_block = ""
    if bot_domain:
        dns_list = " ".join(resolve_nginx_dns_servers(role="ru_hub"))
        resolver_block = (
            f"    resolver {dns_list} valid=30s ipv6=off;\n"
            "    resolver_timeout 5s;\n"
        )
    server_body = (
        f"    server_name {srv_names};\n"
        + "    server_tokens off;\n"
        + resolver_block
        + "    client_max_body_size 0;\n"
        + "    keepalive_requests 100000;\n"
        + "    keepalive_time 24h;\n"
        + "    keepalive_timeout 300s;\n"
        + "    large_client_header_buffers 4 64k;\n"
        + "    client_header_buffer_size 16k;\n"
        + "    tcp_nodelay on;\n"
        + "\n".join(cidr_lines) + "\n"
        + f"    real_ip_header {real_ip_hdr};\n"
        + "    real_ip_recursive on;\n\n"
        + "\n".join(loc_blocks) + "\n"
        + "    location / {\n"
        + "        access_log off;\n"
        + "        return 404;\n"
        + "    }\n"
        + "}\n"
    )
    h2_server_block = (
        "\nserver {\n" + h2_listen_8081 + server_body
        if has_vless_tls
        else ""
    )
    return (
        geo_map_block
        + catchall_block
        + "server {\n"
        + listen_block
        + server_body
        + h2_server_block
    )


def build_ru_hub_config(
    *,
    cfg: dict[str, Any],
    api_rule: dict[str, Any],
    state: dict[str, Any],
    links: dict[str, Any],
    clients_db: Any,
    modules: dict[str, Any],
    broken_modules: set[str],
    cdn_provider_specs: dict[str, Any],
    domain: str,
    bot_domain: str,
    sub_prefix: str,
    secret_base: str,
    xray_tls_dir: str,
    le_dir: str,
    ssl_reject_avail: bool,
    http2_dir_avail: bool = False,
) -> tuple[bool, bool, str]:
    """Build ru_hub Xray config (in-place) and return (nginx_needed, fallback80_needed, nginx_text)."""
    def mod_on(name: str) -> bool:
        if name in broken_modules:
            return False
        m = modules.get(name)
        return isinstance(m, dict) and m.get("enabled") is True

    vless_clients, wl_clients, revoked_vless, revoked_wl = _load_service_clients(clients_db)
    cfg["dns"] = {
        "queryStrategy": "UseIPv4",
        "servers": [
            "https+local://77.88.8.8/dns-query",
            "https+local://77.88.8.1/dns-query",
            "localhost",
        ],
    }
    cfg["routing"]["domainStrategy"] = "AsIs"
    has_vless_tls = mod_on("vless_tls")
    has_xhttp = mod_on("vless_xhttp")
    active_cdns = [k for k in cdn_provider_specs if mod_on(k)] if has_xhttp else []
    fallback80_needed = False

    std_cfg = links.get("standard") if isinstance(links.get("standard"), dict) else {}
    bi_cfg = links.get("bi") if isinstance(links.get("bi"), dict) else {}
    std_bridges_raw = std_cfg.get("bridges") if isinstance(std_cfg.get("bridges"), list) else []
    bi_bridges_raw = bi_cfg.get("bridges") if isinstance(bi_cfg.get("bridges"), list) else []

    std_inbounds: list[str] = []
    bi_inbounds: list[str] = []
    used_ports = {int(ib["port"]) for ib in cfg["inbounds"] if ib.get("port")}

    direct_inbound = None
    if has_vless_tls:
        c_file, k_file = _cert_pair(domain, xray_tls_dir, le_dir, domain)
        if has_xhttp:
            fallbacks = [
                {"alpn": "h2", "dest": "127.0.0.1:8081", "xver": 1},
                {"dest": "127.0.0.1:8080", "xver": 1},
            ]
        else:
            fallback80_needed = True
            fallbacks = [
                {"alpn": "h2", "dest": "127.0.0.1:81"},
                {"dest": "127.0.0.1:80"},
            ]
        direct_inbound = {
            "tag": "just1k-vless-direct",
            "listen": "0.0.0.0",
            "port": 443,
            "protocol": "vless",
            "settings": {
                "users": _active_clients_list(vless_clients, "xtls-rprx-vision", revoked_vless),
                "decryption": "none",
                "fallbacks": fallbacks,
            },
            "streamSettings": {
                "network": "tcp",
                "security": "tls",
                "tlsSettings": _build_tls_settings(
                    domain,
                    xray_tls_dir,
                    le_dir,
                    c_file,
                    k_file,
                    domain,
                    alpn=["h2", "http/1.1"],
                ),
            },
            "sniffing": {"enabled": True, "destOverride": ["tls", "http", "quic"], "routeOnly": True},
        }
        cfg["inbounds"].append(direct_inbound)
        std_inbounds.append("just1k-vless-direct")

    # Base CDN XHTTP inbounds (strict Auto-mode: :8003 cdn_yandex, :8004 cdn_turboflare)
    for cdn_key in active_cdns:
        spec = cdn_provider_specs[cdn_key]
        mod_cfg = modules.get(cdn_key, {})
        c_port = int(mod_cfg.get("port") or spec["port"])
        while c_port in used_ports:
            c_port += 1
        used_ports.add(c_port)
        c_tag = str(mod_cfg.get("tag") or spec["tag"])
        c_path = str(mod_cfg.get("path") or f"{secret_base}/{spec['subpath']}")
        spec_eff = dict(spec)
        if mod_cfg.get("xPaddingPlacement"):
            spec_eff["xPaddingPlacement"] = str(mod_cfg["xPaddingPlacement"])
        cfg["inbounds"].append(
            _build_xhttp_inbound(c_tag, c_port, c_path, spec_eff, _active_clients_list(wl_clients, "", revoked_wl))
        )
        bi_inbounds.append(c_tag)

    # Personal XHTTP inbounds for Auto-BI preset cards (supports 1+ exit nodes without bi.locations)
    next_port = 8005
    preset_nginx_routes: list[tuple[str, str, dict[str, Any]]] = []
    bi_preset_inbounds_by_slot: dict[str, tuple[str, list[str]]] = {}
    preset_pools_raw = bi_cfg.get("preset_pools") if isinstance(bi_cfg.get("preset_pools"), list) else []
    if "cdn_yandex" in active_cdns and preset_pools_raw:
        ya_sp = cdn_provider_specs["cdn_yandex"]
        ya_mod = modules.get("cdn_yandex", {})
        ya_spec_eff = dict(ya_sp)
        if isinstance(ya_mod, dict) and ya_mod.get("xPaddingPlacement"):
            ya_spec_eff["xPaddingPlacement"] = str(ya_mod["xPaddingPlacement"])
        seen_preset_slots: set[str] = set()
        for pp in preset_pools_raw:
            if not isinstance(pp, dict):
                continue
            p_slot = str(pp.get("slot") or "").strip().lower()
            if p_slot not in _VALID_BI_PRESET_SLOTS or p_slot in seen_preset_slots:
                continue
            raw_codes = pp.get("exit_codes")
            if not isinstance(raw_codes, list):
                continue
            clean_codes = list(dict.fromkeys(
                c for c in (clean_code(rc, "") for rc in raw_codes) if c
            ))
            if not clean_codes:
                continue
            seen_preset_slots.add(p_slot)
            loc_slug = f"preset_{p_slot}__cdn_yandex"
            p_tag = f"just1k-wl-inbound-{loc_slug}"
            while next_port in used_ports:
                next_port += 1
            p_port = next_port
            used_ports.add(p_port)
            p_path = f"{secret_base}/{ya_sp['subpath']}/preset_{p_slot}"
            if not p_path.startswith("/"):
                p_path = "/" + p_path
            cfg["inbounds"].append(
                _build_xhttp_inbound(p_tag, p_port, p_path, ya_spec_eff, _active_clients_list(wl_clients, "", revoked_wl))
            )
            bi_inbounds.append(p_tag)
            bi_preset_inbounds_by_slot[p_slot] = (p_tag, clean_codes)
            preset_nginx_routes.append((p_path, f"xray_xhttp_loc_{loc_slug}", ya_spec_eff))

    ru_domains = [
        "geosite:category-ru", "geosite:tld-ru",
        "domain:ru", "domain:su", "domain:xn--p1ai",
    ]
    # outbounds[0] MUST be a blocking freedom outbound (zero-leak fallback).
    cfg["outbounds"].append(_build_block_outbound("just1k-wl-block"))
    cfg["outbounds"].append({
        "tag": "just1k-wl-direct",
        "protocol": "freedom",
        "settings": {},
        "streamSettings": {"sockopt": {"domainStrategy": "UseIPv4", "mark": 255}},
    })

    def _bridge_conn_signature(peer: dict[str, Any]) -> tuple[Any, ...]:
        direction = normalize_bridge_direction(peer.get("direction"))
        uid = str(peer.get("uuid") or "").strip().lower()
        if direction == "reverse":
            return (
                direction,
                str(peer.get("ip") or "").strip(),
                443,
                str(peer.get("sni") or "").strip().lower(),
                uid,
                "vision",
                "",
                "",
            )
        try:
            p_port = int(peer.get("port") or 443)
        except (TypeError, ValueError):
            p_port = 443
        tr = normalize_bridge_transport(peer.get("transport"))
        xp = normalize_bridge_xhttp_path(peer.get("xhttp_path") or peer.get("path") or "") if tr == "xhttp" else ""
        return (
            direction,
            str(peer.get("ip") or "").strip(),
            p_port,
            str(peer.get("sni") or "").strip().lower(),
            uid,
            tr,
            xp,
            normalize_bridge_fp(peer.get("fp") or peer.get("bridge_fp")),
        )

    reverse_bridge_tags: set[str] = set()
    seen_reverse_uuids = {
        str(u.get("id") or "").strip().lower()
        for u in ((direct_inbound.get("settings") or {}).get("users") or [])
        if isinstance(u, dict) and u.get("id")
    } if direct_inbound is not None else set()

    def _register_ru_bridge(ob_tag: str, peer: dict[str, Any]) -> bool:
        direction = normalize_bridge_direction(peer.get("direction"))
        if direction == "reverse":
            if direct_inbound is None:
                return False
            uid = str(peer.get("uuid") or "").strip().lower()
            if not is_valid_uuid(uid) or uid in seen_reverse_uuids or ob_tag in reverse_bridge_tags:
                return False
            seen_reverse_uuids.add(uid)
            reverse_bridge_tags.add(ob_tag)
            direct_inbound["settings"]["users"].append({
                "id": uid,
                "email": f"{ob_tag}:revbridge",
                "flow": "xtls-rprx-vision",
                "level": 1,
                "reverse": {"tag": ob_tag},
            })
            return True
        ob = _build_bridge_outbound(ob_tag, peer)
        if ob is None:
            return False
        cfg["outbounds"].append(ob)
        return True

    std_outbounds: dict[str, str] = {}
    std_sig_to_tag: dict[tuple[Any, ...], str] = {}
    std_tags_by_loc: dict[str, list[str]] = {}
    std_default_by_loc: dict[str, str] = {}
    std_all_tags: list[str] = []
    std_default_tag: str | None = None
    for idx, p in enumerate(std_bridges_raw):
        if not isinstance(p, dict):
            continue
        p_code = clean_code(p.get("code"), f"hub{idx+1}")
        loc_key = clean_code(p.get("location_code") or p.get("code"), p_code)
        ob_tag = f"bridge-std-{p_code}"
        if p_code in std_outbounds or not _register_ru_bridge(ob_tag, p):
            continue
        std_outbounds[p_code] = ob_tag
        std_sig_to_tag[_bridge_conn_signature(p)] = ob_tag
        std_tags_by_loc.setdefault(loc_key, []).append(ob_tag)
        std_all_tags.append(ob_tag)
        if p.get("is_default") and loc_key not in std_default_by_loc:
            std_default_by_loc[loc_key] = ob_tag
        if not std_default_tag or p.get("is_default"):
            std_default_tag = ob_tag

    bi_outbounds: dict[str, str] = {}
    bi_tags_by_loc: dict[str, list[str]] = {}
    bi_default_by_loc: dict[str, str] = {}
    bi_all_tags: list[str] = []
    bi_default_tag: str | None = None
    for idx, p in enumerate(bi_bridges_raw):
        if not isinstance(p, dict):
            continue
        p_code = clean_code(p.get("code"), f"hub{idx+1}")
        loc_key = clean_code(p.get("location_code") or p.get("code"), p_code)
        if p_code in bi_outbounds:
            continue
        reused_tag = std_sig_to_tag.get(_bridge_conn_signature(p))
        if reused_tag:
            ob_tag = reused_tag
        else:
            ob_tag = f"bridge-bi-{p_code}"
            if not _register_ru_bridge(ob_tag, p):
                continue
        bi_outbounds[p_code] = ob_tag
        loc_tags = bi_tags_by_loc.setdefault(loc_key, [])
        if ob_tag not in loc_tags:
            loc_tags.append(ob_tag)
        if ob_tag not in bi_all_tags:
            bi_all_tags.append(ob_tag)
        if p.get("is_default") and loc_key not in bi_default_by_loc:
            bi_default_by_loc[loc_key] = ob_tag
        if not bi_default_tag or p.get("is_default"):
            bi_default_tag = ob_tag

    probe_bridges_raw = links.get("probe_bridges") if isinstance(links.get("probe_bridges"), list) else []
    probe_only_tags: list[str] = []
    for idx, p in enumerate(probe_bridges_raw):
        if not isinstance(p, dict):
            continue
        p_code = clean_code(p.get("code"), f"probe{idx+1}")
        ob_tag = f"bridge-probe-{p_code}"
        if ob_tag in probe_only_tags or not _register_ru_bridge(ob_tag, p):
            continue
        probe_only_tags.append(ob_tag)

    if reverse_bridge_tags:
        cfg["policy"]["levels"]["1"] = {
            "handshake": 10,
            "connIdle": 300,
            "uplinkOnly": 1,
            "downlinkOnly": 1,
            "bufferSize": 128,
        }

    all_probe_tags = list(dict.fromkeys(list(std_outbounds.values()) + list(bi_outbounds.values()) + probe_only_tags))
    probe_rules: list[dict[str, Any]] = []
    if all_probe_tags:
        probe_socks_port = 10809
        while probe_socks_port in used_ports:
            probe_socks_port += 1
        used_ports.add(probe_socks_port)
        cfg["inbounds"].append({
            "tag": "just1k-probe-socks",
            "listen": "127.0.0.1",
            "port": probe_socks_port,
            "protocol": "socks",
            "settings": {
                "auth": "password",
                "users": [{"user": t, "pass": "just1k-probe"} for t in all_probe_tags],
                "udp": False,
                "userLevel": 1,
            },
            "sniffing": {"enabled": False},
        })
        for t in all_probe_tags:
            probe_rules.append({
                "type": "field",
                "inboundTag": ["just1k-probe-socks"],
                "user": [t],
                "outboundTag": t,
            })

    balancers: list[dict[str, Any]] = []
    observed_tags: set[str] = set()

    def _route_target_for_tags(bal_tag: str, tags: list[str], fallback_tag: str, preferred_tag: str | None = None) -> dict[str, str]:
        if len(tags) >= 2:
            if not any(b["tag"] == bal_tag for b in balancers):
                eff_fallback = (
                    preferred_tag
                    if preferred_tag in tags
                    else (fallback_tag if fallback_tag in tags else tags[0])
                )
                balancers.append({
                    "tag": bal_tag,
                    "selector": list(tags),
                    "strategy": {"type": "roundRobin"},
                    "fallbackTag": eff_fallback,
                })
                observed_tags.update(tags)
            return {"balancerTag": bal_tag}
        if len(tags) == 1:
            return {"outboundTag": tags[0]}
        return {"outboundTag": fallback_tag}

    std_loc_rules: list[dict[str, Any]] = []
    for lc, loc_tags in std_tags_by_loc.items():
        if loc_tags:
            loc_pref = std_default_by_loc.get(lc) or std_default_tag
            target_kw = _route_target_for_tags(f"bal-std-{lc}", loc_tags, "just1k-wl-block", loc_pref)
            std_loc_rules.append({
                "type": "field",
                "inboundTag": ["just1k-vless-direct"],
                "user": [f"regexp::{lc}:std$", f"regexp::{lc}$"],
                **target_kw,
            })

    all_client_inbounds = list(dict.fromkeys(std_inbounds + bi_inbounds))
    rules = [api_rule] + _antiabuse_rules() + probe_rules
    if all_client_inbounds:
        rules.append(
            {"type": "field", "inboundTag": all_client_inbounds, "domain": ru_domains, "outboundTag": "just1k-wl-direct"}
        )
        rules.append(
            {"type": "field", "inboundTag": all_client_inbounds, "ip": ["geoip:ru"], "outboundTag": "just1k-wl-direct"}
        )
    rules.extend(std_loc_rules)

    # Personal routing rules for Auto-BI preset cards (supports 1+ exit nodes)
    for p_slot, (p_tag, p_codes) in bi_preset_inbounds_by_slot.items():
        pool_tags: list[str] = []
        for ec in p_codes:
            for bt in bi_tags_by_loc.get(ec, []):
                if bt not in pool_tags:
                    pool_tags.append(bt)
        if pool_tags:
            pool_pref = next(
                (bi_default_by_loc[ec] for ec in p_codes if ec in bi_default_by_loc and bi_default_by_loc[ec] in pool_tags),
                pool_tags[0],
            )
            target_kw = _route_target_for_tags(
                f"bal-bi-preset_{p_slot}",
                pool_tags,
                bi_default_tag or "just1k-wl-block",
                pool_pref,
            )
            rules.append({"type": "field", "inboundTag": [p_tag], **target_kw})

    # Zero-Trust Fallback: balance whenever >= 2 bridge tags exist (even behind 1 EU hub).
    if std_inbounds:
        std_fb_kw = _route_target_for_tags(
            "bal-std-default", std_all_tags, std_default_tag or "just1k-wl-block", std_default_tag
        )
        rules.append({"type": "field", "inboundTag": std_inbounds, **std_fb_kw})
    if bi_inbounds:
        bi_fb_kw = _route_target_for_tags(
            "bal-bi-default", bi_all_tags, bi_default_tag or "just1k-wl-block", bi_default_tag
        )
        rules.append({"type": "field", "inboundTag": bi_inbounds, **bi_fb_kw})

    if balancers:
        cfg["routing"]["balancers"] = balancers
        if observed_tags & reverse_bridge_tags:
            cfg["burstObservatory"] = {
                "subjectSelector": sorted(observed_tags),
                "pingConfig": {
                    "destination": "https://www.google.com/generate_204",
                    "interval": "60s",
                    "sampling": 1,
                    "timeout": "5s",
                },
            }
        else:
            cfg["observatory"] = {
                "subjectSelector": sorted(observed_tags),
                "probeURL": "https://www.google.com/generate_204",
                "probeInterval": "120s",
                "enableConcurrency": False,
            }

    cfg["routing"]["rules"] = rules

    nginx_text = ""
    if has_xhttp:
        nginx_text = build_ru_hub_nginx(
            state=state,
            domain=domain,
            bot_domain=bot_domain,
            sub_prefix=sub_prefix,
            secret_base=secret_base,
            has_vless_tls=has_vless_tls,
            ssl_reject_avail=ssl_reject_avail,
            active_cdns=active_cdns,
            cdn_provider_specs=cdn_provider_specs,
            modules=modules,
            preset_nginx_routes=preset_nginx_routes,
            xray_tls_dir=xray_tls_dir,
            le_dir=le_dir,
            http2_dir_avail=http2_dir_avail,
        )
    return has_xhttp, fallback80_needed, nginx_text


def build_eu_hub_config(
    *,
    cfg: dict[str, Any],
    api_rule: dict[str, Any],
    state: dict[str, Any],
    links: dict[str, Any],
    domain: str,
    xray_tls_dir: str,
    le_dir: str,
) -> tuple[bool, str, str]:
    """Build eu_hub Xray config (in-place) and return (fallback80_needed, resolved_tunnel_uuid, resolved_bridge_xhttp_path)."""
    c_file, k_file = _cert_pair(domain, xray_tls_dir, le_dir, domain)
    bridge_transport = normalize_bridge_transport(state.get("bridge_transport"))
    bridge_xhttp_path = ""
    resolved_bridge_xhttp_path = ""
    if bridge_transport == "xhttp":
        norm_bxp = normalize_bridge_xhttp_path(state.get("bridge_xhttp_path") or "")
        if norm_bxp:
            bridge_xhttp_path = norm_bxp
            if norm_bxp != str(state.get("bridge_xhttp_path") or ""):
                resolved_bridge_xhttp_path = bridge_xhttp_path
        else:
            bridge_xhttp_path = f"/assets_{secrets.token_hex(4)}"
            resolved_bridge_xhttp_path = bridge_xhttp_path

    fallback80_needed = bridge_transport != "xhttp"
    t_uuid = str(state.get("tunnel_uuid") or "").strip()
    resolved_tunnel_uuid = ""
    if not is_valid_uuid(t_uuid):
        t_uuid = str(uuid_lib.uuid4())
        resolved_tunnel_uuid = t_uuid
    relay_port = normalize_relay_port(state.get("relay_port"))

    in_clients_map: dict[str, dict[str, Any]] = {}
    for item in (links.get("routes") or []):
        if isinstance(item, dict) and item.get("ingress_uuid"):
            uid = str(item["ingress_uuid"]).strip()
            if not is_valid_uuid(uid):
                continue
            raw_ru = str(item.get("route_user") or "").strip()
            if raw_ru and not is_valid_route_user(raw_ru):
                continue
            em = raw_ru or f"ingress-{clean_code(item.get('code'), 'rt')}@just1k"
            if uid not in in_clients_map or item.get("route_user"):
                client_entry: dict[str, Any] = {"id": uid, "email": em}
                if bridge_transport != "xhttp":
                    client_entry["flow"] = "xtls-rprx-vision"
                in_clients_map[uid] = client_entry

    eu_tls_settings = _build_tls_settings(
        domain,
        xray_tls_dir,
        le_dir,
        c_file,
        k_file,
        domain,
        alpn=["h2", "http/1.1"],
        reject_unknown_sni=True,
    )
    if bridge_transport == "xhttp":
        eu_inbound_settings: dict[str, Any] = {
            "users": list(in_clients_map.values()),
            "decryption": "none",
        }
        eu_stream_settings: dict[str, Any] = {
            "network": "xhttp",
            "security": "tls",
            "tlsSettings": eu_tls_settings,
            "xhttpSettings": {
                "mode": "stream-one",
                "path": bridge_xhttp_path,
            },
        }
    else:
        eu_inbound_settings = {
            "users": list(in_clients_map.values()),
            "decryption": "none",
            "fallbacks": [
                {"alpn": "h2", "dest": "127.0.0.1:81"},
                {"dest": "127.0.0.1:80"},
            ],
        }
        eu_stream_settings = {
            "network": "tcp",
            "security": "tls",
            "tlsSettings": eu_tls_settings,
        }

    cfg["inbounds"].append({
        "tag": "inbound-tls",
        "listen": "0.0.0.0",
        "port": relay_port,
        "protocol": "vless",
        "settings": eu_inbound_settings,
        "streamSettings": eu_stream_settings,
        "sniffing": {"enabled": False},
    })

    exit_sources = links.get("exit_nodes") if isinstance(links.get("exit_nodes"), list) else []
    primary_exit_tag: str | None = None
    route_rules = [api_rule] + _antiabuse_rules()
    seen_exits: dict[str, dict[str, Any]] = {}
    exit_by_id: dict[str, str] = {}
    exit_by_code: dict[str, str] = {}
    for idx, p in enumerate(exit_sources):
        if not isinstance(p, dict):
            continue
        p_code = clean_code(p.get("code"), f"exit{idx+1}")
        explicit_tag = str(p.get("tag") or "").strip()
        ob_tag = explicit_tag if (explicit_tag and re.fullmatch(r"[a-zA-Z0-9_-]+", explicit_tag)) else f"exit-{p_code}"
        if ob_tag in seen_exits:
            ob_tag = f"exit-{p_code}-{idx+1}"
        ob = _build_bridge_outbound(ob_tag, p, flow="xtls-rprx-vision", use_utls=False)
        if ob is None:
            continue
        seen_exits[ob_tag] = ob
        cfg["outbounds"].append(ob)
        if p.get("id"):
            exit_by_id[str(p["id"]).strip()] = ob_tag
        exit_by_code.setdefault(p_code, ob_tag)
        if not primary_exit_tag or p.get("is_default"):
            primary_exit_tag = ob_tag
        if p.get("route_user") and is_valid_route_user(str(p["route_user"]).strip()):
            route_rules.append({
                "type": "field",
                "user": [str(p["route_user"]).strip()],
                "outboundTag": ob_tag,
            })

    for rt in (links.get("routes") or []):
        if not isinstance(rt, dict) or not rt.get("route_user"):
            continue
        safe_rt_user = str(rt["route_user"]).strip()
        if not is_valid_route_user(safe_rt_user):
            continue
        target_tag = None
        if rt.get("exit_id") and str(rt["exit_id"]).strip() in exit_by_id:
            target_tag = exit_by_id[str(rt["exit_id"]).strip()]
        elif rt.get("exit_code"):
            cand_code = clean_code(rt["exit_code"], "")
            cand_tag = f"exit-{cand_code}"
            target_tag = cand_tag if cand_tag in seen_exits else exit_by_code.get(cand_code)
        if target_tag and target_tag in seen_exits:
            route_rules.append({
                "type": "field",
                "user": [safe_rt_user],
                "outboundTag": target_tag,
            })

    seen_rev_out_tags: set[str] = set()
    seen_rev_in_tags: set[str] = set()
    for idx, rt in enumerate(links.get("reverse_targets") or []):
        if not isinstance(rt, dict):
            continue
        target_tag = None
        if rt.get("exit_id") and str(rt["exit_id"]).strip() in exit_by_id:
            target_tag = exit_by_id[str(rt["exit_id"]).strip()]
        elif rt.get("exit_code"):
            cand_code = clean_code(rt["exit_code"], "")
            cand_tag = f"exit-{cand_code}"
            target_tag = cand_tag if cand_tag in seen_exits else exit_by_code.get(cand_code)
        if not target_tag or target_tag not in seen_exits:
            continue
        rt_code = clean_code(rt.get("code"), f"rev{idx+1}")
        ob_tag = f"rev-out-{rt_code}"
        in_tag = f"rev-in-{rt_code}"
        if ob_tag in seen_rev_out_tags or in_tag in seen_rev_in_tags:
            continue
        rt_peer = dict(rt)
        rt_peer["transport"] = "vision"
        rt_peer.pop("xhttp_path", None)
        rt_peer.pop("path", None)
        ob = _build_bridge_outbound(
            ob_tag,
            rt_peer,
            flow="xtls-rprx-vision",
            use_utls=True,
            alpn=["http/1.1"],
        )
        if ob is None:
            continue
        ob["settings"]["reverse"] = {"tag": in_tag}
        seen_rev_out_tags.add(ob_tag)
        seen_rev_in_tags.add(in_tag)
        cfg["outbounds"].append(ob)
        route_rules.append({
            "type": "field",
            "inboundTag": [in_tag],
            "outboundTag": target_tag,
        })

    cfg["outbounds"].append(_build_block_outbound("just1k-wl-block"))
    route_rules.append({
        "type": "field",
        "inboundTag": ["inbound-tls"],
        "outboundTag": primary_exit_tag or "just1k-wl-block",
    })
    cfg["routing"]["rules"] = route_rules
    return fallback80_needed, resolved_tunnel_uuid, resolved_bridge_xhttp_path


def build_exit_node_config(
    *,
    cfg: dict[str, Any],
    api_rule: dict[str, Any],
    state: dict[str, Any],
    links: dict[str, Any],
    domain: str,
    xray_tls_dir: str,
    le_dir: str,
) -> str:
    """Build exit_node Xray config (in-place) and return resolved_tunnel_uuid."""
    c_file, k_file = _cert_pair(domain, xray_tls_dir, le_dir, domain)
    t_uuid = str(state.get("tunnel_uuid") or "").strip()
    resolved_tunnel_uuid = ""
    if not is_valid_uuid(t_uuid):
        t_uuid = str(uuid_lib.uuid4())
        resolved_tunnel_uuid = t_uuid

    bridge_clients: dict[str, dict[str, str]] = {}

    def _add_exit_bridge(uid: str, email: str) -> None:
        if is_valid_uuid(uid) and uid not in bridge_clients:
            bridge_clients[uid] = {"id": uid, "email": email, "flow": "xtls-rprx-vision"}

    _add_exit_bridge(t_uuid, "hub-bridge@just1k")
    for item in (links.get("incoming_hubs") or []):
        if isinstance(item, dict):
            uid = str(item.get("uuid") or item.get("bridge_uuid") or "").strip()
            em = str(item.get("email") or f"hub-{clean_code(item.get('code'), 'eu')}@just1k")
            _add_exit_bridge(uid, em)
        elif isinstance(item, str):
            _add_exit_bridge(item.strip(), f"hub-{item.strip()[:8]}@just1k")

    cfg["inbounds"].append({
        "tag": "just1k-vless-direct",
        "listen": "0.0.0.0",
        "port": 443,
        "protocol": "vless",
        "settings": {
            "users": list(bridge_clients.values()),
            "decryption": "none",
        },
        "streamSettings": {
            "network": "tcp",
            "security": "tls",
            "tlsSettings": _build_tls_settings(
                domain, xray_tls_dir, le_dir, c_file, k_file, domain, reject_unknown_sni=True
            ),
        },
    })
    cfg["routing"]["domainStrategy"] = "IPOnDemand"
    cfg["outbounds"] = [
        {"tag": "direct", "protocol": "freedom", "settings": {}, "streamSettings": {"sockopt": {"domainStrategy": "UseIPv4", "mark": 255}}},
        _build_block_outbound("just1k-wl-block"),
    ]
    cfg["routing"]["rules"] = [api_rule] + _antiabuse_rules() + [
        {"type": "field", "inboundTag": ["just1k-vless-direct"], "outboundTag": "direct"}
    ]
    return resolved_tunnel_uuid


def main() -> None:
    if len(sys.argv) < 12:
        sys.stderr.write(
            "Usage: config_builder.py <state_path> <clients_path> <links_path> "
            "<out_xray_path> <out_nginx_path> <out_upstreams_path> <xray_tls_dir> <le_dir> "
            "<cdn_specs_raw> <broken_csv> <ssl_reject_avail>\n"
        )
        sys.exit(1)

    (
        state_path,
        clients_path,
        links_path,
        out_xray_path,
        out_nginx_path,
        out_upstreams_path,
        xray_tls_dir,
        le_dir,
        cdn_specs_raw,
        broken_csv,
        ssl_reject_avail_str,
    ) = sys.argv[1:12]

    ssl_reject_avail = ssl_reject_avail_str == "true"
    http2_dir_avail = len(sys.argv) >= 13 and sys.argv[12] == "true"
    broken_modules = {x.strip() for x in broken_csv.split(",") if x.strip()}

    try:
        cdn_provider_specs = json.loads(cdn_specs_raw)
        if not isinstance(cdn_provider_specs, dict):
            cdn_provider_specs = {}
    except Exception:
        cdn_provider_specs = {}

    state = load_json(state_path, {}, fail_closed=True)
    if not isinstance(state, dict):
        state = {}

    links = load_json(links_path, {}, fail_closed=True)
    if not isinstance(links, dict):
        links = {}

    role = str(state.get("role", "unconfigured")).strip().lower()
    domain = str(state.get("domain", "")).strip()
    raw_bot_domain = str(state.get("bot_domain", "")).strip()
    bot_domain = raw_bot_domain if raw_bot_domain and raw_bot_domain != "-" and is_valid_fqdn(raw_bot_domain) else ""
    sub_prefix = str(state.get("sub_path_prefix") or "/sub/wl").strip().rstrip("/") or "/sub/wl"
    if not sub_prefix.startswith("/"):
        sub_prefix = "/" + sub_prefix

    bi_links_sec = links.get("bi") if isinstance(links.get("bi"), dict) else {}
    links_secret_raw = str(
        bi_links_sec.get("secret_base_path") or links.get("secret_base_path") or ""
    ).strip().rstrip("/")
    if links_secret_raw and not links_secret_raw.startswith("/"):
        links_secret_raw = "/" + links_secret_raw
    if is_valid_secret_base_path(links_secret_raw):
        secret_base = links_secret_raw
    else:
        secret_base = str(state.get("secret_base_path") or "").strip().rstrip("/")
        if not secret_base or secret_base in ("/", "/none"):
            secret_base = "/assets_" + secrets.token_hex(4)
        elif not secret_base.startswith("/"):
            secret_base = "/" + secret_base

    modules = state.get("modules") if isinstance(state.get("modules"), dict) else {}
    clients_db = load_json(clients_path, {}, fail_closed=True)

    is_ru_hub = role == "ru_hub"
    level0_policy: dict[str, Any] = {
        "handshake": 10,
        "connIdle": 300,
        "uplinkOnly": 1,
        "downlinkOnly": 1,
        "bufferSize": 128,
    }
    if is_ru_hub:
        level0_policy["statsUserUplink"] = True
        level0_policy["statsUserDownlink"] = True

    cfg: dict[str, Any] = {
        "log": {"access": "none", "loglevel": "warning"},
        "stats": {},
        "api": {"tag": "api", "services": ["HandlerService", "StatsService"]},
        "policy": {
            "levels": {"0": level0_policy},
            "system": {
                "statsInboundUplink": is_ru_hub,
                "statsInboundDownlink": is_ru_hub,
            },
        },
        "inbounds": [
            {
                "tag": "just1k-wl-api-grpc",
                "listen": "127.0.0.1",
                "port": 10085,
                "protocol": "dokodemo-door",
                "settings": {"rewriteAddress": "127.0.0.1"},
            }
        ],
        "outbounds": [],
        "routing": {"domainStrategy": "IPIfNonMatch", "rules": []},
    }
    api_rule = {"type": "field", "inboundTag": ["just1k-wl-api-grpc"], "outboundTag": "api"}

    nginx_needed = False
    fallback80_needed = False
    resolved_tunnel_uuid = ""
    resolved_bridge_xhttp_path = ""
    nginx_text = ""

    if role == "ru_hub":
        nginx_needed, fallback80_needed, nginx_text = build_ru_hub_config(
            cfg=cfg,
            api_rule=api_rule,
            state=state,
            links=links,
            clients_db=clients_db,
            modules=modules,
            broken_modules=broken_modules,
            cdn_provider_specs=cdn_provider_specs,
            domain=domain,
            bot_domain=bot_domain,
            sub_prefix=sub_prefix,
            secret_base=secret_base,
            xray_tls_dir=xray_tls_dir,
            le_dir=le_dir,
            ssl_reject_avail=ssl_reject_avail,
            http2_dir_avail=http2_dir_avail,
        )
        if nginx_needed and out_nginx_path:
            with open(out_nginx_path, "w", encoding="utf-8") as nfp:
                nfp.write(nginx_text)
        if nginx_needed and out_upstreams_path:
            with open(out_upstreams_path, "w", encoding="utf-8") as ufp:
                ufp.write(build_xhttp_upstreams(cfg))
    elif role == "eu_hub":
        fallback80_needed, resolved_tunnel_uuid, resolved_bridge_xhttp_path = build_eu_hub_config(
            cfg=cfg,
            api_rule=api_rule,
            state=state,
            links=links,
            domain=domain,
            xray_tls_dir=xray_tls_dir,
            le_dir=le_dir,
        )
    elif role == "exit_node":
        resolved_tunnel_uuid = build_exit_node_config(
            cfg=cfg,
            api_rule=api_rule,
            state=state,
            links=links,
            domain=domain,
            xray_tls_dir=xray_tls_dir,
            le_dir=le_dir,
        )

    with open(out_xray_path, "w", encoding="utf-8") as xfp:
        json.dump(cfg, xfp, indent=2, ensure_ascii=False)

    print(json.dumps({
        "nginx_needed": nginx_needed,
        "fallback80_needed": fallback80_needed,
        "secret_base_path": secret_base,
        "tunnel_uuid": resolved_tunnel_uuid,
        "bridge_xhttp_path": resolved_bridge_xhttp_path,
    }))


if __name__ == "__main__":
    main()
