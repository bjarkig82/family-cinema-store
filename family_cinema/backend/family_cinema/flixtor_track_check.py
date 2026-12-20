"""Print the audio and subtitle tracks Flixtor offers for one movie or episode.

Usage, with FLIXTOR_EMAIL and FLIXTOR_PASSWORD set (and optionally FLIXTOR_URL):

    python -m family_cinema.flixtor_track_check tt1234567
    python -m family_cinema.flixtor_track_check tt7654321 --season 1 --episode 2

For an episode, pass the series IMDb ID. The JSON report names tracks, languages
and host names only. It contains no URL, signature, cookie or account detail.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import httpx
from pydantic import SecretStr

from .models import EpisodeRef, TitleRef
from .providers.flixtor import (
    DEFAULT_URL, IMDB_ID, FlixtorCredentials, FlixtorService, FlixtorUnavailable,
)

# Tests replace this with a mock transport.
TRANSPORT: httpx.BaseTransport | None = None
# The TMDB ID only keys the service's in-memory cache, which this run discards.
PLACEHOLDER_TMDB_ID = 1


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m family_cinema.flixtor_track_check",
        description="List the audio and subtitle tracks Flixtor offers, without any URLs.")
    parser.add_argument("imdb_id", help="IMDb ID of the movie, or of the series for an episode")
    parser.add_argument("--season", type=int, help="season number (0 for specials)")
    parser.add_argument("--episode", type=int, help="episode number")
    args = parser.parse_args(argv)
    if not IMDB_ID.fullmatch(args.imdb_id):
        parser.error("imdb_id must look like tt1234567")
    if (args.season is None) != (args.episode is None):
        parser.error("give both --season and --episode for an episode, or neither for a movie")
    if args.season is not None and (args.season < 0 or args.episode < 1):
        parser.error("season must be 0 or more and episode 1 or more")
    return args


def main(argv: list[str] | None = None) -> int:
    args = _arguments(argv)
    email, password = os.environ.get("FLIXTOR_EMAIL"), os.environ.get("FLIXTOR_PASSWORD")
    if not email or not password:
        print("Set FLIXTOR_EMAIL and FLIXTOR_PASSWORD for the Flixtor account first.", file=sys.stderr)
        return 2
    if args.season is None:
        ref: TitleRef | EpisodeRef = TitleRef(kind="movie", tmdb_id=PLACEHOLDER_TMDB_ID)
    else:
        ref = EpisodeRef(series=TitleRef(kind="tv", tmdb_id=PLACEHOLDER_TMDB_ID),
                         season=args.season, episode=args.episode)
    service = FlixtorService(os.environ.get("FLIXTOR_URL") or DEFAULT_URL, transport=TRANSPORT)
    try:
        report = service.track_report(ref, args.imdb_id, FlixtorCredentials.from_pair(email, SecretStr(password)))
    except FlixtorUnavailable:
        print("Flixtor or its media host is unavailable. Try again later.", file=sys.stderr)
        return 1
    finally:
        service.close()
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:
        reconfigure(encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
