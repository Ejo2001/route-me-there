"""In-memory mirror of the single `gateway_settings` row, consulted on the hot path by the /v1 proxy,
the endpoint-alias middleware and the router engine (so no database round trip per request)."""
from __future__ import annotations

from dataclasses import dataclass, replace


@dataclass
class GatewayRuntime:
    name: str = "RMT Gateway"
    slug: str | None = None
    public_base_url: str | None = None
    allow_v1_on_admin_port: bool = False
    require_api_keys: bool = False
    emulate_requested_model: bool = True
    log_chat_content: bool = False
    smart_auto_routing_enabled: bool = True

    @classmethod
    def from_row(cls, row) -> "GatewayRuntime":
        if row is None:
            return cls()
        return cls(
            name=row.name,
            slug=row.endpoint_slug or None,
            public_base_url=row.public_base_url or None,
            allow_v1_on_admin_port=bool(row.allow_v1_on_admin_port),
            require_api_keys=bool(row.require_api_keys),
            emulate_requested_model=bool(row.emulate_requested_model),
            log_chat_content=bool(row.log_chat_content),
            smart_auto_routing_enabled=bool(row.smart_auto_routing_enabled),
        )

    def update_from_row(self, row) -> None:
        fresh = self.from_row(row)
        for field in ("name", "slug", "public_base_url", "allow_v1_on_admin_port", "require_api_keys", "emulate_requested_model", "log_chat_content", "smart_auto_routing_enabled"):
            setattr(self, field, getattr(fresh, field))

    def copy(self) -> "GatewayRuntime":
        return replace(self)
