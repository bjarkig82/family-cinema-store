"""Read-only access to a transferred item in its original private media root."""
from contextlib import contextmanager

from pydantic import BaseModel, ConfigDict, Field

from .storage import SELECTION_PATTERN, StorageManager


class MediaBinding(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    selection: str = Field(pattern=SELECTION_PATTERN)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    mtime_ns: int
    ctime_ns: int

    def matches_times(self, info) -> bool:
        return (info.st_mtime_ns, info.st_ctime_ns) == (self.mtime_ns, self.ctime_ns)


class ReadOnlyMediaRoot:
    def __init__(self, media_mount, selection: str, expected_root_id: str, *, destination_owner=None):
        self.selection = selection
        self._storage = StorageManager(media_mount, selection=selection, expected_root_id=expected_root_id,
                                       owner_id=destination_owner)

    @contextmanager
    def open_root(self):
        with self._storage.open_root(read_only_reference=True) as pinned:
            yield pinned
