"""YouTube Shorts demand probe: how much short-form video about a product is watched in the US.

The operator publishes organic YouTube Shorts / Instagram Reels / Facebook Reels, so the most relevant
"is anyone interested?" signal is what already happens in short video. How it reads:

1. YouTube's public search page (no key) always chooses the sample of Shorts.
2. With YOUTUBE_API_KEY (or YT_API_KEY), videos.list replaces the rounded figures of THAT sample with exact
   views, likes and dates (1 unit per 50 videos of a 10,000/day quota).
3. Only if the page fails, the API searches (100 searches/day). That sample is NOT comparable: measured on 10
   keywords on 2026-12-19 its median was up to 42x higher (1.3M vs 31K) because search.list favours big old
   videos. It is stored with ``comparable: False``, shown, and never scored.

``regionCode=US`` means "shown to viewers in the US"; view counts are worldwide, YouTube does not split them.
Metrics for a product keyword:

- shorts_found      : Shorts returned by two merged searches (YouTube caps each page: it is a sample)
- median_views_top10: median views of the 10 most viewed Shorts  -> proven interest
- over_100k / over_1m: how many Shorts passed 100K / 1M views   -> crowding (big players)
- recent_90d / recent_over_10k: Shorts from the last 90 days, and how many already passed 10K views
- likes_per_100_views: engagement of the 10 most viewed (API only; None otherwise)
- top               : the 5 most viewed Shorts (title, views, url) so the operator can study the hooks

Honesty contract: if YouTube blocks, changes its page or returns nothing, NoLiveDataError is raised
and the signal is shown as "Sin datos en vivo". Nothing is estimated or filled in.
"""

from __future__ import annotations

import json
import logging
import os
import random
import re
import statistics
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import requests

from hunter.provenance import LIVE, NoLiveDataError

logger = logging.getLogger("hunter.scrapers.youtube_shorts")

SEARCH_URL = "https://www.youtube.com/results"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}
# Skip the EU/consent interstitial and ask for the US catalogue.
COOKIES = {"CONSENT": "YES+1", "SOCS": "CAI", "PREF": "gl=US&hl=en"}
_INITIAL_DATA = re.compile(r"var ytInitialData = (\{.*?\});</script>", re.S)
_VIEWS = re.compile(r"([\d.,]+)\s*([KMB]?)\s+views?", re.I)


def parse_views(text: Optional[str]) -> Optional[int]:
    """'68K views' -> 68000, '1.2M views' -> 1200000, '2,306 views' -> 2306, 'No views' -> 0."""
    if not text:
        return None
    if text.strip().lower().startswith("no views"):
        return 0
    m = _VIEWS.search(text)
    if not m:
        return None
    number = float(m.group(1).replace(",", ""))
    return int(round(number * {"": 1, "K": 1e3, "M": 1e6, "B": 1e9}[m.group(2).upper()]))


_A11Y = re.compile(
    r"^(?P<title>.*), (?P<views>No|[\d.,]+(?: (?:thousand|million|billion))?) views?"
    r"(?:, (?P<age>[^,]*? ago))?(?: - play Short)?$", re.S)
_AGE = re.compile(r"(\d+)\s+(second|minute|hour|day|week|month|year)s?\s+ago")
_AGE_DAYS = {"second": 0, "minute": 0, "hour": 0, "day": 1, "week": 7, "month": 30, "year": 365}


def parse_accessibility(text: Optional[str]) -> Optional[Dict[str, Any]]:
    """'Title, 1.2 thousand views, 1 day ago - play Short' -> {title, views, age_days}. None if unreadable."""
    m = _A11Y.match((text or "").strip())
    if not m:
        return None
    number, _, word = m["views"].partition(" ")
    scale = {"": 1, "thousand": 1e3, "million": 1e6, "billion": 1e9}[word]
    views = 0 if number == "No" else int(round(float(number.replace(",", "")) * scale))
    age = _AGE.search(m["age"] or "")
    return {"title": m["title"], "views": views, "age_days": int(age[1]) * _AGE_DAYS[age[2]] if age else None}


def extract_shorts(initial_data: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Every Short in a search page, in page order, de-duplicated by video id."""
    found: List[Dict[str, Any]] = []
    seen = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            short = node.get("shortsLockupViewModel")
            if isinstance(short, dict):
                meta = short.get("overlayMetadata") or {}
                title = (meta.get("primaryText") or {}).get("content")
                views = parse_views((meta.get("secondaryText") or {}).get("content"))
                vid = (((short.get("onTap") or {}).get("innertubeCommand") or {})
                       .get("reelWatchEndpoint") or {}).get("videoId")
                age = None
                if not title or views is None:  # since Dec 2026 YouTube only fills accessibilityText
                    a11y = parse_accessibility(short.get("accessibilityText")) or {}
                    title, views, age = a11y.get("title"), a11y.get("views"), a11y.get("age_days")
                if title and views is not None and vid and vid not in seen:
                    seen.add(vid)
                    item = {"title": title, "views": views, "url": f"https://www.youtube.com/shorts/{vid}"}
                    if age is not None:
                        item["age_days"] = age
                    found.append(item)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(initial_data)
    return found


def summarize(keyword: str, shorts: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Turn the raw Shorts list into the demand metrics the panel and the market score use."""
    if not shorts:
        raise NoLiveDataError("YouTubeShorts", f"YouTube no devolvió Shorts para '{keyword}'")
    ranked = sorted(shorts, key=lambda s: s["views"], reverse=True)
    top10 = [s["views"] for s in ranked[:10]]
    dated = [s for s in shorts if s.get("age_days") is not None]
    recent = [s for s in dated if s["age_days"] <= 90]
    liked = [s for s in ranked[:10] if s.get("likes") is not None and s["views"]]
    return {
        "keyword": keyword,
        "shorts_found": len(shorts),
        "median_views_top10": int(statistics.median(top10)),
        "max_views": ranked[0]["views"],
        "over_100k": sum(1 for s in shorts if s["views"] >= 100_000),
        "over_1m": sum(1 for s in shorts if s["views"] >= 1_000_000),
        "recent_90d": len(recent) if dated else None,
        "recent_over_10k": sum(1 for s in recent if s["views"] >= 10_000) if dated else None,
        "likes_per_100_views": (round(100 * sum(s["likes"] for s in liked) / sum(s["views"] for s in liked), 2)
                                if liked else None),
        "top": ranked[:5],
        "status": LIVE,
    }


class YouTubeShortsScraper:
    """Public search page + exact figures from the official API when there is a key. Cached for the run."""

    API = "https://www.googleapis.com/youtube/v3/"
    SHORT_MAX_SEC = 180

    def __init__(self, timeout: float = 20.0, session: Optional[requests.Session] = None):
        self.timeout = timeout
        self.session = session or requests.Session()
        self._cache: Dict[str, Dict[str, Any]] = {}
        self.api_key = (os.environ.get("YOUTUBE_API_KEY") or os.environ.get("YT_API_KEY") or "").strip()
        self.api_error: Optional[str] = None  # set once: the API is not asked again in this run

    def _api(self, endpoint: str, params: Dict[str, Any]) -> Dict[str, Any]:
        try:  # key in a header, never in the URL: URLs end up in logs and error messages
            resp = self.session.get(self.API + endpoint, params=params, timeout=self.timeout,
                                    headers={"X-Goog-Api-Key": self.api_key})
            body = resp.json()
        except (requests.RequestException, ValueError) as exc:
            raise NoLiveDataError("YouTubeShorts", f"API sin respuesta válida: {type(exc).__name__}") from exc
        if resp.status_code != 200:
            err = body.get("error") or {}
            reason = ((err.get("errors") or [{}])[0]).get("reason") or err.get("status") or ""
            raise NoLiveDataError("YouTubeShorts", f"API respondió {resp.status_code} {reason}".strip())
        return body

    def _exact(self, shorts: List[Dict[str, Any]]) -> bool:
        """Exact views, likes and age for these same Shorts, in place. False = page figures are kept."""
        by_id = {s["url"].rsplit("/", 1)[-1]: s for s in shorts}
        ids = list(by_id)
        try:
            for i in range(0, len(ids), 50):
                for v in self._videos(ids[i:i + 50]):
                    by_id[v["id"]].update({k: v[k] for k in ("views", "likes", "age_days") if k in v})
        except NoLiveDataError as exc:
            self.api_error = exc.reason
            logger.warning("[YouTubeShorts] %s: se usan las cifras de la página", exc.reason)
            return False
        return True

    def _search_api(self, keyword: str) -> List[Dict[str, Any]]:
        found = self._api("search", {"part": "id", "q": f"{keyword} #shorts", "type": "video", "maxResults": 50,
                                     "videoDuration": "short", "regionCode": "US", "relevanceLanguage": "en"})
        ids = [i["id"]["videoId"] for i in found.get("items") or [] if (i.get("id") or {}).get("videoId")]
        return [{k: v for k, v in x.items() if k not in ("id", "seconds")} for x in (self._videos(ids) if ids else [])
                if 0 < x["seconds"] <= self.SHORT_MAX_SEC]

    def _videos(self, ids: List[str]) -> List[Dict[str, Any]]:
        videos = self._api("videos", {"part": "snippet,statistics,contentDetails", "id": ",".join(ids)})
        out = []
        for v in videos.get("items") or []:
            stats, snip = v.get("statistics") or {}, v.get("snippet") or {}
            m = re.fullmatch(r"PT(?:(\d+)M)?(?:(\d+)S)?", (v.get("contentDetails") or {}).get("duration") or "")
            seconds = int(m[1] or 0) * 60 + int(m[2] or 0) if m else 0
            if "viewCount" not in stats:
                continue
            item = {"id": v["id"], "seconds": seconds, "title": snip.get("title", ""), "views": int(stats["viewCount"]),
                    "url": f"https://www.youtube.com/shorts/{v['id']}"}
            if "likeCount" in stats:
                item["likes"] = int(stats["likeCount"])
            try:
                published = datetime.fromisoformat(snip["publishedAt"].replace("Z", "+00:00"))
                item["age_days"] = max(0, (datetime.now(timezone.utc) - published).days)
            except (KeyError, ValueError):
                pass
            out.append(item)
        return out

    def _search(self, query: str) -> List[Dict[str, Any]]:
        time.sleep(random.uniform(0.6, 1.4))  # polite pacing between requests
        try:
            resp = self.session.get(
                SEARCH_URL, params={"search_query": query, "gl": "US", "hl": "en"},
                headers=HEADERS, cookies=COOKIES, timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise NoLiveDataError("YouTubeShorts", f"sin conexión con YouTube: {exc}") from exc
        if resp.status_code != 200:
            raise NoLiveDataError("YouTubeShorts", f"YouTube respondió {resp.status_code}")
        match = _INITIAL_DATA.search(resp.text)
        if not match:
            raise NoLiveDataError("YouTubeShorts", "YouTube cambió su página o pidió verificación")
        try:
            return extract_shorts(json.loads(match.group(1)))
        except ValueError as exc:
            raise NoLiveDataError("YouTubeShorts", f"respuesta ilegible: {exc}") from exc

    def measure(self, keyword: str) -> Dict[str, Any]:
        """Two searches ("<kw> #shorts" and "<kw> shorts") merged by video id: YouTube shows a different
        sample on every request, and a bigger merged sample makes the median far more stable."""
        key = keyword.lower().strip()
        if key in self._cache:
            return self._cache[key]
        merged: Dict[str, Dict[str, Any]] = {}
        errors = []
        for query in (f"{keyword} #shorts", f"{keyword} shorts"):
            try:
                for short in self._search(query):
                    merged.setdefault(short["url"], short)
            except NoLiveDataError as exc:
                errors.append(exc)
        shorts, via, comparable = list(merged.values()), "pagina", True
        use_api = bool(self.api_key) and not self.api_error
        if shorts and use_api and self._exact(shorts):
            via = "pagina+api"
        elif not shorts and use_api:
            try:
                shorts, via, comparable = self._search_api(keyword), "api", False
            except NoLiveDataError as exc:
                self.api_error = exc.reason
                errors.append(exc)
        if not shorts and errors:
            raise errors[0]
        result = dict(summarize(keyword, shorts), via=via, comparable=comparable)
        logger.info("[YouTubeShorts] '%s': %d Shorts, mediana top10 %s vistas, %d > 1M",
                    keyword, result["shorts_found"], f"{result['median_views_top10']:,}", result["over_1m"])
        self._cache[key] = result
        return result
