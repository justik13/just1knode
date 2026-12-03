"""Unit tests for service-scoped batch-sync persistence in scripts/xray_api/app.py."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from tests._xray_api_loader import load_xray_api_app


class _FakeGrpcClient:
    def __init__(self) -> None:
        self.present: dict[tuple[str, str], str] = {}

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
        if desired_state == "active":
            self.present[(tag, client_uuid)] = email or client_uuid
        else:
            self.present.pop((tag, client_uuid), None)


def _setup_app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, initial_clients: dict[str, Any]):
    app = load_xray_api_app()
    clients_path = tmp_path / "clients.json"
    clients_path.write_text(json.dumps({"clients": initial_clients}), encoding="utf-8")

    store = app.ClientStore(clients_path)
    fake_grpc = _FakeGrpcClient()

    monkeypatch.setattr(app, "client_store", store)
    monkeypatch.setattr(app, "grpc_client", fake_grpc)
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

    class _FakeEpoch:
        def get_current_running_epoch(self) -> str:
            return "epoch-1"

        def load_state(self) -> dict[str, Any]:
            return {"node_epoch": "epoch-1"}

    monkeypatch.setattr(app, "epoch_manager", _FakeEpoch())
    return app, store, fake_grpc


def test_batch_sync_persists_vless_v9_when_white_internet_v10_exists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    uid = str(uuid.uuid4())
    initial = {
        uid: {
            "is_active": True,
            "version": 10,
            "tombstone": False,
            "service": "white_internet",
            "services": ["white_internet"],
            "service_states": {
                "white_internet": {
                    "is_active": True,
                    "version": 10,
                    "tombstone": False,
                    "email": f"{uid}:wi",
                }
            },
            "service_emails": {"white_internet": f"{uid}:wi"},
            "email": f"{uid}:wi",
        }
    }
    app, store, _ = _setup_app(monkeypatch, tmp_path, initial)

    req = app.ClientBatchSyncRequest(
        clients=[
            app.ClientSyncRequest(
                uuid=uid,
                desired_state="active",
                version=9,
                service="vless",
                email=f"{uid}:std",
            )
        ]
    )
    res = app._batch_sync_clients_sync(req)

    assert res["status"] == "ok"
    assert res["succeeded"] == [uid]
    assert res["failed"] == {}

    persisted = store.load_client_entries()
    assert uid in persisted
    svc_states = persisted[uid]["service_states"]
    assert svc_states["vless"]["is_active"] is True
    assert svc_states["vless"]["version"] == 9
    assert svc_states["vless"]["tombstone"] is False
    assert svc_states["white_internet"]["is_active"] is True
    assert svc_states["white_internet"]["version"] == 10
    assert set(persisted[uid]["services"]) == {"vless", "white_internet"}


def test_batch_sync_white_internet_tombstone_does_not_block_vless(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    uid = str(uuid.uuid4())
    initial = {
        uid: {
            "is_active": False,
            "version": 12,
            "tombstone": True,
            "service": "white_internet",
            "services": [],
            "service_states": {
                "white_internet": {
                    "is_active": False,
                    "version": 12,
                    "tombstone": True,
                    "email": f"{uid}:wi",
                }
            },
            "service_emails": {"white_internet": f"{uid}:wi"},
            "email": f"{uid}:wi",
        }
    }
    app, store, _ = _setup_app(monkeypatch, tmp_path, initial)

    req = app.ClientBatchSyncRequest(
        clients=[
            app.ClientSyncRequest(
                uuid=uid,
                desired_state="active",
                version=5,
                service="vless",
                email=f"{uid}:std",
            )
        ]
    )
    res = app._batch_sync_clients_sync(req)

    assert res["status"] == "ok"
    assert res["succeeded"] == [uid]
    assert res["failed"] == {}

    persisted = store.load_client_entries()
    svc_states = persisted[uid]["service_states"]
    assert svc_states["vless"]["is_active"] is True
    assert svc_states["vless"]["version"] == 5
    assert svc_states["vless"]["tombstone"] is False
    assert svc_states["white_internet"]["tombstone"] is True


def test_batch_sync_legacy_entry_without_service_states_preserves_monotonic_fencing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    uid = str(uuid.uuid4())
    initial = {
        uid: {
            "is_active": True,
            "version": 10,
            "tombstone": False,
            "email": f"{uid}:std",
        }
    }
    app, store, fake_grpc = _setup_app(monkeypatch, tmp_path, initial)
    fake_grpc.present[("just1k-vless-direct", uid)] = f"{uid}:std"

    # 1) Stale version (9 < 10) on legacy entry must not downgrade disk entry.
    stale_req = app.ClientBatchSyncRequest(
        clients=[
            app.ClientSyncRequest(
                uuid=uid,
                desired_state="active",
                version=9,
                service="vless",
                email=f"{uid}:std",
            )
        ]
    )
    res = app._batch_sync_clients_sync(stale_req)
    assert res["status"] == "ok"
    persisted = store.load_client_entries()
    assert persisted[uid]["version"] == 10

    # 2) Concurrent disk bump to legacy v15 during final persist lock must fence v11 write.
    orig_load = store.load_client_entries
    call_count = {"n": 0}

    def _bumped_load() -> dict[str, Any]:
        call_count["n"] += 1
        data = orig_load()
        if call_count["n"] >= 2:
            data[uid] = {
                "is_active": False,
                "version": 15,
                "tombstone": False,
                "email": f"{uid}:std",
            }
        return data

    monkeypatch.setattr(store, "load_client_entries", _bumped_load)
    req_v11 = app.ClientBatchSyncRequest(
        clients=[
            app.ClientSyncRequest(
                uuid=uid,
                desired_state="active",
                version=11,
                service="vless",
                email=f"{uid}:std",
            )
        ]
    )
    app._batch_sync_clients_sync(req_v11)

    monkeypatch.setattr(store, "load_client_entries", orig_load)
    persisted_after = store.load_client_entries()
    assert persisted_after[uid]["version"] == 15
    assert persisted_after[uid]["is_active"] is False
