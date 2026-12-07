"""Administrator-initiated tests of credentials already stored by Family Cinema."""
from fastapi import APIRouter, Depends, HTTPException, Request

from .connections import Admin
from ..providers.omdb import test_connection as test_omdb_connection
from ..providers.tmdb import TMDBProvider
from ..settings import get_provider_key


async def authorize_check(request: Request, admin: Admin) -> None:
    if not admin:
        raise HTTPException(403, "Administrator access required")
    if request.headers.get("x-family-cinema-check") != "1":
        raise HTTPException(403, "Use Family Cinema Settings to test a connection")
    if request.query_params:
        raise HTTPException(422, "Connection tests take no parameters")
    async for chunk in request.stream():
        if chunk:
            raise HTTPException(422, "Connection tests take no parameters")


router = APIRouter(prefix="/api/settings", dependencies=[Depends(authorize_check)])


@router.post("/tmdb/test")
def check_tmdb(request: Request):
    with request.app.state.session_factory() as session:
        key = get_provider_key(session, "tmdb")
    if not key:
        return {"status": "not_configured", "message": "Save a TMDB API Read Access Token first."}
    return TMDBProvider(key, transport=request.app.state.tmdb_transport).test_connection()


@router.post("/omdb/test")
def check_omdb(request: Request):
    with request.app.state.session_factory() as session:
        key = get_provider_key(session, "omdb")
    return test_omdb_connection(key, request.app.state.omdb_transport)


@router.post("/common_sense_media/test")
async def check_common_sense(request: Request):
    return await request.app.state.common_sense.test_connection()
