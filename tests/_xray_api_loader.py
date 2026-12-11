"""Shared loader for importing scripts/xray_api/app.py in stdlib-only test environments."""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from typing import Any

XRAY_API_DIR = Path(__file__).resolve().parents[1] / "scripts" / "xray_api"


def _ensure_stub_modules() -> None:
    if "fcntl" not in sys.modules:
        try:
            import fcntl  # noqa: F401
        except ImportError:
            fcntl_stub = types.ModuleType("fcntl")
            fcntl_stub.LOCK_EX = 2  # type: ignore[attr-defined]
            fcntl_stub.LOCK_SH = 1  # type: ignore[attr-defined]
            fcntl_stub.LOCK_UN = 8  # type: ignore[attr-defined]
            fcntl_stub.flock = lambda *_a, **_kw: None  # type: ignore[attr-defined]
            sys.modules["fcntl"] = fcntl_stub

    if "fastapi" not in sys.modules:
        fastapi_stub = types.ModuleType("fastapi")

        class HTTPException(Exception):
            def __init__(self, status_code: int, detail: Any = None, headers: Any = None):
                super().__init__(str(detail))
                self.status_code = status_code
                self.detail = detail
                self.headers = headers

        class FastAPI:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                pass

            def _route(self, *_a: Any, **_kw: Any):
                def _dec(fn):
                    return fn

                return _dec

            get = post = put = delete = patch = middleware = _route

        class _Status:
            HTTP_200_OK = 200
            HTTP_400_BAD_REQUEST = 400
            HTTP_401_UNAUTHORIZED = 401
            HTTP_403_FORBIDDEN = 403
            HTTP_404_NOT_FOUND = 404
            HTTP_409_CONFLICT = 409
            HTTP_412_PRECONDITION_FAILED = 412
            HTTP_422_UNPROCESSABLE_ENTITY = 422
            HTTP_429_TOO_MANY_REQUESTS = 429
            HTTP_500_INTERNAL_SERVER_ERROR = 500
            HTTP_502_BAD_GATEWAY = 502
            HTTP_503_SERVICE_UNAVAILABLE = 503

        fastapi_stub.Depends = lambda fn=None: fn  # type: ignore[attr-defined]
        fastapi_stub.FastAPI = FastAPI  # type: ignore[attr-defined]
        fastapi_stub.Header = lambda default=None, **_kw: default  # type: ignore[attr-defined]
        fastapi_stub.HTTPException = HTTPException  # type: ignore[attr-defined]
        fastapi_stub.Request = object  # type: ignore[attr-defined]
        fastapi_stub.Response = object  # type: ignore[attr-defined]
        fastapi_stub.status = _Status  # type: ignore[attr-defined]
        sys.modules["fastapi"] = fastapi_stub

    if "schemas" not in sys.modules:
        schemas_stub = types.ModuleType("schemas")

        class _Base:
            def __init__(self, **kwargs: Any) -> None:
                for k, v in kwargs.items():
                    setattr(self, k, v)

            def model_dump(self, exclude_none: bool = False) -> dict[str, Any]:
                data = dict(self.__dict__)
                if exclude_none:
                    return {k: v for k, v in data.items() if v is not None}
                return data

        class ClientSyncRequest(_Base):
            def __init__(self, **kwargs: Any) -> None:
                defaults = {
                    "client_id": None,
                    "uuid": "",
                    "desired_state": None,
                    "is_active": None,
                    "version": None,
                    "email": None,
                    "service": None,
                    "expected_node_epoch": None,
                    "idempotency_key": None,
                }
                defaults.update(kwargs)
                if not defaults["client_id"] and defaults["uuid"]:
                    defaults["client_id"] = defaults["uuid"]
                elif not defaults["uuid"] and defaults["client_id"]:
                    defaults["uuid"] = defaults["client_id"]
                super().__init__(**defaults)

        class ClientBatchSyncRequest(_Base):
            def __init__(self, clients: list[Any] | None = None) -> None:
                super().__init__(clients=clients or [])

        class InventoryRequest(_Base):
            pass

        class NodeLinksUpdateRequest(_Base):
            pass

        schemas_stub.ClientBatchSyncRequest = ClientBatchSyncRequest  # type: ignore[attr-defined]
        schemas_stub.ClientSyncRequest = ClientSyncRequest  # type: ignore[attr-defined]
        schemas_stub.InventoryRequest = InventoryRequest  # type: ignore[attr-defined]
        schemas_stub.NodeLinksUpdateRequest = NodeLinksUpdateRequest  # type: ignore[attr-defined]
        sys.modules["schemas"] = schemas_stub

    if "xray_grpc" not in sys.modules:
        grpc_stub = types.ModuleType("xray_grpc")

        class XrayGrpcClient:
            def __init__(self, *_a: Any, **_kw: Any) -> None:
                pass

            def is_healthy(self) -> bool:
                return True

        grpc_stub.XrayGrpcClient = XrayGrpcClient  # type: ignore[attr-defined]
        sys.modules["xray_grpc"] = grpc_stub

    if "epoch_manager" not in sys.modules:
        em_stub = types.ModuleType("epoch_manager")

        class EpochManager:
            def __init__(self, *_a: Any, **_kw: Any) -> None:
                pass

            def get_current_running_epoch(self) -> str:
                return "test-epoch-1"

            def load_state(self) -> dict[str, Any]:
                return {"node_epoch": "test-epoch-1"}

            def get_process_and_epoch(self):
                return (1234, 1, "boot-1", "test-epoch-1")

        em_stub.EpochManager = EpochManager  # type: ignore[attr-defined]
        sys.modules["epoch_manager"] = em_stub

    if "idempotency_store" not in sys.modules:
        idem_stub = types.ModuleType("idempotency_store")

        class DurableIdempotencyStore(dict):
            def __init__(self, *_a: Any, **_kw: Any) -> None:
                super().__init__()

        idem_stub.DurableIdempotencyStore = DurableIdempotencyStore  # type: ignore[attr-defined]
        idem_stub._resolve_idempotency_db_path = lambda *_a, **_kw: Path("/tmp/test-idem.db")  # type: ignore[attr-defined]
        sys.modules["idempotency_store"] = idem_stub


def load_xray_api_app() -> types.ModuleType:
    """Import scripts/xray_api/app.py cleanly using worktree client_store."""
    _ensure_stub_modules()
    api_dir_str = str(XRAY_API_DIR)
    if api_dir_str not in sys.path:
        sys.path.insert(0, api_dir_str)

    if "xray_api_app_under_test" in sys.modules:
        return sys.modules["xray_api_app_under_test"]

    spec = importlib.util.spec_from_file_location(
        "xray_api_app_under_test",
        XRAY_API_DIR / "app.py",
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["xray_api_app_under_test"] = mod
    spec.loader.exec_module(mod)
    return mod
