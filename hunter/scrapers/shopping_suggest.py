"""Google Shopping autocomplete (US): do shoppers type this phrase when they want to BUY?

Measured on 60 keywords on 2026-12-19: almost every real product gets 10 of 10 suggestions, so this cannot
rank products and never adds points. It is a filter (0 suggestions = nobody shops for that phrase) and a
source of real long-tail phrases for titles and tags.
"""

from __future__ import annotations

import time
from typing import Any, Dict, Optional

import requests

from hunter.provenance import LIVE, NoLiveDataError
from hunter.scrapers.amazon_demand import title_matches

SOURCE = "GoogleShopping"
URL = "https://suggestqueries.google.com/complete/search"


class ShoppingSuggestScraper:
    def __init__(self, timeout: float = 15.0, session: Optional[requests.Session] = None):
        self.timeout = timeout
        self.session = session or requests.Session()

    def measure(self, keyword: str) -> Dict[str, Any]:
        time.sleep(0.5)
        try:
            resp = self.session.get(URL, timeout=self.timeout, params={
                "client": "firefox", "hl": "en", "gl": "us", "ds": "sh", "q": keyword})
        except requests.RequestException as exc:
            raise NoLiveDataError(SOURCE, f"sin conexión: {type(exc).__name__}") from exc
        if resp.status_code != 200:
            raise NoLiveDataError(SOURCE, f"Google Shopping respondió {resp.status_code}")
        try:
            phrases = [str(p) for p in resp.json()[1]]
        except (ValueError, IndexError, TypeError) as exc:
            raise NoLiveDataError(SOURCE, "respuesta ilegible") from exc
        match = [p for p in phrases if title_matches(keyword, p)]
        return {"keyword": keyword, "suggestions": len(match), "phrases": match[:8], "status": LIVE}
