"""Safe bounded JSON dictionary loader without following symlinks."""

from __future__ import annotations

import json
import os
import stat
from typing import Any

MAX_JSON_BYTES = 2 * 1024 * 1024


def load_safe_json_dict(path: str, max_bytes: int = MAX_JSON_BYTES) -> dict[str, Any]:
    """Read a regular JSON file (no symlink follow, bounded size) and return a dict."""
    if not path or max_bytes <= 0:
        return {}
    fd = -1
    try:
        flags = (
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
        )
        fd = os.open(path, flags)
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
            return {}
        buf = bytearray()
        while True:
            chunk = os.read(fd, min(65536, max_bytes + 1 - len(buf)))
            if not chunk:
                break
            buf.extend(chunk)
            if len(buf) > max_bytes:
                return {}
        data = json.loads(buf.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
