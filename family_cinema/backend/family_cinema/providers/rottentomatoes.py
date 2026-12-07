"""No production RT feed is wired until licensing and field contracts are approved."""
from ..ratings import LocalLookupAdapter


class RottenTomatoesAdapter(LocalLookupAdapter):
    source = "rotten_tomatoes"
    kinds = ("critic", "audience")
    setup = ("Rotten Tomatoes API/feed access requires approved licensing, attribution, "
             "title links and caching/display permission. No authorized feed is configured.")
