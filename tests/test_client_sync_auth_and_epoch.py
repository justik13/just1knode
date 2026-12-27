"""Unit tests for POST /v1/clients/sync fencing, X-API-Key rate limiting, EpochManager, and DurableIdempotencyStore."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import types
import uuid
from pathlib import Path
from typing import Any

import pytest

from _xray_api_loader import XRAY_API_DIR, load_xray_api_app


def _load_real_module(mod_name: str, file_name: str) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(mod_name, XRAY_API_DIR / file_name)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeGrpc:
    def __init__(self) -> None:
        self.present: dict[tuple[str, str], str] = {}
        self.calls: list[tuple[str, str, str]] = []

    def is_healthy(self) -> bool:
        return True

    def probe_user_presence(self, tag: str, client_uuid: str, email: str | None = None) -> bool:
        return (tag, client_uuid) in self.present

    def verify_user_absent(self, tag: str, client_uuid: str, email: str | None = None) -> bool:
        return (tag, client_uuid) not in self.present

    def ensure_user_state(
        self,
        tag: str,
        client_uuid: str,
        *,
        desired_state: str,
        flow: str = "",
        email: str | None = None,
    ) -> None:
        self.calls.append((tag, client_uuid, desired_state))
        if desired_state == "active":
            self.present[(tag, client_uuid)] = email or client_uuid
        else:
            self.present.pop((tag, client_uuid), None)


def _setup_sync_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, epoch: str = "epoch-1"):
    app = load_xray_api_app()
    clients_path = tmp_path / "clients.json"
    clients_path.write_text(json.dumps({"clients": {}}), encoding="utf-8")

    idem_mod = _load_real_module("xray_api_real_idem_for_sync", "idempotency_store.py")
    idem_store = idem_mod.DurableIdempotencyStore(tmp_path / "idempotency.db")

    store = app.ClientStore(clients_path)
    fake_grpc = _FakeGrpc()

    class _EpochStub:
        def __init__(self, ep: str | None) -> None:
            self.ep = ep
            self.after_ep = ep

        def get_current_running_epoch(self) -> str | None:
            return self.ep

        def load_state(self) -> dict[str, Any]:
            return {"node_epoch": self.ep} if self.ep else {}

    epoch_stub = _EpochStub(epoch)

    monkeypatch.setattr(app, "client_store", store)
    monkeypatch.setattr(app, "grpc_client", fake_grpc)
    monkeypatch.setattr(app, "epoch_manager", epoch_stub)
    monkeypatch.setattr(app, "completed_idempotent_ops", idem_store)
    monkeypatch.setattr(app, "get_node_state_metadata", lambda: {"role": "ru_hub"})
    monkeypatch.setattr(
        app,
        "get_target_inbounds",
        lambda service=None: (
            ["just1k-wl-inbound-tf"]
            if service == "white_internet"
            else ["just1k-vless-direct"]
        ),
    )
    monkeypatch.setattr(app, "get_inbound_flow", lambda tag: "xtls-rprx-vision" if "vless" in tag else "")
    monkeypatch.setattr(app, "sync_active_users_with_epoch", lambda _ep: None)

    return app, store, fake_grpc, epoch_stub


def test_sync_client_epoch_fencing_version_fencing_and_idempotency(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asyncio.run(_exercise_sync_client(monkeypatch, tmp_path))


async def _exercise_sync_client(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app, store, fake_grpc, epoch_stub = _setup_sync_env(monkeypatch, tmp_path, epoch="ep-live-1")
    uid = str(uuid.uuid4())

    # 1. Pre-mutation epoch mismatch -> 412
    req_bad_ep = app.ClientSyncRequest(
        client_id=uid,
        desired_state="active",
        version=1,
        service="vless",
        expected_node_epoch="ep-stale",
    )
    with pytest.raises(app.HTTPException) as exc_ep:
        await app.sync_client(req_bad_ep, True)
    assert exc_ep.value.status_code == 412
    assert fake_grpc.calls == []

    # 2. Valid sync with idempotency_key -> applied + durable idempotent cache hit
    req_ok = app.ClientSyncRequest(
        client_id=uid,
        desired_state="active",
        version=5,
        service="vless",
        expected_node_epoch="ep-live-1",
        idempotency_key="sync-k1",
        email=f"{uid}:std",
    )
    res1 = await app.sync_client(req_ok, True)
    assert res1["result"] == "applied"
    assert res1["verified_epoch"] == "ep-live-1"
    assert res1["all_inbounds_verified"] is True
    assert len(fake_grpc.calls) == 1

    # Duplicate idempotency key returns cached response without re-invoking gRPC
    res1_dup = await app.sync_client(req_ok, True)
    assert res1_dup["idempotent"] is True
    assert res1_dup["verified_epoch"] == "ep-live-1"
    assert len(fake_grpc.calls) == 1

    # Same idempotency key with different desired_state -> 409 Conflict
    req_conflict = app.ClientSyncRequest(
        client_id=uid,
        desired_state="disabled",
        version=6,
        service="vless",
        idempotency_key="sync-k1",
    )
    with pytest.raises(app.HTTPException) as exc_conf:
        await app.sync_client(req_conflict, True)
    assert exc_conf.value.status_code == 409

    # 3. Disable v6 -> tombstone, then stale v5 active is fenced with already_newer
    res_dis = await app.sync_client(
        app.ClientSyncRequest(
            client_id=uid,
            desired_state="disabled",
            version=6,
            service="vless",
            expected_node_epoch="ep-live-1",
        ),
        True,
    )
    assert res_dis["result"] == "applied"
    assert res_dis["state"] == "disabled"

    res_stale = await app.sync_client(
        app.ClientSyncRequest(
            client_id=uid,
            desired_state="active",
            version=5,
            service="vless",
            expected_node_epoch="ep-live-1",
        ),
        True,
    )
    assert res_stale["result"] == "already_newer"
    assert res_stale["fenced"] is True
    assert res_stale["state"] == "disabled"

    # 4. Separate service (white_internet) stays independent of vless disabled state
    res_wi = await app.sync_client(
        app.ClientSyncRequest(
            client_id=uid,
            desired_state="active",
            version=1,
            service="white_internet",
            expected_node_epoch="ep-live-1",
        ),
        True,
    )
    assert res_wi["result"] == "applied"
    persisted = store.load_client_entries()
    assert persisted[uid]["service_states"]["vless"]["is_active"] is False
    assert persisted[uid]["service_states"]["white_internet"]["is_active"] is True

    # 5. Post-mutation epoch drift -> 412 and client_store not advanced
    calls_before = len(fake_grpc.calls)
    orig_ensure = fake_grpc.ensure_user_state

    def _drift_on_ensure(*args, **kwargs):
        orig_ensure(*args, **kwargs)
        epoch_stub.ep = "ep-live-2"

    monkeypatch.setattr(fake_grpc, "ensure_user_state", _drift_on_ensure)
    with pytest.raises(app.HTTPException) as exc_drift:
        await app.sync_client(
            app.ClientSyncRequest(
                client_id=uid,
                desired_state="active",
                version=7,
                service="vless",
                expected_node_epoch="ep-live-1",
            ),
            True,
        )
    assert exc_drift.value.status_code == 412
    assert len(fake_grpc.calls) == calls_before + 1
    assert store.load_client_entries()[uid]["service_states"]["vless"]["is_active"] is False


def test_verify_api_key_and_auth_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    app = load_xray_api_app()
    monkeypatch.setenv("XRAY_API_KEY", "super-secret-node-key")

    class _Req:
        def __init__(self, host: str) -> None:
            self.client = types.SimpleNamespace(host=host)

    test_ip = "203.0.113.77"
    try:
        with app._failed_auth_lock:
            app._failed_auth_attempts.pop(test_ip, None)
            app._failed_auth_blocked_until.pop(test_ip, None)

        assert app.verify_api_key(_Req(test_ip), x_api_key="super-secret-node-key") is True

        for _ in range(app._FAILED_AUTH_MAX_ATTEMPTS):
            with pytest.raises(app.HTTPException) as exc_401:
                app.verify_api_key(_Req(test_ip), x_api_key="wrong-key")
            assert exc_401.value.status_code == 401

        # Next attempt even with valid key is rate-limited with 429 + Retry-After
        with pytest.raises(app.HTTPException) as exc_429:
            app.verify_api_key(_Req(test_ip), x_api_key="super-secret-node-key")
        assert exc_429.value.status_code == 429
        assert "Retry-After" in (exc_429.value.headers or {})
    finally:
        with app._failed_auth_lock:
            app._failed_auth_attempts.pop(test_ip, None)
            app._failed_auth_blocked_until.pop(test_ip, None)


def test_real_epoch_manager_and_durable_idempotency_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    em_mod = _load_real_module("xray_api_real_epoch_manager", "epoch_manager.py")
    idem_mod = _load_real_module("xray_api_real_idempotency_store", "idempotency_store.py")

    em = em_mod.EpochManager(
        file_path=str(tmp_path / "epoch.json"),
        lock_path=str(tmp_path / "epoch.lock"),
    )

    proc_state: dict[str, Any] = {"pid": 1001, "starttime": 500, "boot": "boot-a"}
    monkeypatch.setattr(em, "get_system_boot_id", lambda: proc_state["boot"])
    monkeypatch.setattr(em, "get_xray_process_info", lambda: (proc_state["pid"], proc_state["starttime"]))

    ep1 = em.get_current_running_epoch()
    assert ep1 is not None and ep1.startswith("epoch_")
    assert em.get_current_running_epoch() == ep1  # stable across calls with same pid/starttime/boot

    # Simulated Xray restart (new pid & starttime) generates a fresh epoch and persists it
    proc_state.update({"pid": 1002, "starttime": 900})
    ep2 = em.get_current_running_epoch()
    assert ep2 is not None and ep2 != ep1
    assert em.load_state()["xray_pid"] == 1002

    # Process stopped -> fail-closed None
    proc_state.update({"pid": None, "starttime": None})
    assert em.get_current_running_epoch() is None

    # DurableIdempotencyStore persists across re-instantiation
    db_path = tmp_path / "idem.db"
    store1 = idem_mod.DurableIdempotencyStore(db_path)
    uid = str(uuid.uuid4())
    store1["op-1"] = {"client_id": uid, "state": "active", "verified_epoch": ep2}

    store2 = idem_mod.DurableIdempotencyStore(db_path)
    assert "op-1" in store2
    assert store2["op-1"]["verified_epoch"] == ep2
    assert store2.pop("op-1")["client_id"] == uid
    assert "op-1" not in store2


def test_client_sync_request_real_pydantic_validation() -> None:
    schemas_mod = _load_real_module("xray_api_real_schemas_for_sync", "schemas.py")
    cls = schemas_mod.ClientSyncRequest

    raw_uid = str(uuid.uuid4()).upper()
    valid = cls(uuid=raw_uid, is_active=False, service="white_internet", email="user@example.test")
    assert valid.client_id == raw_uid.lower()
    assert valid.desired_state == "disabled"
    assert valid.service == "white_internet"

    with pytest.raises(ValueError, match="Invalid UUID"):
        cls(client_id="not-a-uuid", desired_state="active")

    with pytest.raises(ValueError, match=">>>"):
        cls(client_id=raw_uid, email="bad>>>email")

    with pytest.raises(ValueError, match="Invalid service"):
        cls(client_id=raw_uid, service="wireguard")


def test_xray_grpc_add_user_already_exists_does_not_remove_vision_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    grpc = pytest.importorskip("grpc")
    grpc_mod = _load_real_module("xray_api_real_grpc_under_test", "xray_grpc.py")
    assert grpc_mod.proxyman_cmd is not None and grpc_mod.proxyman_grpc is not None

    uid = str(uuid.uuid4())
    email = f"{uid}:de:std"
    ops: list[str] = []
    removed: list[tuple[str, str, str | None]] = []

    class _AlreadyExistsRpcError(grpc.RpcError):
        def details(self) -> str:
            return f"User {email} already exists."

    class _FakeHandlerStub:
        def __init__(self, _channel: Any) -> None:
            pass

        def AlterInbound(self, req: Any, timeout: float | None = None) -> None:
            ops.append(req.operation.type)
            raise _AlreadyExistsRpcError()

    monkeypatch.setattr(grpc_mod.proxyman_grpc, "HandlerServiceStub", _FakeHandlerStub)
    client = grpc_mod.XrayGrpcClient()
    monkeypatch.setattr(client, "_get_channel", lambda: object())
    monkeypatch.setattr(
        client,
        "remove_user",
        lambda tag, user_id, email=None: removed.append((tag, user_id, email)) or True,
    )

    ok = client.add_user("just1k-vless-direct", uid, flow="xtls-rprx-vision", email=email)
    assert ok is True
    assert removed == []
    assert ops == ["xray.app.proxyman.command.AddUserOperation"]
    assert ("just1k-vless-direct", email) in client._active_users
