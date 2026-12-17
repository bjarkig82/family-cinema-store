"""Ingress-only local library and bounded streamed binary upload."""
from contextlib import contextmanager
from typing import Annotated

from starlette.concurrency import run_in_threadpool

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.exc import SQLAlchemyError
from .catalogue import AgePolicy, get_age_policy, get_catalogue
from ..identity import require_admin
from ..models import LibraryRecord

from ..library import LibraryService, LibraryError, PendingImport, InvalidImportDescriptor, ConfirmationMismatch, DeleteConfirmation, REF, CHUNK_BYTES, MAX_IMPORT_BYTES, ImportStage, storage_from_settings

router = APIRouter(prefix="/api")


def service(request, session):
    return LibraryService(session, storage_from_settings(session, request.app.state.settings),
                          current_storage=lambda: storage_from_settings(session, request.app.state.settings),
                          is_active=getattr(request.app.state, "library_is_active", lambda _: False))


class LibraryPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    protected: bool = Field(strict=True)


class DeleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]] = Field(min_length=1, max_length=100)
    confirmed: bool = Field(strict=True)
    items: list[DeleteConfirmation] = Field(default_factory=list, max_length=100)


@router.get("/storage")
def storage_status(request: Request):
    with request.app.state.session_factory() as session:
        return service(request, session).storage.status()


@router.get("/library")
def library_list(request: Request, age: AgePolicy):
    with request.app.state.session_factory() as session:
        items = service(request, session).list_items()
    return age.filter(items)


@router.post("/library/import", status_code=201, dependencies=[Depends(require_admin)])
async def upload(request: Request, name: str, ref: str,
                 operation_id: Annotated[str, Query(pattern=r"^[0-9a-f]{32}$")],
                 expected_size: int | None = None,
                 retry: bool = False):
    if request.headers.get("content-type") != "application/octet-stream":
        raise HTTPException(415, "Use an authorized local binary file")
    def rejected(message):
        return HTTPException(422, {"code": "invalid_import_descriptor", "id": operation_id, "message": message})

    try:
        if len(ref) > 1024:
            raise ValueError
        exact_ref = REF.validate_json(ref)
        declared = request.headers.get("content-length")
        expected = int(declared) if declared is not None else expected_size
        if expected is None or not 0 < expected <= MAX_IMPORT_BYTES or (
                expected_size is not None and expected_size != expected):
            raise ValueError
    except (ValidationError, ValueError):
        raise rejected("Invalid import metadata") from None
    outcome = None
    try:
        with request.app.state.session_factory() as session:
            try:
                library = service(request, session)
                try:
                    result = await run_in_threadpool(library.begin_manual, operation_id, exact_ref, name, expected, retry=retry)
                except InvalidImportDescriptor as error:
                    raise rejected(str(error)) from None
                if not isinstance(result, ImportStage):
                    if isinstance(result, dict):
                        return JSONResponse(result, status_code=200 if result["status"] in ("not_published", "removed") else 202)
                    return JSONResponse(result.model_dump(mode="json"), status_code=200)
                stage = result
                try:
                    async for chunk in request.stream():
                        for offset in range(0, len(chunk), CHUNK_BYTES):
                            await run_in_threadpool(stage.write, chunk[offset:offset + CHUNK_BYTES])
                    outcome = await run_in_threadpool(stage.finish)
                finally:
                    await run_in_threadpool(stage.abort)
            except PendingImport as pending:
                outcome = JSONResponse({"id": pending.item_id, "status": pending.status}, status_code=202)
            except LibraryError as error:
                raise HTTPException(409, str(error)) from None
    except SQLAlchemyError:
        # A connection teardown failure must not erase either the known
        # successful item or a pending operation ID already determined above.
        if outcome is None:
            return JSONResponse({"id": operation_id, "status": "uncertain"}, status_code=202)
    return outcome


@router.get("/library/{item_id}")
def import_status(item_id: Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")], request: Request, manual: bool = False):
    try:
        if request.app.state.settings.ingress_only:
            with contextmanager(get_catalogue)(request) as catalogue:
                get_age_policy(request, catalogue).require_record(LibraryRecord, item_id)
        with request.app.state.session_factory() as session:
            library = service(request, session)
            result = library.import_status(item_id, manual=manual)
            if result is None:
                raise HTTPException(404, "Library item not found")
            if isinstance(result, dict):
                return JSONResponse(result, status_code=200 if result["status"] in ("not_published", "not_received", "removed") else 202)
            return result
    except SQLAlchemyError:
        # An inaccessible DB is not evidence of failed publication.
        return JSONResponse({"id": item_id, "status": "uncertain"}, status_code=202)


@router.patch("/library/{item_id}", dependencies=[Depends(require_admin)])
def change_item(item_id: str, patch: LibraryPatch, request: Request):
    with request.app.state.session_factory() as session:
        try:
            return service(request, session).set_protected(item_id, patch.protected)
        except LibraryError as error:
            raise HTTPException(404, str(error)) from None


@router.post("/library/delete", dependencies=[Depends(require_admin)])
def delete_items(payload: DeleteRequest, request: Request):
    with request.app.state.session_factory() as session:
        try:
            return service(request, session).delete(payload.ids, payload.confirmed, payload.items)
        except ConfirmationMismatch as error:
            raise HTTPException(409, {"code": "confirmation_mismatch", "message": str(error)}) from None
        except LibraryError as error:
            raise HTTPException(409, str(error)) from None
