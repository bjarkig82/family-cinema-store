"""Registry-backed streaming receiver capabilities on the existing Supervisor connection."""
import re
from typing import Literal

from .models import Receiver

ENTITY = re.compile(r"^media_player\.[a-z0-9_]+$")
REGISTRY_ID = re.compile(r"[a-zA-Z0-9_-]{1,128}")


class StreamingReceiver(Receiver):
    platform: Literal["androidtv_remote", "cast"]
    can_launch: bool


def registered_video_states(states, entries):
    for raw in states:
        if not isinstance(raw, dict) or not isinstance(raw.get('entity_id'), str):
            continue
        entry, attrs = entries.get(raw['entity_id']), raw.get('attributes')
        if not entry or not isinstance(attrs, dict) or attrs.get('device_class') == 'speaker':
            continue
        identity, platform = entry
        if platform != 'androidtv_remote' or attrs.get('device_class') == 'tv':
            yield raw, identity, platform


def registered_players(rows, platforms):
    """Keep enabled media players with a stable ID and an explicit HA integration."""
    return {
        row["entity_id"]: (row["id"], row["platform"])
        for row in rows if isinstance(row, dict)
        and isinstance(row.get("entity_id"), str) and ENTITY.fullmatch(row["entity_id"])
        and row.get("platform") in platforms
        and "disabled_by" in row and row["disabled_by"] is None
        and isinstance(row.get("id"), str) and REGISTRY_ID.fullmatch(row["id"])
    }
