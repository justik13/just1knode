"""Lightweight Linux host telemetry collectors (CPU, RAM, disk, network) for xray-api."""

from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from typing import Any, Dict, Optional

logger = logging.getLogger("xray_api")

_cpu_stat_lock = threading.Lock()
_last_cpu_sample: Optional[tuple[int, int, int]] = None
_last_cpu_percent: Optional[float] = None
_last_cpu_steal_percent: Optional[float] = None


def get_boot_time_epoch() -> Optional[float]:
    """Return Linux system boot time as Unix epoch from /proc/stat, or None."""
    try:
        with open("/proc/stat", "r", encoding="ascii", errors="replace") as f:
            for line in f:
                if line.startswith("btime "):
                    parts = line.split()
                    if len(parts) >= 2:
                        return float(parts[1])
    except Exception:
        pass
    return None


def get_host_net_bytes() -> tuple[int, int]:
    """Reads cumulative host interface traffic (tx, rx) excluding loopback and virtual interfaces."""
    tx_raw = 0
    rx_raw = 0
    proc_net = "/proc/net/dev"
    if os.path.exists(proc_net):
        try:
            with open(proc_net, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    if ":" not in line:
                        continue
                    name, stats = line.split(":", 1)
                    name = name.strip()
                    if name == "lo" or name.startswith(("docker", "veth", "br-", "tun", "tap")):
                        continue
                    cols = stats.split()
                    if len(cols) >= 9:
                        rx_raw += int(cols[0])
                        tx_raw += int(cols[8])
        except Exception:
            pass
    return tx_raw, rx_raw


def read_proc_cpu_times() -> Optional[tuple[int, int, int]]:
    """Read aggregate (idle_ticks, total_ticks, steal_ticks) from Linux /proc/stat."""
    try:
        with open("/proc/stat", "r", encoding="ascii", errors="replace") as f:
            first_line = f.readline()
    except OSError:
        return None
    if not first_line.startswith("cpu "):
        return None
    parts = first_line.split()
    if len(parts) < 5:
        return None
    try:
        # Exclude guest/guest_nice (indices 9+) because Linux already folds them into user/nice.
        vals = [int(x) for x in parts[1:9]]
    except ValueError:
        return None
    idle_ticks = vals[3] + (vals[4] if len(vals) > 4 else 0)
    steal_ticks = vals[7] if len(vals) > 7 else 0
    total_ticks = sum(vals)
    return idle_ticks, total_ticks, steal_ticks


def measure_real_cpu_percent() -> Optional[tuple[float, float]]:
    """Compute host (cpu_percent, cpu_steal_pct) from consecutive /proc/stat samples."""
    global _last_cpu_sample, _last_cpu_percent, _last_cpu_steal_percent

    sample = read_proc_cpu_times()
    if sample is None:
        return None

    with _cpu_stat_lock:
        prev = _last_cpu_sample
        prev_pct = _last_cpu_percent
        prev_steal = _last_cpu_steal_percent
        if prev is not None:
            idle_delta = sample[0] - prev[0]
            total_delta = sample[1] - prev[1]
            steal_delta = max(0, sample[2] - prev[2])
            if total_delta <= 0:
                if total_delta < 0:
                    _last_cpu_sample = sample
                if prev_pct is not None:
                    return prev_pct, (prev_steal if prev_steal is not None else 0.0)
                return None
            pct = round(max(0.0, min(100.0, (1.0 - (idle_delta / total_delta)) * 100.0)), 1)
            steal_pct = round(max(0.0, min(100.0, (steal_delta / total_delta) * 100.0)), 1)
            _last_cpu_sample = sample
            _last_cpu_percent = pct
            _last_cpu_steal_percent = steal_pct
            return pct, steal_pct

    # First check since process startup: take a short 50ms delta outside the lock.
    time.sleep(0.05)
    sample2 = read_proc_cpu_times()
    if sample2 is None:
        return None

    with _cpu_stat_lock:
        base = _last_cpu_sample if _last_cpu_sample is not None else sample
        idle_delta = sample2[0] - base[0]
        total_delta = sample2[1] - base[1]
        steal_delta = max(0, sample2[2] - base[2])
        _last_cpu_sample = sample2
        if total_delta <= 0:
            if _last_cpu_percent is None:
                _last_cpu_percent = 0.0
            if _last_cpu_steal_percent is None:
                _last_cpu_steal_percent = 0.0
            return _last_cpu_percent, _last_cpu_steal_percent
        pct = round(max(0.0, min(100.0, (1.0 - (idle_delta / total_delta)) * 100.0)), 1)
        steal_pct = round(max(0.0, min(100.0, (steal_delta / total_delta) * 100.0)), 1)
        _last_cpu_percent = pct
        _last_cpu_steal_percent = steal_pct
        return pct, steal_pct


def get_disk_usage_info(path: str = "/") -> Dict[str, Any]:
    try:
        total, used, free = shutil.disk_usage(path)
        return {
            "total_bytes": total,
            "used_bytes": used,
            "free_bytes": free,
            "used_percent": round((used / total) * 100, 1) if total > 0 else 0.0,
        }
    except Exception as e:
        logger.debug("Failed to read disk usage: %s", e)
        return {}


def get_system_load_info(disk_usage_info: Dict[str, Any] | None = None) -> Dict[str, Any]:
    """Lightweight host load telemetry (CPU, RAM, Disk) with zero external dependencies."""
    load_1m = 0.0
    cpu_cores = os.cpu_count() or 1
    try:
        if hasattr(os, "getloadavg"):
            load_1m = round(float(os.getloadavg()[0]), 2)
        elif os.path.exists("/proc/loadavg"):
            with open("/proc/loadavg", "r", encoding="ascii", errors="replace") as f:
                load_1m = round(float(f.read().split()[0]), 2)
    except Exception:
        load_1m = 0.0

    real_cpu = measure_real_cpu_percent()
    cpu_steal_pct = 0.0
    if real_cpu is not None:
        cpu_percent, cpu_steal_pct = real_cpu
    else:
        cpu_percent = round(min(100.0, max(0.0, (load_1m / cpu_cores) * 100.0)), 1)

    ram_used_percent = 0.0
    try:
        proc_mem = "/proc/meminfo"
        if os.path.exists(proc_mem):
            mem: Dict[str, int] = {}
            with open(proc_mem, "r", encoding="ascii", errors="replace") as f:
                for line in f:
                    if ":" in line:
                        k, v = line.split(":", 1)
                        parts = v.strip().split()
                        if parts:
                            mem[k.strip()] = int(parts[0])
            total_kb = mem.get("MemTotal", 0)
            avail_kb = mem.get("MemAvailable", 0)
            if total_kb > 0:
                ram_used_percent = round(
                    max(0.0, min(100.0, ((total_kb - avail_kb) / total_kb) * 100.0)), 1
                )
    except Exception:
        ram_used_percent = 0.0

    disk_pct = 0.0
    if isinstance(disk_usage_info, dict):
        try:
            disk_pct = float(disk_usage_info.get("used_percent") or 0.0)
        except (ValueError, TypeError):
            disk_pct = 0.0
    else:
        try:
            total, used, _ = shutil.disk_usage("/")
            disk_pct = round((used / total) * 100, 1) if total > 0 else 0.0
        except Exception:
            disk_pct = 0.0

    inodes_pct = 0.0
    if hasattr(os, "statvfs"):
        try:
            stv = os.statvfs("/")
            if stv.f_files > 0:
                inodes_pct = round(((stv.f_files - stv.f_ffree) / stv.f_files) * 100.0, 1)
        except Exception:
            inodes_pct = 0.0

    return {
        "cpu_percent": cpu_percent,
        "cpu_steal_pct": cpu_steal_pct,
        "ram_percent": ram_used_percent,
        "disk_percent": disk_pct,
        "disk_inodes_pct": inodes_pct,
        "load_1m": load_1m,
        "cpu_cores": cpu_cores,
    }
