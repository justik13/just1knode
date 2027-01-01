"""Shared strict validation and normalization helpers for xray-api and config_builder."""

from __future__ import annotations

import ipaddress
import re
import uuid as uuid_lib
from typing import Any

SAFE_NGINX_PATH_RE = re.compile(r"^/[A-Za-z0-9._/~-]+$")
SAFE_ROUTE_USER_RE = re.compile(r"^[A-Za-z0-9._@:-]{1,128}$")
_FORBIDDEN_ROUTE_USER_PREFIXES = ("regexp:", "domain:", "keyword:", "full:", "geosite:")
FQDN_RE = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}")
CLEAN_CODE_RE = re.compile(r"[^a-z0-9_-]")


def is_valid_route_user(val: Any) -> bool:
    if not isinstance(val, str):
        return False
    cleaned = val.strip()
    if not cleaned or len(cleaned) > 128 or ">>>" in cleaned:
        return False
    lower = cleaned.lower()
    if lower.startswith(_FORBIDDEN_ROUTE_USER_PREFIXES):
        return False
    return bool(SAFE_ROUTE_USER_RE.fullmatch(cleaned))


def validate_route_user_strict(val: Any) -> str:
    cleaned = str(val or "").strip()
    if not is_valid_route_user(cleaned):
        raise ValueError(f"Invalid route_user: {val!r}")
    return cleaned

VALID_BRIDGE_TRANSPORTS = frozenset({"vision", "xhttp"})
VALID_BRIDGE_DIRECTIONS = frozenset({"forward", "reverse"})
VALID_BRIDGE_FPS = frozenset({"hellochrome_155", "chrome", "firefox"})


def is_valid_ipv4(val: Any) -> bool:
    try:
        ipaddress.IPv4Address(str(val).strip())
        return True
    except Exception:
        return False


def validate_ipv4_strict(val: Any) -> str:
    raw = str(val or "").strip()
    ipaddress.IPv4Address(raw)
    return raw


def is_valid_fqdn(val: Any) -> bool:
    s = str(val or "").strip().lower().rstrip(".")
    if not s or len(s) > 253 or is_valid_ipv4(s):
        return False
    return bool(FQDN_RE.fullmatch(s))


def validate_fqdn_strict(val: Any) -> str:
    dom = str(val or "").strip().lower().rstrip(".")
    if not dom or len(dom) > 253:
        raise ValueError("SNI domain must be non-empty FQDN")
    if is_valid_ipv4(dom):
        raise ValueError("Bare IP address is forbidden as SNI (Zero-Signature requires FQDN)")
    if not FQDN_RE.fullmatch(dom):
        raise ValueError(f"Invalid FQDN format for SNI: {dom}")
    return dom


def is_valid_uuid(val: Any) -> bool:
    try:
        uuid_lib.UUID(str(val or "").strip())
        return True
    except Exception:
        return False


def validate_uuid_strict(val: Any) -> str:
    return str(uuid_lib.UUID(str(val or "").strip())).lower()


def clean_code(val: Any, fallback: str = "") -> str:
    c = CLEAN_CODE_RE.sub("", str(val or "").strip().lower())
    return c or fallback


def is_valid_nginx_path(val: Any) -> bool:
    if not isinstance(val, str) or not val or len(val) > 256:
        return False
    if not val.startswith("/") or ".." in val:
        return False
    if not SAFE_NGINX_PATH_RE.fullmatch(val):
        return False
    return bool(val.rstrip("/"))


def validate_nginx_path_strict(val: Any) -> str:
    if not isinstance(val, str) or not val:
        raise ValueError("Location path must be a non-empty string")
    if len(val) > 256:
        raise ValueError("Location path exceeds maximum length of 256 characters")
    if not val.startswith("/") or ".." in val:
        raise ValueError(f"Invalid location path: {val!r}")
    if not SAFE_NGINX_PATH_RE.fullmatch(val) or not val.rstrip("/"):
        raise ValueError(f"Location path contains forbidden characters: {val!r}")
    return val


def is_valid_secret_base_path(val: Any, *, max_len: int = 256) -> bool:
    if not isinstance(val, str) or len(val) > max_len or not is_valid_nginx_path(val):
        return False
    clean = val.rstrip("/")
    if len(clean) < 3 or len(clean) > max_len or "//" in clean:
        return False
    if clean in ("/.", "/sub", "/std", "/none") or "/./" in clean or clean.endswith("/."):
        return False
    return not clean.startswith(("/sub/", "/std/"))


def validate_secret_path_strict(value: Any, *, field_name: str = "path", max_len: int = 256) -> str:
    cleaned = str(value or "").strip().rstrip("/")
    validated = validate_nginx_path_strict(cleaned)
    if (
        len(validated) < 3
        or len(validated) > max_len
        or "//" in validated
        or validated in ("/.", "/sub", "/std", "/none")
        or "/./" in validated
        or validated.endswith("/.")
        or validated.startswith(("/sub/", "/std/"))
    ):
        raise ValueError(f"Invalid {field_name}: {value!r}")
    return validated


def normalize_relay_port(raw_val: Any) -> int:
    """Parse and validate EU hub relay_port (1..65535), falling back to 443."""
    if raw_val is None or isinstance(raw_val, bool):
        return 443
    try:
        port = int(str(raw_val).strip())
    except (ValueError, TypeError):
        return 443
    return port if 1 <= port <= 65535 else 443


def normalize_bridge_transport(val: Any) -> str:
    s = str(val or "").strip().lower()
    return s if s in VALID_BRIDGE_TRANSPORTS else "vision"


def normalize_bridge_direction(val: Any) -> str:
    s = str(val or "").strip().lower()
    return s if s in VALID_BRIDGE_DIRECTIONS else "forward"


def normalize_bridge_fp(val: Any) -> str:
    s = str(val or "").strip().lower()
    return s if s in VALID_BRIDGE_FPS else "hellochrome_155"


def normalize_bridge_xhttp_path(val: Any) -> str:
    if not isinstance(val, str):
        return ""
    clean = val.strip().rstrip("/")
    if not is_valid_secret_base_path(clean, max_len=128):
        return ""
    return clean
