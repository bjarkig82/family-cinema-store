"""Administrator settings for Home Assistant accounts, including first-time users."""
import asyncio
import re
from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.dialects.sqlite import insert
from starlette.concurrency import run_in_threadpool

from ..ha import HAError
from ..identity import Admin
from ..models import HouseholdProfile


router = APIRouter(prefix="/api/settings/age-limits")
ACCOUNT_ID = r"^[0-9a-f]{32}$"
AccountId = Annotated[str, Path(pattern=ACCOUNT_ID)]


class AgeLimitInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    age_limit: int | None = Field(ge=0, le=18, strict=True)


def _limits(request):
    with request.app.state.session_factory() as session:
        return dict(session.execute(select(HouseholdProfile.id, HouseholdProfile.age_limit)
                                    .where(HouseholdProfile.age_limit.is_not(None))).all())


@router.get("")
async def list_age_limits(request: Request, admin: Admin):
    if not admin:
        raise HTTPException(403, "Administrator access required")
    limits = await run_in_threadpool(_limits, request)
    try:
        async with asyncio.timeout(5):
            roster = await request.app.state.playback_service.ha.list_users()
        roster_available = True
    except (HAError, TimeoutError):
        roster, roster_available = [], False
    users = {}
    for user in roster:
        if not isinstance(user, dict) or user.get("is_active") is not True or user.get("system_generated") is not False:
            continue
        identifier = user.get("id")
        if isinstance(identifier, str) and re.fullmatch(ACCOUNT_ID, identifier):
            name = user.get("name")
            users[identifier] = name[:100].strip() if isinstance(name, str) and name.strip() else identifier
    for identifier in limits:
        users.setdefault(identifier, identifier)
    return {"roster_available": roster_available, "accounts": [
        {"id": identifier, "name": name, "age_limit": limits.get(identifier)}
        for identifier, name in sorted(users.items(), key=lambda item: (item[1].casefold(), item[0]))
    ]}


@router.put("/{identifier}", status_code=204)
def set_age_limit(identifier: AccountId, body: AgeLimitInput, request: Request, admin: Admin):
    if not admin:
        raise HTTPException(403, "Administrator access required")
    with request.app.state.session_factory.begin() as session:
        if body.age_limit is None:
            session.execute(update(HouseholdProfile).where(HouseholdProfile.id == identifier).values(age_limit=None))
        else:
            session.execute(insert(HouseholdProfile)
                            .values(id=identifier, name="Personal profile", age_limit=body.age_limit)
                            .on_conflict_do_update(index_elements=["id"], set_={"age_limit": body.age_limit}))
    return Response(status_code=204)
