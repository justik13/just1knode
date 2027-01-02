import re
import uuid as uuid_lib
from typing import Any, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from validators import (
    validate_fqdn_strict as _validate_fqdn_strict,
    validate_ipv4_strict as _validate_ipv4_strict,
    validate_route_user_strict as _validate_route_user_strict,
    validate_secret_path_strict,
    validate_uuid_strict as _validate_uuid_strict,
)


class ClientSyncRequest(BaseModel):
    client_id: Optional[str] = Field(None, description="Client UUID")
    uuid: Optional[str] = Field(None, description="Client UUID alias")
    desired_state: Optional[str] = Field(None, description="Target state: 'active' or 'disabled'")
    is_active: Optional[bool] = Field(None, description="Target state boolean alias")
    state: Optional[str] = Field(None, description="Target state alias")
    version: Optional[int] = Field(None, description="Monotonic desired version")
    email: Optional[str] = Field(None, description="Optional client email/identifier")
    expected_node_epoch: Optional[str] = Field(None, description="Optional node epoch fencing")
    idempotency_key: Optional[str] = Field(
        None,
        max_length=256,
        description="Deprecated no-op field kept for rolling compatibility",
    )
    service: Optional[Literal["vless", "white_internet", "wl"]] = Field(
        None, description="Optional service filter: 'vless' or 'white_internet'"
    )

    @field_validator("email")
    @classmethod
    def validate_email_safety(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        cleaned = v.strip()
        if not cleaned:
            return None
        if ">>>" in cleaned:
            raise ValueError("Email must not contain '>>>' delimiter sequence")
        if cleaned.lower().endswith(":revbridge"):
            raise ValueError("Email must not use reserved ':revbridge' suffix")
        if any(c.isspace() or ord(c) < 32 or ord(c) > 126 for c in cleaned):
            raise ValueError("Email contains invalid whitespace or non-printable ASCII characters")
        if len(cleaned) > 254:
            raise ValueError("Email exceeds maximum allowed length of 254 characters")
        return cleaned

    @model_validator(mode="before")
    @classmethod
    def resolve_fields(cls, values: Any) -> Any:
        if isinstance(values, dict):
            cid = values.get("client_id") or values.get("uuid")
            if not cid:
                raise ValueError("client_id or uuid is required")
            try:
                parsed_uuid = uuid_lib.UUID(str(cid).strip())
                values["client_id"] = str(parsed_uuid).lower()
            except ValueError:
                raise ValueError(f"Invalid UUID format: {cid}") from None

            state = values.get("desired_state") or values.get("state")
            is_act = values.get("is_active")
            if state is not None:
                s = str(state).strip().lower()
                if s not in ("active", "disabled"):
                    raise ValueError("desired_state must be 'active' or 'disabled'")
                values["desired_state"] = s
                values["state"] = s
            elif is_act is not None:
                if not isinstance(is_act, bool):
                    raise ValueError("is_active must be a boolean")
                resolved = "active" if is_act else "disabled"
                values["desired_state"] = resolved
                values["state"] = resolved
            else:
                values["desired_state"] = "active"
                values["state"] = "active"

            srv = values.get("service")
            if srv is not None:
                s_str = str(srv).strip().lower()
                if s_str not in ("vless", "white_internet", "wl"):
                    raise ValueError(f"Invalid service '{srv}'. Must be 'vless' or 'white_internet'")
                values["service"] = s_str
        return values


class InventoryRequest(BaseModel):
    client_ids: Optional[List[str]] = Field(
        None, max_length=1000, description="Optional list of client UUIDs to probe"
    )
    service: Optional[Literal["vless", "white_internet", "wl"]] = Field(
        None, description="Optional service filter: 'vless' or 'white_internet'"
    )



class BridgeSpec(BaseModel):
    id: Optional[str] = Field(default=None, max_length=64)
    tag: Optional[str] = Field(default=None, max_length=64)
    code: str = Field(..., min_length=1, max_length=48, pattern=r"^[a-zA-Z0-9_-]+$")
    location_code: Optional[str] = None
    name: Optional[str] = None
    ip: str
    port: int = Field(default=443, ge=1, le=65535)
    sni: str
    uuid: str
    is_default: bool = False
    route_user: Optional[str] = Field(default=None, max_length=128)
    transport: Optional[Literal["vision", "xhttp"]] = None
    xhttp_path: Optional[str] = Field(default=None, max_length=128)
    fp: Optional[Literal["hellochrome_155", "chrome", "firefox"]] = None
    direction: Optional[Literal["forward", "reverse"]] = None

    @model_validator(mode="after")
    def validate_bridge(self) -> "BridgeSpec":
        self.ip = _validate_ipv4_strict(self.ip)
        self.sni = _validate_fqdn_strict(self.sni)
        self.uuid = _validate_uuid_strict(self.uuid)
        self.code = self.code.strip().lower()
        if self.route_user is not None:
            self.route_user = _validate_route_user_strict(self.route_user) if self.route_user.strip() else None
        if self.location_code is not None:
            self.location_code = self.location_code.strip().lower() or None
        if self.xhttp_path is not None:
            cleaned_xp = self.xhttp_path.strip()
            if not cleaned_xp:
                self.xhttp_path = None
            else:
                self.xhttp_path = validate_secret_path_strict(
                    cleaned_xp, field_name="xhttp_path", max_len=128
                )
        if self.direction == "reverse":
            if self.transport == "xhttp":
                raise ValueError("reverse bridge does not support 'xhttp' transport")
            self.xhttp_path = None
        elif self.transport == "xhttp" and not self.xhttp_path:
            raise ValueError("xhttp_path is required when bridge transport is 'xhttp'")
        return self


class ExitNodeSpec(BaseModel):
    id: Optional[str] = Field(default=None, max_length=64)
    tag: Optional[str] = Field(default=None, max_length=64)
    code: str = Field(..., min_length=1, max_length=48, pattern=r"^[a-zA-Z0-9_-]+$")
    location_code: Optional[str] = None
    name: Optional[str] = None
    ip: str
    port: int = Field(default=443, ge=1, le=65535)
    sni: str
    uuid: str
    is_default: bool = False
    route_user: Optional[str] = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def validate_exit_node(self) -> "ExitNodeSpec":
        self.ip = _validate_ipv4_strict(self.ip)
        self.sni = _validate_fqdn_strict(self.sni)
        self.uuid = _validate_uuid_strict(self.uuid)
        self.code = self.code.strip().lower()
        if self.route_user is not None:
            self.route_user = _validate_route_user_strict(self.route_user) if self.route_user.strip() else None
        if self.location_code is not None:
            self.location_code = self.location_code.strip().lower() or None
        return self


class ReverseTargetSpec(BaseModel):
    code: str = Field(..., min_length=1, max_length=48, pattern=r"^[a-zA-Z0-9_-]+$")
    ip: str
    port: int = Field(default=443, ge=1, le=65535)
    sni: str
    uuid: str
    exit_id: Optional[str] = Field(default=None, max_length=64)
    exit_code: str = Field(..., min_length=1, max_length=48, pattern=r"^[a-zA-Z0-9_-]+$")
    fp: Optional[Literal["hellochrome_155", "chrome", "firefox"]] = None

    @model_validator(mode="after")
    def validate_reverse_target(self) -> "ReverseTargetSpec":
        self.ip = _validate_ipv4_strict(self.ip)
        self.sni = _validate_fqdn_strict(self.sni)
        self.uuid = _validate_uuid_strict(self.uuid)
        self.code = self.code.strip().lower()
        self.exit_code = self.exit_code.strip().lower()
        return self


class IncomingHubSpec(BaseModel):
    code: Optional[str] = Field(default=None, max_length=48)
    ip: Optional[str] = None
    uuid: Optional[str] = None
    route_user: Optional[str] = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def validate_incoming(self) -> "IncomingHubSpec":
        if self.ip is not None and self.ip.strip():
            self.ip = _validate_ipv4_strict(self.ip)
        if self.uuid is not None and self.uuid.strip():
            self.uuid = _validate_uuid_strict(self.uuid)
        if self.route_user is not None:
            self.route_user = _validate_route_user_strict(self.route_user) if self.route_user.strip() else None
        return self


class HubRouteSpec(BaseModel):
    code: Optional[str] = Field(default=None, max_length=48)
    ingress_uuid: Optional[str] = None
    route_user: str = Field(..., min_length=1, max_length=128)
    exit_id: Optional[str] = Field(default=None, max_length=64)
    exit_code: str = Field(..., min_length=1, max_length=48, pattern=r"^[a-zA-Z0-9_-]+$")

    @model_validator(mode="after")
    def validate_hub_route(self) -> "HubRouteSpec":
        if self.ingress_uuid is not None and self.ingress_uuid.strip():
            self.ingress_uuid = _validate_uuid_strict(self.ingress_uuid)
        self.route_user = _validate_route_user_strict(self.route_user)
        self.exit_code = self.exit_code.strip().lower()
        return self


class BiPresetPoolSpec(BaseModel):
    slot: Literal["primary", "backup", "backup2"]
    exit_codes: List[str] = Field(default_factory=list, max_length=64)

    @field_validator("exit_codes")
    @classmethod
    def validate_exit_codes(cls, value: List[str]) -> List[str]:
        cleaned: List[str] = []
        seen: set[str] = set()
        for raw in value:
            code = str(raw or "").strip().lower()
            if not code or len(code) > 48 or not re.fullmatch(r"^[a-z0-9_-]+$", code):
                raise ValueError(f"Invalid preset pool exit_code: {raw!r}")
            if code not in seen:
                seen.add(code)
                cleaned.append(code)
        return cleaned


class NodeLinksSectionSpec(BaseModel):
    bridges: List[BridgeSpec] = Field(default_factory=list)
    preset_pools: Optional[List[BiPresetPoolSpec]] = None
    secret_base_path: Optional[str] = Field(default=None, max_length=128)

    @field_validator("secret_base_path")
    @classmethod
    def validate_secret_base_path(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        cleaned = value.strip().rstrip("/")
        if not cleaned:
            return None
        return validate_secret_path_strict(cleaned, field_name="secret_base_path")


class NodeLinksUpdateRequest(BaseModel):
    standard: Optional[NodeLinksSectionSpec] = None
    bi: Optional[NodeLinksSectionSpec] = None
    probe_bridges: Optional[List[BridgeSpec]] = None
    exit_nodes: Optional[List[ExitNodeSpec]] = None
    allowed_ru_ips: Optional[List[str]] = None
    allowed_hub_ips: Optional[List[str]] = None
    incoming_hubs: Optional[List[IncomingHubSpec]] = None
    routes: Optional[List[HubRouteSpec]] = None
    reverse_targets: Optional[List[ReverseTargetSpec]] = None

    @model_validator(mode="after")
    def validate_ip_lists(self) -> "NodeLinksUpdateRequest":
        if self.allowed_ru_ips is not None:
            self.allowed_ru_ips = [_validate_ipv4_strict(x) for x in self.allowed_ru_ips]
        if self.allowed_hub_ips is not None:
            self.allowed_hub_ips = [_validate_ipv4_strict(x) for x in self.allowed_hub_ips]
        return self


class ClientBatchSyncItem(ClientSyncRequest):
    uuid: str


class ClientBatchSyncRequest(BaseModel):
    clients: List[ClientBatchSyncItem] = Field(default_factory=list, max_length=2000)
