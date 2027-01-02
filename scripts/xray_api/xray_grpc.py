import logging
import sys
import threading
import uuid as uuid_lib
from contextlib import suppress
from pathlib import Path
from typing import Dict, Optional

import grpc

GENERATED_DIR = Path(__file__).parent / "generated"
if str(GENERATED_DIR) not in sys.path:
    sys.path.insert(0, str(GENERATED_DIR))

try:
    from xray.common.serial import typed_message_pb2
    from xray.common.protocol import user_pb2
    from xray.proxy.vless import account_pb2
    from xray.app.proxyman.command import command_pb2 as proxyman_cmd
    from xray.app.proxyman.command import command_pb2_grpc as proxyman_grpc
    from xray.app.stats.command import command_pb2 as stats_cmd
    from xray.app.stats.command import command_pb2_grpc as stats_grpc

except ImportError:
    proxyman_cmd = None
    proxyman_grpc = None
    stats_cmd = None
    stats_grpc = None
    user_pb2 = None
    typed_message_pb2 = None
    account_pb2 = None

logger = logging.getLogger(__name__)


class XrayGrpcClient:
    """gRPC client to Xray core HandlerService and StatsService."""

    def __init__(self, host: str = "127.0.0.1", port: int = 10085, timeout: float = 5.0):
        self.host = host
        self.port = port
        self.target = f"{host}:{port}"
        self.timeout = timeout
        self._lock = threading.RLock()
        self._channel = None
        self._active_users: set[tuple[str, str]] = set()
        self._active_users_epoch: Optional[str] = None

    def clear_active_users(self) -> None:
        """Clear authoritative in-memory active users registry."""
        with self._lock:
            self._active_users.clear()

    def _get_channel(self) -> grpc.Channel:
        with self._lock:
            if self._channel is None:
                self._channel = grpc.insecure_channel(self.target)
            return self._channel

    get_channel = _get_channel

    def close(self) -> None:
        with self._lock:
            if self._channel is not None:
                with suppress(Exception):
                    self._channel.close()
                self._channel = None

    def is_healthy(self) -> bool:
        if stats_grpc is None or stats_cmd is None or proxyman_grpc is None or proxyman_cmd is None:
            return False
        with self._lock:
            try:
                channel = self._get_channel()
                # 1. Verify StatsService responsiveness
                stub = stats_grpc.StatsServiceStub(channel)
                stub.QueryStats(
                    stats_cmd.QueryStatsRequest(pattern="health_probe", reset=False),
                    timeout=min(self.timeout, 2.0),
                )
                return True
            except grpc.RpcError as exc:
                if exc.code() in (grpc.StatusCode.OK, grpc.StatusCode.NOT_FOUND):
                    return True
                logger.debug("gRPC health check RPC error: %s (%s)", exc.code(), exc.details())
                self.close()
                return False
            except Exception as exc:
                logger.debug("gRPC health check connection failed: %s", exc)
                self.close()
                return False

    def add_user(
        self, inbound_tag: str, user_id: str, flow: str = "", email: Optional[str] = None
    ) -> bool:
        if proxyman_cmd is None or proxyman_grpc is None:
            raise RuntimeError("Protobuf modules not loaded")

        eff_email = (email or user_id).strip()
        account = account_pb2.Account(id=user_id, flow=flow)
        account_typed = typed_message_pb2.TypedMessage(
            type="xray.proxy.vless.Account", value=account.SerializeToString()
        )
        user = user_pb2.User(level=0, email=eff_email, account=account_typed)
        add_user_op = proxyman_cmd.AddUserOperation(user=user)
        op_typed = typed_message_pb2.TypedMessage(
            type="xray.app.proxyman.command.AddUserOperation",
            value=add_user_op.SerializeToString(),
        )
        req = proxyman_cmd.AlterInboundRequest(tag=inbound_tag, operation=op_typed)

        with self._lock:
            channel = self._get_channel()
            stub = proxyman_grpc.HandlerServiceStub(channel)
            try:
                stub.AlterInbound(req, timeout=self.timeout)
                self._active_users.add((inbound_tag, eff_email))
                return True
            except grpc.RpcError as exc:
                details = (exc.details() or "").lower()
                if "already exists" in details or "duplicate" in details:
                    # Do not remove+re-add existing users: since Xray-core v26.12.22 (PR #7545),
                    # RemoveUser immediately cancels all active connections for that user.
                    self._active_users.add((inbound_tag, eff_email))
                    return True
                logger.error("AlterInbound AddUser failed: %s", exc)
                self.close()
                raise

    def remove_user(
        self, inbound_tag: str, user_id: str, email: Optional[str] = None
    ) -> bool:
        if proxyman_cmd is None or proxyman_grpc is None:
            raise RuntimeError("Protobuf modules not loaded")

        eff_email = (email or user_id).strip()
        remove_user_op = proxyman_cmd.RemoveUserOperation(email=eff_email)
        op_typed = typed_message_pb2.TypedMessage(
            type="xray.app.proxyman.command.RemoveUserOperation",
            value=remove_user_op.SerializeToString(),
        )
        req = proxyman_cmd.AlterInboundRequest(tag=inbound_tag, operation=op_typed)

        with self._lock:
            channel = self._get_channel()
            stub = proxyman_grpc.HandlerServiceStub(channel)
            try:
                stub.AlterInbound(req, timeout=self.timeout)
                self._active_users.discard((inbound_tag, eff_email))
                return True
            except grpc.RpcError as exc:
                details = (exc.details() or "").lower()
                if "not found" in details or "does not exist" in details:
                    self._active_users.discard((inbound_tag, eff_email))
                    return True
                logger.error("AlterInbound RemoveUser failed: %s", exc)
                self.close()
                raise

    def get_inbound_user_entries(
        self, inbound_tag: str, email: Optional[str] = None
    ) -> list[tuple[str, str]]:
        """Return (account_uuid_lower_or_empty, email) tuples from gRPC GetInboundUsers.

        Decodes xray.proxy.vless.Account.id so derived :std users (uuid5(device_uuid, lc))
        with email '<device_uuid>:<lc>:std' retain their real account UUID.
        """
        if proxyman_cmd is None or proxyman_grpc is None:
            raise RuntimeError("Protobuf modules not loaded")

        clean_email = (email or "").strip()
        req = proxyman_cmd.GetInboundUserRequest(tag=inbound_tag, email=clean_email)
        with self._lock:
            channel = self._get_channel()
            stub = proxyman_grpc.HandlerServiceStub(channel)
            try:
                resp = stub.GetInboundUsers(req, timeout=self.timeout)
                entries: list[tuple[str, str]] = []
                for u in resp.users:
                    u_email = (u.email or "").strip()
                    account_uuid = ""
                    if (
                        account_pb2 is not None
                        and u.account.type == "xray.proxy.vless.Account"
                        and u.account.value
                    ):
                        try:
                            raw_id = account_pb2.Account.FromString(u.account.value).id.strip()
                            if raw_id:
                                account_uuid = str(uuid_lib.UUID(raw_id)).lower()
                        except Exception:
                            account_uuid = ""
                    if not account_uuid and not u_email:
                        continue
                    entries.append((account_uuid, u_email))
                return entries
            except grpc.RpcError as exc:
                logger.error(
                    "GetInboundUsers(%s, email=%s) failed: %s",
                    inbound_tag,
                    "set" if clean_email else "all",
                    exc,
                )
                self.close()
                raise

    def get_inbound_users(self, inbound_tag: str, email: Optional[str] = None) -> set[str]:
        """Return set of user emails currently present in Xray memory via gRPC GetInboundUsers.

        When email is omitted/empty, fetches all users in the inbound in a single RPC.
        When email is provided, performs an O(1) lookup by email in Xray's MemoryValidator.
        """
        return {
            em
            for _uid, em in self.get_inbound_user_entries(inbound_tag, email=email)
            if em
        }

    def probe_user_presence(
        self, inbound_tag: str, user_id: str, email: Optional[str] = None
    ) -> bool:
        """Strictly non-destructive presence check against real Xray memory via GetInboundUsers."""
        eff_email = (email or user_id).strip()
        if not eff_email:
            return False
        eff_lower = eff_email.lower()
        return any(
            u_email.lower() == eff_lower
            for u_email in self.get_inbound_users(inbound_tag, email=eff_email)
        )

    def verify_user_absent(
        self, inbound_tag: str, user_id: str, email: Optional[str] = None
    ) -> bool:
        """Strictly non-destructive absence verification against real Xray memory via GetInboundUsers."""
        eff_email = (email or user_id).strip()
        if not eff_email:
            return True
        eff_lower = eff_email.lower()
        return all(
            u_email.lower() != eff_lower
            for u_email in self.get_inbound_users(inbound_tag, email=eff_email)
        )

    def ensure_user_state(
        self,
        inbound_tag: str,
        user_id: str,
        desired_state: str,
        flow: str = "",
        email: Optional[str] = None,
    ) -> bool:
        """Applies desired state (active/disabled) and ensures postcondition."""
        if desired_state == "active":
            return self.add_user(inbound_tag, user_id, flow=flow, email=email)
        return self.remove_user(inbound_tag, user_id, email=email)

    @staticmethod
    def _aggregate_query_stats(resp) -> Dict[str, Dict[str, int]]:
        result: Dict[str, Dict[str, int]] = {}
        for stat in resp.stat:
            parts = stat.name.split(">>>")
            if len(parts) != 4 or parts[0] != "user" or parts[2] != "traffic":
                continue
            email, direction = parts[1], parts[3]
            if direction not in ("uplink", "downlink") or not email:
                continue
            result.setdefault(email, {"uplink": 0, "downlink": 0})[direction] += int(stat.value)
        return result

    def get_users_stats(self, reset: bool = False) -> Dict[str, Dict[str, int]]:
        """Return traffic aggregated by email across all Xray inbounds via QueryStats."""
        if stats_cmd is None or stats_grpc is None:
            raise RuntimeError("Protobuf modules not loaded")

        with self._lock:
            channel = self._get_channel()
            stub = stats_grpc.StatsServiceStub(channel)
            try:
                resp = stub.QueryStats(
                    stats_cmd.QueryStatsRequest(pattern="user>>>", reset=reset),
                    timeout=self.timeout,
                )
                return self._aggregate_query_stats(resp)
            except grpc.RpcError as exc:
                logger.error("QueryStats(user>>>) failed: %s", exc)
                self.close()
                raise
