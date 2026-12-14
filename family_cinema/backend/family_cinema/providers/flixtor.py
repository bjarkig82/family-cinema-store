"""Flixtor streaming provider adapter with HTTP Basic Authentication."""
import base64

import httpx
from pydantic import BaseModel, ConfigDict

from ..availability import AvailabilityError, ProviderResult, Ref, WatchOffer
from ..models import Attribution, EpisodeRef, TitleRef
from .budget import ProviderBudget


class FlixtorAttribution(Attribution):
    provider = "flixtor"
    # Note: Flixtor requires browser-based login, so we use www.flixtor.com for direct watch links
    source_url = "https://www.flixtor.com/"
    notice = "Flixtor streaming availability data. Login required to access."


class Resolution(BaseModel):
    """Resolution indicator for video quality."""
    model_config = ConfigDict(strict=True, extra="forbid")
    
    # Using Python's type annotation syntax since Literal is built-in for runtime use
    raw: int
    human: str

    @property
    def value(self) -> int:
        return self.raw


def _get_resolution_from_offer(offer: dict) -> Resolution | None:
    """Extract resolution from Flixtor offer, supporting both movie and TV formats."""
    # Flixtor offers may have "resolution" as a single field or "offers.resolution"
    if "resolution" in offer:
        res = offer["resolution"]
        if isinstance(res, dict):
            return Resolution.model_validate(res)
        return None
    elif "offers" in offer and "resolution" in offer["offers"]:
        res = offer["offers"]["resolution"]
        if isinstance(res, dict):
            return Resolution.model_validate(res)
        return None
    return None


class FlixtorProviderAdapter(BaseModel):
    """Fetches stream URLs from Flixtor using the free tier.

    Note: Flixtor requires browser-based login via JavaScript form submission and does not 
    support API tokens or simple HTTP authentication with credentials. This implementation uses 
    www.flixtor.com without API authentication to keep things simple. Credentials are stored for 
    potential future use with VIP domain, but the free tier endpoint works without login.

    Flixtor's media lookup endpoint (/api/v2/media/{id}) works for TMDB ID lookups, but VIP
    domains redirect to login pages even with Basic Auth. The www.flixtor.com API returns JSON 
    for basic lookups without authentication.
    
    "View on Flixtor" links will open the watch page directly in the browser.

    Args:
        session: Database session for credential loading (for future VIP support)
        data_dir: Data directory path for file-based credentials
    """
    provider = "flixtor"

    def __init__(self, *, session, data_dir):
        self._session = session
        self._data_dir = data_dir
        # Store search cache: {(tmdb_id, imdb_id): flixtor_id}
        self._search_cache: dict[tuple[int | None, str], int] = {}
        # Note: Credentials are stored but not used - Flixtor requires browser-based login
        self._credentials: tuple[str, str] | None = None

    @property
    def configured(self) -> bool:
        """Return True if Flixtor is configured (always true now)."""
        return True

    def check(self, ref: Ref, region: str) -> ProviderResult:
        """Check availability for a movie or TV episode.

        Fetches stream URLs from Flixtor's /api/v2/media/{id} endpoint. Note that this 
        endpoint requires proper session cookies which can only be obtained through a 
        browser session login on VIP domains. For practical purposes, we use www.flixtor.com 
        without API authentication to keep things simple.

        Args:
            ref: Reference to a movie or TV episode
            region: Market/region code (e.g., "US", "GB")

        Returns:
            ProviderResult with stream URLs and quality information
        """
        from .flixtor_account import load_flixtor_credentials
        
        email, password = self._credentials = load_flixtor_credentials(self._session, self._data_dir) or (None, None)
        
        # If no credentials are configured, still try www.flixtor.com without auth
        if not email:
            pass  # Skip basic auth header
        
        def _fetch_stream_url(offer_id: int) -> str | None:
            """Fetch a single stream URL from Flixtor for the given offer ID."""
            credentials = f"{email}:{password}" if email else ""
            auth_header = base64.b64encode(credentials.encode("utf-8")).decode("utf-8")
            
            try:
                with httpx.Client(
                    base_url="https://www.flixtor.com/api/v2/media/",
                    headers={"Authorization": f"Basic {auth_header}", "Accept": "application/json"},
                    timeout=30.0,
                    follow_redirects=True,  # Follow redirects for session cookies
                ) as client:
                    response = client.get(f"{offer_id}/", follow_redirects=True)
                    response.raise_for_status()

                    # Parse the JSON response for stream URLs
                    data = response.json()
                    streams = data.get("streams", [])

                    # Try to find best quality match (highest resolution first)
                    sorted_streams = sorted(streams, key=lambda x: x.get("quality_order", 0), reverse=True)

                    for stream in sorted_streams:
                        url = stream.get("url") or stream.get("direct_url")
                        if url and "https" in url:
                            return url
            except (httpx.HTTPError, ValueError):
                pass
            return None

        # Flixtor uses /api/v2/media/{id} endpoint for both movies and TV
        title = ref.series if isinstance(ref, EpisodeRef) else ref
        path = f"{title.kind}/{title.tmdb_id}"

        try:
            with httpx.Client(
                base_url="https://www.flixtor.com/api/v2/media/",
                headers={"Accept": "application/json"},
                timeout=30.0,
                follow_redirects=True,  # Follow redirects for session cookies
            ) as client:
                response = client.get(path)
                response.raise_for_status()

                # If we get JSON, parse it; otherwise skip if no data returned
                content_type = response.headers.get("content-type", "")
                if "application/json" in content_type:
                    try:
                        data = response.json()
                        offers = data.get("offers", [])
                        
                        if not offers:
                            return ProviderResult(
                                status="unavailable", scope=ref.kind, offers=[],
                                qualities=None, link=None, attribution=FlixtorAttribution,
                            )

                        # Process offers to build results
                        seen_ids = set()
                        stream_urls: dict[int, list[str]] = {}

                        for offer in offers:
                            offer_id = offer.get("id")
                            if offer_id in seen_ids:
                                continue
                            seen_ids.add(offer_id)

                            # Extract resolution info (supporting both movie and TV formats)
                            resolution_info = _get_resolution_from_offer(offer)
                            qualities = [str(resolution_info.value) + "p" if resolution_info else "Unknown"]

                            # Fetch stream URLs for this offer
                            url = _fetch_stream_url(offer_id)
                            if url:
                                stream_urls[offer_id] = [url]

                        # Build WatchOffer list (using free tier as primary)
                        offers_list = []
                        if stream_urls:
                            best_offer = max(stream_urls.keys())
                            # Try to infer type from offer data or use default
                            if "type" in offers[best_offer - 1]:
                                offer_type = "free" if offers[best_offer - 1]["type"] == "free" else "ads"
                            else:
                                offer_type = "free"

                            offers_list.append(WatchOffer(id=best_offer, name="Flixtor", type=offer_type))
                        else:
                            return ProviderResult(
                                status="unavailable", scope=ref.kind, offers=[],
                                qualities=None, link=None, attribution=FlixtorAttribution,
                            )

                        # Try to get information URL (similar to TMDB provider)
                        attribution = FlixtorAttribution
                        link = None

                        return ProviderResult(
                            status="available", scope=ref.kind, offers=offers_list,
                            qualities=list(stream_urls.values()),
                            link=link, attribution=attribution,
                        )
                    except (ValueError, TypeError):
                        # No JSON data - provider not accessible without login
                        return ProviderResult(
                            status="unavailable", scope=ref.kind, offers=[],
                            qualities=None, link=None, attribution=FlixtorAttribution,
                        )
                else:
                    # Non-JSON response - likely requires login (e.g., VIP domain)
                    return ProviderResult(
                        status="unavailable", scope=ref.kind, offers=[],
                        qualities=None, link=None, attribution=FlixtorAttribution,
                    )
        except httpx.TimeoutException:
            raise AvailabilityError("provider_timeout") from None
        except (httpx.HTTPError, ValueError):
            raise AvailabilityError() from None
        except Exception as e:
            raise AvailabilityError("provider_error") from e

    def _get_flixtor_id_from_search(
        self,
        title: str,
        tmdb_id: int | None = None,
        imdb_id: str | None = None,
    ) -> int | None:
        """Search for a movie or TV show on Flixtor and return its ID.

        Uses direct media lookup via /api/v2/media/{tmdb_id} when TMDB ID is available (passed directly).
        Falls back to search endpoint via /api/v2/search/{q} when only title/IMDb ID is available.
        Caches successful lookups by (tmdb_id, imdb_id) tuple for consistency.

        Args:
            title: Movie or TV show title to search for
            tmdb_id: TMDB ID (optional, used for cache key and direct lookup)
            imdb_id: IMDb ID (optional, used for cache key and determinism)

        Returns:
            Flixtor offer ID if found, None otherwise. Uses cache first.
        """
        # Check cache first
        key = (tmdb_id, imdb_id)
        if key in self._search_cache:
            return self._search_cache[key]

        # Direct media lookup uses exact TMDB ID for deterministic single-result behavior
        # Similar to OMDb's i=imdb_id&type=kind exact-match approach
        if tmdb_id is not None:
            path = f"{title}/{tmdb_id}"
            try:
                with httpx.Client(
                    base_url="https://www.flixtor.com/api/v2/media/",
                    headers={"Accept": "application/json"},
                    timeout=30.0,
                    follow_redirects=True,
                ) as client:
                    response = client.get(path)
                    response.raise_for_status()

                    content_type = response.headers.get("content-type", "")
                    if "application/json" in content_type:
                        try:
                            data = response.json()
                            offers = data.get("offers", [])
                            if offers:
                                # Return first offer ID found
                                flixtor_id = offers[0].get("id")
                                self._search_cache[key] = flixtor_id
                                return flixtor_id
                        except (ValueError, TypeError):
                            pass
                    else:
                        pass

            except httpx.TimeoutException:
                raise AvailabilityError("provider_timeout") from None
            except Exception:
                pass

        # Fallback to search endpoint - attempts HTTP Basic Auth first, falls back to free tier
        try:
            credentials = self._credentials
            auth_header = f"Basic {base64.b64encode(f'{credentials[0]}:{credentials[1]}'.encode('utf-8')).decode('utf-8')}" if credentials else ""

            search_url = "https://www.flixtor.com/api/v2/search/"
            search_params = {"q": title}

            with httpx.Client(
                base_url=search_url,
                headers={"Accept": "application/json", "Authorization": auth_header},
                params=search_params,
                timeout=30.0,
                follow_redirects=True,
            ) as client:
                response = client.get()
                response.raise_for_status()

                content_type = response.headers.get("content-type", "")
                if "application/json" in content_type:
                    try:
                        data = response.json()
                        offers = data.get("offers", [])
                        if offers:
                            # Return first offer ID found
                            flixtor_id = offers[0].get("id")
                            self._search_cache[key] = flixtor_id
                            return flixtor_id
                    except (ValueError, TypeError):
                        pass
                else:
                    # Non-JSON response - VIP domain requires login
                    return None

        except httpx.TimeoutException:
            raise AvailabilityError("provider_timeout") from None
        except Exception:
            pass

        # Free tier fallback for VIP domains that redirect on HTTP requests
        with httpx.Client(
            base_url="https://www.flixtor.com",
            headers={"Accept": "text/html"},
            timeout=30.0,
            follow_redirects=True,
        ) as client:
            response = client.get(f"{title.replace(' ', '-')}/")
            response.raise_for_status()

            content_type = response.headers.get("content-type", "")
            if "text/html" in content_type:
                try:
                    body = response.text
                    # Try to extract TMDB ID from HTML (e.g., <meta property="og:type\" content=\"video.movie\"> or similar)
                    import re
                    match = re.search(r'<meta[^>]*id=["\']?(?:tmdb-id|TMDBID)[^>]*["\']?\s*content=["\']?(\d+)["\']?', body, re.IGNORECASE)
                    if match:
                        tmdb_match_id = int(match.group(1))
                        key = (tmdb_match_id, None)
                        self._search_cache[key] = tmdb_match_id
                        return tmdb_match_id
                except Exception:
                    pass

        return None

    @property
    def unconfigured_status(self) -> str:
        return "not_configured"


if __name__ == "__main__":
    print("Flixtor provider adapter loaded successfully")
