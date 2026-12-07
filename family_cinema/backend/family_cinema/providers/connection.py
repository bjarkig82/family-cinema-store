"""Connection lifecycle for an explicitly registered availability provider."""
from typing import Literal, Protocol

from ..availability import AvailabilityAdapter

ConnectionStatus = Literal["connected", "disconnected", "reauthorization_required"]


class ConnectedProvider(AvailabilityAdapter, Protocol):
    name: str

    def connection_status(self) -> ConnectionStatus: ...
    def set_connected(self, connected: bool) -> None: ...
