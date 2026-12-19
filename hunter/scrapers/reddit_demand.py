"""Reddit interest (official OAuth API): posts, upvotes and comments about a product in buying communities.

Reddit closed its public JSON: on 2026-12-19 ``/r/<sub>/top.json`` answered 403 both from a home connection
and from GitHub Actions, and RSS answered 404/429. That block is respected, not bypassed: without
REDDIT_CLIENT_ID + REDDIT_CLIENT_SECRET nothing is requested and the source is reported as off.
Informative only: it does not change the market score.
"""

from __future__ import annotations

import os
import time
from typing import Any, Dict, Optional

import requests

from hunter.provenance import LIVE, NoLiveDataError

SOURCE = "Reddit"
SUBREDDITS = ("DidntKnowIWantedThat", "gadgets", "BuyItForLife", "shutupandtakemymoney", "HelpMeFind",
              "CleaningTips", "pets")
USER_AGENT = "python:dropshipping-hunter:1.0"
OFF_REASON = ("Reddit cerró su JSON público (403). Necesita una app aprobada: "
              "secrets REDDIT_CLIENT_ID y REDDIT_CLIENT_SECRET")


class RedditDemandScraper:
    def __init__(self, timeout: float = 20.0, session: Optional[requests.Session] = None):
        self.timeout = timeout
        self.session = session or requests.Session()
        self.client_id = os.environ.get("REDDIT_CLIENT_ID", "").strip()
        self.client_secret = os.environ.get("REDDIT_CLIENT_SECRET", "").strip()
        self._token: Optional[str] = None

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    def _json(self, method: str, url: str, **kw: Any) -> Dict[str, Any]:
        try:
            resp = self.session.request(method, url, timeout=self.timeout, **kw)
            if resp.status_code != 200:
                raise NoLiveDataError(SOURCE, f"Reddit respondió {resp.status_code}")
            return resp.json()
        except (requests.RequestException, ValueError) as exc:
            raise NoLiveDataError(SOURCE, f"sin respuesta válida: {type(exc).__name__}") from exc

    def measure(self, keyword: str) -> Dict[str, Any]:
        if not self.configured:
            raise NoLiveDataError(SOURCE, OFF_REASON)
        if not self._token:
            self._token = self._json("POST", "https://www.reddit.com/api/v1/access_token",
                                     auth=(self.client_id, self.client_secret), headers={"User-Agent": USER_AGENT},
                                     data={"grant_type": "client_credentials"}).get("access_token")
            if not self._token:
                raise NoLiveDataError(SOURCE, "Reddit no entregó token: revisa client id y secret")
        time.sleep(0.7)
        data = self._json("GET", f"https://oauth.reddit.com/r/{'+'.join(SUBREDDITS)}/search",
                          headers={"User-Agent": USER_AGENT, "Authorization": f"Bearer {self._token}"},
                          params={"q": f'"{keyword}"', "restrict_sr": 1, "sort": "top", "t": "year", "limit": 50})
        posts = [c.get("data") or {} for c in (data.get("data") or {}).get("children") or []]
        posts.sort(key=lambda p: p.get("score", 0), reverse=True)
        return {
            "keyword": keyword,
            "posts_year": len(posts),
            "upvotes": sum(int(p.get("score", 0)) for p in posts),
            "comments": sum(int(p.get("num_comments", 0)) for p in posts),
            "top": [{"title": str(p.get("title", ""))[:140], "score": p.get("score"), "subreddit": p.get("subreddit"),
                     "url": "https://www.reddit.com" + str(p.get("permalink", ""))} for p in posts[:3]],
            "status": LIVE,
        }
