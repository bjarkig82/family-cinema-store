"""Manage supported connections behind the manifest's admin-only Supervisor ingress."""
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from ..availability import AvailabilityError
from ..providers.budget import ProviderBudget
from ..providers.connection import ConnectedProvider, ConnectionStatus

router = APIRouter(prefix="/api/settings/providers")


class ProviderConnection(BaseModel):
    id: str
    name: str
    status: ConnectionStatus
    can_manage: bool


def can_manage(request: Request) -> bool:
    # The required Supervisor version enforces panel_admin at session creation.
    # Never trust a forwarding, identity, or role header supplied by the caller.
    return bool(request.app.state.settings.ingress_only and request.client
                and request.client.host == "172.30.32.2")


Admin = Annotated[bool, Depends(can_manage)]


def public_connection(provider: ConnectedProvider, admin: bool) -> ProviderConnection:
    return ProviderConnection(id=provider.provider, name=provider.name,
                              status=provider.connection_status(), can_manage=admin)


@router.get("", response_model=list[ProviderConnection])
def list_connections(request: Request, admin: Admin):
    return [public_connection(provider, admin) for provider in request.app.state.connected_providers.values()]


@router.post("/{provider_id}/{action}", response_model=ProviderConnection)
async def change_connection(request: Request, provider_id: str, action: Literal["connect", "disconnect"], admin: Admin):
    if not admin:
        raise HTTPException(403, "Administrator access required")
    provider = request.app.state.connected_providers.get(provider_id)
    if provider is None:
        raise HTTPException(404, "Unsupported provider")
    # These actions take no inputs. Reject unsolicited secrets without parsing,
    # logging or reflecting them. Stop reading at the first non-empty chunk.
    if request.query_params:
        raise HTTPException(422, "This provider action takes no parameters")
    async for chunk in request.stream():
        if chunk:
            raise HTTPException(422, "This provider action takes no parameters")

    budget = ProviderBudget()

    def change():
        with request.app.state.availability_coordinator.provider_lock(provider_id, budget):
            provider.set_connected(action == "connect")
            return public_connection(provider, admin)

    try:
        return await run_in_threadpool(change)
    except AvailabilityError:
        raise HTTPException(503, "Provider is busy. Try again shortly.") from None
