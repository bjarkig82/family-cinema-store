"""Personal, non-commercial OMDb lookups by exact IMDb title identifier."""
import logging
import re
from urllib.parse import quote, urlsplit

import httpx
from pydantic import SecretStr

from ..models import EpisodeRef, ExternalIds, Rating, TitleRef
from ..ratings import RatingLookupError, RatingRef, certification_label, unavailable
from .budget import ProviderBudget
from .private_http import private_http

# The API requires its key in the query string. Never emit HTTP request URLs.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
URL = "https://www.omdbapi.com/"
SETUP = "Save an OMDb API key in Settings for personal, non-commercial ratings."


MESSAGES = {
    "not_configured": "Save an OMDb API key first.",
    "missing_id": "TMDB has no matching IMDb identifier for this title.",
    "invalid_key": "OMDb rejected the key. Check that you copied the API key and activated it using OMDb's email.",
    "rate_limited": "OMDb request limit reached. Try again after the limit resets.",
    "timeout": "OMDb did not respond in time. Check the Home Assistant internet connection and try again.",
    "unavailable": "OMDb could not be reached or returned an unexpected response. Try again later.",
    "no_match": "OMDb has no matching result for this title.",
}


def failure(code: str) -> RatingLookupError:
    return RatingLookupError(code, MESSAGES[code])


class OMDbLookup:
    def __init__(self, key: SecretStr | None, transport: httpx.BaseTransport | None = None, *,
                 budget: ProviderBudget | None = None):
        self.key = key
        self.budget = budget
        self.transport = transport
        self._memo: dict[tuple[str, str], dict | str] = {}

    def get(self, ref: RatingRef, external_ids: ExternalIds) -> dict:
        ident = external_ids.imdb_id
        kind = "episode" if isinstance(ref, EpisodeRef) else "movie" if ref.kind == "movie" else "series"
        if not self.key:
            raise failure("not_configured")
        if not ident or not re.fullmatch(r"tt[0-9]{7,}", ident):
            raise failure("missing_id")
        cache_key = (ident, kind)
        if cache_key not in self._memo:
            budget = self.budget or ProviderBudget()
            params = {"apikey": self.key.get_secret_value(), "i": ident, "type": kind, "r": "json"}
            try:
                with private_http(), httpx.Client(
                    transport=self.transport, follow_redirects=False, trust_env=False,
                ) as client, client.stream("GET", URL, params=params, timeout=budget.timeout()) as response:
                    if response.status_code == 429:
                        raise failure("rate_limited")
                    try:
                        data = budget.read_json(response)
                    except ValueError:
                        data = None
                if isinstance(data, dict) and data.get("Response") == "False":
                    # Only classify recognized errors; never return provider-supplied strings.
                    error = data.get("Error")
                    error = error.lower() if isinstance(error, str) else ""
                    if "limit" in error:
                        raise failure("rate_limited")
                    if "api key" in error or "apikey" in error:
                        raise failure("invalid_key")
                    if "not found" in error:
                        raise failure("no_match")
                if response.status_code in (401, 403):
                    raise failure("invalid_key")
                response.raise_for_status()
                if not isinstance(data, dict) or data.get("Response") != "True" or data.get("imdbID") != ident or data.get("Type") != kind:
                    raise failure("unavailable")
                self._memo[cache_key] = data
            except RatingLookupError as error:
                self._memo[cache_key] = error.code
            except (httpx.TimeoutException, TimeoutError):
                self._memo[cache_key] = "timeout"
            except (httpx.HTTPError, ValueError, OSError):
                self._memo[cache_key] = "unavailable"
        data = self._memo[cache_key]
        if isinstance(data, str):
            raise failure(data)
        return data


def rating_value(data: dict, source: str) -> str | None:
    entries = data.get("Ratings")
    if isinstance(entries, list):
        for entry in entries:
            if isinstance(entry, dict) and entry.get("Source") == source:
                value = entry.get("Value")
                if isinstance(value, str):
                    return value.strip()
    return None


def imdb_score(value: object) -> float | None:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,2}(?:\.[0-9]+)?", value):
        number = float(value)
        if 1 <= number <= 10:
            return number
    return None


def whole_score(value: object) -> int | None:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,3}", value):
        score = int(value)
        if score <= 100:
            return score
    return None


def title_query(data: dict) -> str:
    title = data.get("Title")
    if not isinstance(title, str) or not title.strip() or title == "N/A":
        title = data["imdbID"]
    return quote(title.strip()[:200], safe="")


def rotten_tomatoes_link(data: dict) -> str:
    raw = data.get("tomatoURL")
    if isinstance(raw, str):
        try:
            url = urlsplit(raw)
        except ValueError:
            pass
        else:
            if (
                url.scheme in ("http", "https")
                and url.netloc in ("www.rottentomatoes.com", "rottentomatoes.com")
                and re.fullmatch(r"/(?:m|tv)/[a-zA-Z0-9_-]+/?", url.path)
            ):
                return "https://www.rottentomatoes.com" + url.path
    return "https://www.rottentomatoes.com/search?search=" + title_query(data)


class _OMDbAdapter:
    setup = SETUP
    version = "omdb-v2"
    cache_missing = True
    cache_group = "omdb"

    def __init__(self, lookup: OMDbLookup):
        self.lookup = lookup

    @property
    def configured(self) -> bool:
        return bool(self.lookup.key)


class OMDbClassificationAdapter(_OMDbAdapter):
    source = "omdb"
    kinds = ("classification",)

    def get(self, ref: RatingRef, external_ids: ExternalIds) -> list[Rating]:
        data = self.lookup.get(ref, external_ids)
        if label := certification_label(data.get("Rated")):
            return [Rating(source=self.source, kind="classification", status="known",
                           certification=label, source_url=URL, attribution="OMDb")]
        return unavailable(self, "unknown")


class OMDbIMDbAdapter(_OMDbAdapter):
    source = "imdb"
    kinds = ("user",)

    def get(self, ref: RatingRef, external_ids: ExternalIds) -> list[Rating]:
        if not self.configured:
            return unavailable(self, "not_configured")
        data = self.lookup.get(ref, external_ids)
        score = imdb_score(data.get("imdbRating"))
        listed = rating_value(data, "Internet Movie Database")
        if score is None and listed and listed.endswith("/10"):
            score = imdb_score(listed.removesuffix("/10"))
        if score is None:
            return [r.model_copy(update={"setup": "OMDb has no IMDb score for this title."}) for r in unavailable(self, "unknown")]
        votes = data.get("imdbVotes")
        count = int(votes.replace(",", "")) if isinstance(votes, str) and re.fullmatch(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)", votes) and len(votes) <= 20 else None
        return [Rating(source="imdb", kind="user", value=score, scale=10, count=count,
                       status="known", source_url=f"https://www.imdb.com/title/{external_ids.imdb_id}/",
                       attribution="IMDb rating via OMDb (CC BY-NC 4.0)")]


class OMDbRottenTomatoesAdapter(_OMDbAdapter):
    source = "rotten_tomatoes"
    kinds = ("critic", "audience")

    def get(self, ref: RatingRef, external_ids: ExternalIds) -> list[Rating]:
        if not self.configured:
            return unavailable(self, "not_configured")
        data = self.lookup.get(ref, external_ids)
        critic, audience = unavailable(self, "unknown")
        critic.setup = "OMDb has no Rotten Tomatoes critic score for this title."
        audience.setup = "OMDb has no Rotten Tomatoes audience score for this title."
        listed = rating_value(data, "Rotten Tomatoes")
        score = whole_score(listed.removesuffix("%")) if listed and listed.endswith("%") else None
        if score is None:
            score = whole_score(data.get("tomatoMeter"))
        if score is not None:
            critic = Rating(source="rotten_tomatoes", kind="critic", value=score, scale=100,
                            status="known", source_url=rotten_tomatoes_link(data),
                            attribution="Rotten Tomatoes critic score via OMDb (CC BY-NC 4.0)")
        audience_score = whole_score(data.get("tomatoUserMeter"))
        if audience_score is not None:
            audience = Rating(source="rotten_tomatoes", kind="audience", value=audience_score, scale=100,
                              status="known", source_url=rotten_tomatoes_link(data),
                              attribution="Rotten Tomatoes audience score via OMDb (CC BY-NC 4.0)")
        return [critic, audience]


class OMDbMetacriticAdapter(_OMDbAdapter):
    source = "metacritic"
    kinds = ("critic",)

    def get(self, ref: RatingRef, external_ids: ExternalIds) -> list[Rating]:
        if not self.configured:
            return unavailable(self, "not_configured")
        data = self.lookup.get(ref, external_ids)
        listed = rating_value(data, "Metacritic")
        score = whole_score(listed.removesuffix("/100")) if listed and listed.endswith("/100") else None
        if score is None:
            score = whole_score(data.get("Metascore"))
        if score is None:
            return unavailable(self, "unknown")
        return [Rating(source="metacritic", kind="critic", value=score, scale=100, status="known",
                       source_url="https://www.metacritic.com/search/" + title_query(data) + "/",
                       attribution="Metacritic score via OMDb (CC BY-NC 4.0)")]


def test_connection(key: SecretStr | None, transport: httpx.BaseTransport | None = None) -> dict:
    """Check a stable, exact movie ID without relying on TMDB or cached ratings."""
    lookup = OMDbLookup(key, transport)
    ref = TitleRef(kind="movie", tmdb_id=278)
    ids = ExternalIds(imdb_id="tt0111161")
    try:
        lookup.get(ref, ids)
        imdb, = OMDbIMDbAdapter(lookup).get(ref, ids)
        critic, _ = OMDbRottenTomatoesAdapter(lookup).get(ref, ids)
        metascore, = OMDbMetacriticAdapter(lookup).get(ref, ids)
        return {"status": "connected", "message": "OMDb connection successful. Ratings appear automatically in Discover and title details.",
                "sample_title": "The Shawshank Redemption", "imdb": imdb.value, "rotten_tomatoes": critic.value, "metacritic": metascore.value}
    except RatingLookupError as error:
        return {"status": error.code, "message": str(error)}
