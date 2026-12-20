"""Address-free summaries of the audio and subtitle tracks a Flixtor stream offers.

The summaries are for the operator's track check. They keep track kinds,
labels, languages and host names, and drop every URL, query string, signature
and provider ID, so the output can be shared in an issue.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

MAX_TEXT = 64
MAX_ITEMS = 50
CONTROL = re.compile(r'[\x00-\x1f\x7f"]')
ATTRIBUTE = re.compile(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)')
ITEM_TEXT_KEYS = ("kind", "type", "label", "name", "language", "lang", "srclang")
ITEM_FLAG_KEYS = ("default", "autoselect", "forced")
ITEM_URL_KEYS = ("file", "src", "url")
EXTENSION = re.compile(r"\.([A-Za-z0-9]{1,8})$")


def clean_text(value: Any) -> str | None:
    """Strip control characters and double quotes, trim and cut to 64 characters."""
    if not isinstance(value, str):
        return None
    return CONTROL.sub("", value).strip()[:MAX_TEXT] or None


def address_summary(value: Any) -> dict[str, str | None] | None:
    """Keep the host and file extension of a URL, never its path or query."""
    if not isinstance(value, str):
        return None
    try:
        parts = urlsplit(value.strip())
    except ValueError:
        return {"host": None, "extension": None}
    extension = EXTENSION.search(parts.path)
    return {"host": clean_text(parts.hostname), "extension": extension.group(1).lower() if extension else None}


def _item(raw: dict) -> dict[str, Any]:
    item: dict[str, Any] = {}
    for key in ITEM_TEXT_KEYS:
        text = clean_text(raw.get(key))
        if text is not None:
            item[key] = text
    for key in ITEM_FLAG_KEYS:
        if isinstance(raw.get(key), bool):
            item[key] = raw[key]
    for key in ITEM_URL_KEYS:
        address = address_summary(raw.get(key))
        if address is not None:
            item[key] = address
    return item


def summarize_player(payload: dict) -> dict[str, Any]:
    """Name the player response fields and describe any lists of track-like objects."""
    lists = {}
    for key, value in payload.items():
        if isinstance(value, list) and value and all(isinstance(item, dict) for item in value):
            lists[clean_text(key) or "?"] = [_item(item) for item in value[:MAX_ITEMS]]
    return {"keys": sorted(clean_text(key) or "?" for key in payload), "lists": lists}


def _attributes(line: str) -> dict[str, str]:
    body = line.split(":", 1)[1] if ":" in line else ""
    return {name: value[1:-1] if value.startswith('"') and value.endswith('"') and len(value) > 1 else value
            for name, value in ATTRIBUTE.findall(body)}


def _flag(attributes: dict[str, str], name: str) -> bool:
    return attributes.get(name, "").upper() == "YES"


def summarize_playlist(text: str) -> dict[str, Any]:
    """Describe a playlist's alternate renditions and variants without their URIs."""
    renditions: list[dict[str, Any]] = []
    variants: list[dict[str, Any]] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        upper = line.upper()
        if upper.startswith("#EXT-X-MEDIA:") and len(renditions) < MAX_ITEMS:
            attributes = _attributes(line)
            renditions.append({
                "type": clean_text(attributes.get("TYPE")), "group": clean_text(attributes.get("GROUP-ID")),
                "language": clean_text(attributes.get("LANGUAGE")), "name": clean_text(attributes.get("NAME")),
                "default": _flag(attributes, "DEFAULT"), "autoselect": _flag(attributes, "AUTOSELECT"),
                "forced": _flag(attributes, "FORCED"), "has_uri": "URI" in attributes,
            })
        elif upper.startswith("#EXT-X-STREAM-INF:") and len(variants) < MAX_ITEMS:
            attributes = _attributes(line)
            bandwidth = attributes.get("BANDWIDTH", "")
            variants.append({
                "bandwidth": int(bandwidth) if bandwidth.isdigit() else None,
                "resolution": clean_text(attributes.get("RESOLUTION")), "codecs": clean_text(attributes.get("CODECS")),
                "audio": clean_text(attributes.get("AUDIO")), "subtitles": clean_text(attributes.get("SUBTITLES")),
            })
    return {"kind": "master" if variants else "media", "renditions": renditions, "variants": variants}
