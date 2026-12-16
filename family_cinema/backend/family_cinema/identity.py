"""Account identity supplied by a supported Home Assistant Supervisor."""
import asyncio
import re
from dataclasses import dataclass
from time import monotonic
from typing import Annotated

import httpx
from fastapi import Depends, HTTPException, Request
from sqlalchemy.dialects.sqlite import insert

from .models import HouseholdProfile
from .progress import HOUSEHOLD


MINIMUM_SUPERVISOR = (2026, 11, 0)
SUPERVISOR_PEER = "172.30.32.2"


class SupervisorVersion:
    def __init__(self, token):
        self.token = token
        self.supported = False
        self.expires = 0.0
        self.lock = asyncio.Lock()

    async def verify(self):
        async with self.lock:
            if monotonic() < self.expires:
                return self.supported
            self.supported = await self._check()
            self.expires = monotonic() + (300 if self.supported else 5)
            return self.supported

    async def _check(self):
        if not self.token:
            return False
        try:
            async with httpx.AsyncClient(timeout=2, trust_env=False) as client:
                response = await client.get("http://supervisor/info", headers={
                    "Authorization": f"Bearer {self.token.get_secret_value()}",
                })
                response.raise_for_status()
                payload = response.json()
            if payload["result"] == "ok":
                match = re.fullmatch(r"(\d{4})\.(1[0-2]|[1-9])\.(0|[1-9][0-9]{0,2})",
                                     payload["data"]["supervisor"], flags=re.ASCII)
                return bool(match and tuple(map(int, match.groups())) >= MINIMUM_SUPERVISOR)
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            pass
        return False


@dataclass(frozen=True)
class Account:
    id: str
    is_admin: bool


def ingress_account(request):
    ids = request.headers.getlist("x-remote-user-id")
    groups = request.headers.getlist("x-remote-user-groups")
    if len(ids) != 1 or not re.fullmatch("[0-9a-f]{32}", ids[0]) or len(groups) > 1:
        return None
    return Account(ids[0], bool(groups and "system-admin" in groups[0].split(",")))


def account(request: Request) -> Account:
    user = getattr(request.state, "account", None)
    if user is None:
        raise HTTPException(401, "Home Assistant sign-in required")
    return user


def can_manage(request: Request) -> bool:
    user = getattr(request.state, "account", None)
    return bool(request.app.state.settings.ingress_only and user and user.is_admin)


Admin = Annotated[bool, Depends(can_manage)]


def require_admin(request: Request, admin: Admin):
    if request.app.state.settings.ingress_only and not admin:
        raise HTTPException(403, "Administrator access required")


def profile_id(request: Request) -> str:
    identifier = account(request).id
    if identifier != HOUSEHOLD:
        with request.app.state.session_factory() as session:
            if session.get(HouseholdProfile, identifier) is None:
                session.execute(insert(HouseholdProfile).values(id=identifier, name="Personal profile")
                                .on_conflict_do_nothing(index_elements=["id"]))
                session.commit()
    return identifier


CurrentProfile = Annotated[str, Depends(profile_id)]
