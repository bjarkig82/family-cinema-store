"""Admin ingress for a bounded, user-mediated transfer between installations."""
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from .connections import Admin
from ..state_transfer import MAX_TRANSFER_BYTES, TransferError, export_state, import_state


def authorize(request: Request, admin: Admin):
    if not admin:
        raise HTTPException(403, "Administrator access required")
    # Normal HTML forms cannot send this header. No cross-origin CORS grant.
    if request.headers.get("x-family-cinema-transfer") != "1":
        raise HTTPException(403, "Use Family Cinema Settings to transfer state")
    if request.query_params or request.headers.get("content-encoding", "identity") != "identity":
        raise HTTPException(400, "Unsupported transfer request")


router = APIRouter(prefix="/api/state-transfer", dependencies=[Depends(authorize)])


async def read_input(request: Request, limit: int) -> bytes:
    length = request.headers.get("content-length")
    if length is not None:
        if not length.isascii() or not length.isdecimal() or len(length) > 12:
            raise HTTPException(400, "Invalid transfer length")
        if int(length) > limit:
            raise HTTPException(413, "Transfer exceeds the size limit")
    data = bytearray()
    async for chunk in request.stream():
        if len(chunk) > limit - len(data):
            raise HTTPException(413, "Transfer exceeds the size limit")
        data.extend(chunk)
    return bytes(data)


def with_session(request, operation, *args, **kwargs):
    try:
        with request.app.state.session_factory() as db:
            return operation(db, request.app.state.settings, *args, **kwargs)
    except TransferError as error:
        raise HTTPException(error.status_code, str(error)) from None
    except SQLAlchemyError:
        raise HTTPException(409, "Could not complete the transfer. Check the destination before retrying.") from None


@router.post("/export")
async def export(request: Request):
    await read_input(request, 0)
    bundle = await run_in_threadpool(with_session, request, export_state)
    return Response(bundle, media_type="application/json", headers={
        "Content-Disposition": 'attachment; filename="family-cinema-state.json"',
        "X-Content-Type-Options": "nosniff",
    })


async def receive(request: Request, *, preview: bool):
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "Select a Family Cinema JSON export")
    bundle = await read_input(request, MAX_TRANSFER_BYTES)
    return await run_in_threadpool(with_session, request, import_state, bundle, preview=preview)


@router.post("/preview")
async def preview(request: Request):
    return await receive(request, preview=True)


@router.post("/import")
async def apply_import(request: Request):
    return await receive(request, preview=False)
