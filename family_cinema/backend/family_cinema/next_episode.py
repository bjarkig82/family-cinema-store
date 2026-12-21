"""Find the episode that follows a cast episode in the TMDB catalogue."""
from dataclasses import dataclass
from datetime import date

from .catalogue import CatalogueService
from .models import EpisodeRef, EpisodeSummary


@dataclass(frozen=True)
class NextEpisode:
    """The following episode, or why there is none to play."""
    ref: EpisodeRef | None
    title: str | None = None
    reason: str | None = None


def _label(ref: EpisodeRef) -> str:
    return f"S{ref.season} E{ref.episode}"


def _aired(episode: EpisodeSummary, today: date) -> bool:
    return episode.air_date is not None and episode.air_date <= today


def _playable(episode: EpisodeSummary, today: date) -> NextEpisode:
    if not _aired(episode, today):
        return NextEpisode(None, episode.title, f"{_label(episode.ref)} hasn't aired yet.")
    return NextEpisode(episode.ref, episode.title)


def find_next(service: CatalogueService, ref: EpisodeRef, today: date) -> NextEpisode:
    """Return the next episode in the season, else the first of the next season with episodes.

    Specials (season 0) never roll over into season 1. Raises ProviderError when TMDB is unavailable.
    """
    later = sorted((episode for episode in service.episodes(ref.series, ref.season)
                    if episode.ref.episode > ref.episode), key=lambda episode: episode.ref.episode)
    if later:
        return _playable(later[0], today)
    if ref.season == 0:
        return NextEpisode(None, reason="This is the last special.")
    detail = service.get_cached_detail(ref.series) or service.detail(ref.series)
    seasons = sorted(season.season for season in detail.seasons
                     if season.season > ref.season and season.episode_count > 0)
    for season in seasons:
        episodes = sorted(service.episodes(ref.series, season), key=lambda episode: episode.ref.episode)
        if episodes:
            return _playable(episodes[0], today)
    return NextEpisode(None, reason="This is the latest episode.")
