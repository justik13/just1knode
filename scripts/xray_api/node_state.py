"""Shared state/links/cert/module-error snapshot helpers for xray-api."""

from __future__ import annotations

import fcntl
import json
import logging
import os
import subprocess
import tempfile
import threading
import time
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger("xray_api")

_SSL_CERT_CACHE_TTL = 300.0
_SSL_CERT_NEG_CACHE_TTL = 15.0
_ssl_cert_cache_lock = threading.Lock()
_ssl_cert_cache: Dict[str, Any] = {
    "key": None,
    "checked_at": 0.0,
    "expires_dt": None,
}


def read_json_dict(path: Path) -> Dict[str, Any]:
    """Read a JSON object safely from disk; return {} on missing/invalid content."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception as e:
        logger.debug("Could not read JSON dict at %s: %s", path, e)
        return {}


def atomic_write_json(path: Path, payload: Any, mode: int = 0o660) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = Path(f"{path}.lock")
    lock_flags = os.O_CREAT | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
    lock_fd = os.open(str(lock_path), lock_flags, 0o660)
    with os.fdopen(lock_fd, "a", encoding="utf-8") as lock_fp:
        fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX)
        try:
            fd, tmp_str = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
            tmp_path = Path(tmp_str)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fp:
                    json.dump(payload, fp, indent=2, ensure_ascii=False)
                    fp.write("\n")
                    fp.flush()
                    os.fsync(fp.fileno())
                with suppress(Exception):
                    os.chmod(tmp_path, mode)
                os.replace(tmp_path, path)
            except Exception:
                with suppress(Exception):
                    tmp_path.unlink(missing_ok=True)
                raise
        finally:
            fcntl.flock(lock_fp.fileno(), fcntl.LOCK_UN)


def load_last_apply_dict(state_dir: Path) -> Optional[Dict[str, Any]]:
    lp = state_dir / "last_apply.json"
    if not lp.exists():
        return None
    try:
        data = json.loads(lp.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        res: Dict[str, Any] = {
            "ok": bool(data.get("ok")),
            "rc": int(data["rc"]) if data.get("rc") is not None else None,
            "role": str(data.get("role") or ""),
            "ts": int(data["ts"]) if data.get("ts") is not None else None,
        }
        err_val = data.get("error") or data.get("rollback_error")
        if err_val:
            res["error"] = str(err_val)[:500]
        return res
    except Exception as e:
        logger.debug("Could not read last_apply.json at %s: %s", lp, e)
    return None


def find_node_cert_path(domain: str, xray_config_path: Path) -> Optional[Path]:
    env_cert = (os.getenv("SSL_CERT_PATH") or "").strip()
    candidates = []
    if env_cert:
        candidates.append(Path(env_cert))
    xray_tls_dir = Path(os.getenv("XRAY_TLS_DIR") or str(xray_config_path.parent / "tls"))
    le_dir = Path(os.getenv("LETSENCRYPT_DIR", "/etc/letsencrypt"))
    clean_dom = (domain or "").strip()
    if clean_dom and clean_dom != "-":
        candidates.append(xray_tls_dir / f"{clean_dom}_fullchain.pem")
        candidates.append(le_dir / "live" / clean_dom / "fullchain.pem")
    candidates.append(xray_tls_dir / "fullchain.pem")
    for cand in candidates:
        try:
            if cand.is_file() and os.access(cand, os.R_OK):
                return cand
        except OSError:
            continue
    return None


def parse_cert_not_after(cert_path: Path) -> Optional[datetime]:
    not_after_raw: Optional[str] = None
    try:
        proc = subprocess.run(
            ["openssl", "x509", "-enddate", "-noout", "-in", str(cert_path)],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
        if proc.returncode == 0 and "=" in proc.stdout:
            not_after_raw = proc.stdout.split("=", 1)[1].strip()
    except Exception:
        not_after_raw = None
    if not not_after_raw:
        return None
    for fmt in ("%b %d %H:%M:%S %Y %Z", "%b  %d %H:%M:%S %Y %Z"):
        try:
            return datetime.strptime(not_after_raw, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def load_ssl_cert_info(domain: str, xray_config_path: Path) -> Optional[Dict[str, Any]]:
    """Return cached {expires_at, days_left} for the node TLS cert, or None."""
    cert_path = find_node_cert_path(domain, xray_config_path)
    if cert_path is None:
        return None
    try:
        mtime_ns = cert_path.stat().st_mtime_ns
    except OSError:
        return None

    cache_key = (str(cert_path), mtime_ns)
    now_mono = time.monotonic()
    exp_dt: Optional[datetime] = None
    with _ssl_cert_cache_lock:
        ttl = (
            _SSL_CERT_CACHE_TTL
            if _ssl_cert_cache["expires_dt"] is not None
            else _SSL_CERT_NEG_CACHE_TTL
        )
        if (
            _ssl_cert_cache["key"] == cache_key
            and (now_mono - float(_ssl_cert_cache["checked_at"])) < ttl
        ):
            exp_dt = _ssl_cert_cache["expires_dt"]
        else:
            exp_dt = parse_cert_not_after(cert_path)
            _ssl_cert_cache["key"] = cache_key
            _ssl_cert_cache["checked_at"] = now_mono
            _ssl_cert_cache["expires_dt"] = exp_dt

    if exp_dt is None:
        return None
    days_left = int((exp_dt - datetime.now(timezone.utc)).total_seconds() // 86400)
    return {
        "expires_at": exp_dt.isoformat(),
        "days_left": days_left,
    }
