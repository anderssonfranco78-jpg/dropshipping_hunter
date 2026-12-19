"""Amazon US purchase demand: how many units of this kind of product are bought per month.

Two public pages, plain HTTP, no key, no browser. From GitHub Actions Amazon accepts some runners and refuses others
(8 of 8 accepted, then 3 of 8, on 2026-12-19): the answer is the same for the whole run. A refusal is
respected, never worked around: signal_cache keeps the last real measurement (<= 7 days, dated) and the next
run, on another runner or on the PC, measures again.

- Search page: Amazon prints "10K+ bought in past month" on each listing. That is real purchase volume,
  so it is the buying-demand signal of the market score. The badge is a floor ("10K+" = at least 10,000)
  and only appears from 50 units up; sums here are therefore "at least N units".
- Best Sellers (top 30 per department): used for discovery. Amazon's own "Movers & Shakers" page answers
  empty, so movement is computed by comparing two of OUR dated snapshots (data/amazon_bestsellers.json).

Only listings whose title contains every word of the keyword count: Amazon pads results with unrelated
best sellers, and counting them would invent demand. Too few matching listings -> ``low_sample``, no score.
"""

from __future__ import annotations

import html
import json
import logging
import random
import re
import statistics
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

from hunter.provenance import LIVE, NoLiveDataError

logger = logging.getLogger("hunter.scrapers.amazon_demand")

SOURCE = "AmazonDemand"
BASE = "https://www.amazon.com"
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"),
    "Accept-Language": "en-US,en;q=0.9",
}
MIN_MATCHES = 3  # fewer matching listings than this is not a measurement

DEPARTMENTS = {
    "pet-supplies": "Mascotas", "home-garden": "Hogar", "kitchen": "Cocina", "beauty": "Belleza",
    "automotive": "Auto", "baby-products": "Bebés", "lawn-garden": "Jardín", "hpc": "Salud",
}
SNAPSHOT_HOURS = 20          # minimum age of a department snapshot before asking again
PRICE_RANGE = (12.0, 70.0)   # discoveries outside the store's ticket range are not shown
CLIMB_AT = 8                 # positions climbed between two snapshots to be worth showing

_CARD = re.compile(r'(?=<div[^>]*data-component-type="s-search-result")')
_BOUGHT = re.compile(r">\s*([\d.,]+)\s*([KM]?)\+?\s+bought in past month", re.I)
_STOPWORDS = {"for", "the", "of", "and", "with", "a", "to", "in"}


def _text(fragment: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", fragment))).strip()


def _price(fragment: str) -> Optional[float]:
    m = re.search(r">\s*\$([\d,]+\.\d{2})\s*<", fragment)
    return float(m.group(1).replace(",", "")) if m else None  # other currencies are ignored, not converted


def _same_word(a: str, b: str) -> bool:
    """'steamy'~'steam', 'cleaner'~'cleaning'; short words only match themselves or their plural."""
    if a == b or a + "s" == b or b + "s" == a:
        return True
    if min(len(a), len(b)) < 4:
        return False
    need = max(4, min(len(a), len(b)) - 2)
    return a[:need] == b[:need]


def title_matches(keyword: str, title: str) -> bool:
    words = [w for w in re.findall(r"[a-z0-9]+", keyword.lower()) if w not in _STOPWORDS]
    have = re.findall(r"[a-z0-9]+", title.lower())
    return bool(words) and all(any(_same_word(w, t) for t in have) for w in words)


def parse_search(page: str) -> List[Dict[str, Any]]:
    """Every listing in a search page, de-duplicated by ASIN. ``units`` None = Amazon shows no badge."""
    out, seen = [], set()
    for card in _CARD.split(page)[1:]:
        asin = re.search(r'data-asin="(\w{10})"', card)
        heads = [_text(h) for h in re.findall(r"<h2[^>]*>(.*?)</h2>", card, re.S)]
        title = max(heads, key=len, default="")
        if not asin or not title or asin.group(1) in seen:
            continue
        seen.add(asin.group(1))
        bought = _BOUGHT.search(card)
        units = (int(round(float(bought.group(1).replace(",", ""))
                           * {"": 1, "K": 1e3, "M": 1e6}[bought.group(2).upper()])) if bought else None)
        out.append({"asin": asin.group(1), "title": title[:140], "units": units, "price": _price(card),
                    "url": f"{BASE}/dp/{asin.group(1)}"})
    return out


def summarize(keyword: str, listings: List[Dict[str, Any]]) -> Dict[str, Any]:
    match = [x for x in listings if title_matches(keyword, x["title"])]
    sold = sorted((x for x in match if x["units"]), key=lambda x: x["units"], reverse=True)
    prices = [x["price"] for x in match if x["price"]]
    return {
        "keyword": keyword,
        "listings": len(listings),
        "matched": len(match),
        "low_sample": len(match) < MIN_MATCHES,
        "units_month_top10": sum(x["units"] for x in sold[:10]),
        "sellers_1k": sum(1 for x in sold if x["units"] >= 1000),
        "median_price": round(statistics.median(prices), 2) if prices else None,
        "top": sold[:3],
        "status": LIVE,
    }


def parse_bestsellers(page: str) -> List[Dict[str, Any]]:
    out = []
    for block in re.split(r'(?=<div id="gridItemRoot")', page)[1:]:
        rank = re.search(r'zg-bdg-text">#(\d+)<', block)
        asin = re.search(r'data-asin="(\w{10})"', block)
        title = re.search(r'<img alt="([^"]+)"', block)
        if rank and asin and title:
            out.append({"asin": asin.group(1), "rank": int(rank.group(1)),
                        "title": html.unescape(title.group(1)).strip()[:140], "price": _price(block)})
    return out


class AmazonDemandScraper:
    def __init__(self, timeout: float = 25.0, session: Optional[requests.Session] = None):
        self.timeout = timeout
        self.session = session or requests.Session()

    def _get(self, path: str, params: Optional[Dict[str, str]] = None) -> str:
        time.sleep(random.uniform(1.5, 3.0))  # polite pacing
        try:
            resp = self.session.get(BASE + path, params=params, headers=HEADERS, timeout=self.timeout)
        except requests.RequestException as exc:
            raise NoLiveDataError(SOURCE, f"sin conexión con Amazon: {type(exc).__name__}") from exc
        if resp.status_code != 200:
            raise NoLiveDataError(SOURCE, f"Amazon rechazó a esta máquina (HTTP {resp.status_code}); se reintenta en la próxima corrida")
        return resp.text

    def measure(self, keyword: str) -> Dict[str, Any]:
        listings = parse_search(self._get("/s", {"k": keyword}))
        if not listings:  # robot check or page change; "no results" also shows padded listings
            raise NoLiveDataError(SOURCE, "Amazon pidió verificación a esta máquina (o cambió su página); se reintenta en la próxima corrida")
        result = summarize(keyword, listings)
        logger.info("[Amazon] '%s': %d/%d coinciden, al menos %s uds/mes en el top 10", keyword,
                    result["matched"], result["listings"], f"{result['units_month_top10']:,}")
        return result

    def bestsellers(self, department: str) -> List[Dict[str, Any]]:
        items = parse_bestsellers(self._get(f"/gp/bestsellers/{department}"))
        if not items:
            raise NoLiveDataError(SOURCE, f"Best Sellers '{department}' sin productos legibles")
        return items


def load_snapshots(data_dir: Path) -> Dict[str, Any]:
    try:
        state = json.loads((Path(data_dir) / "amazon_bestsellers.json").read_text(encoding="utf-8"))
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def update_bestsellers(data_dir: Path, scraper: Any, now: Optional[float] = None) -> Dict[str, Any]:
    """Refresh stale departments (current -> previous). A refusal stops the loop and is reported, not raised."""
    now = now if now is not None else time.time()
    state, ok, error = load_snapshots(data_dir), 0, None
    for dept in DEPARTMENTS:
        old = state.get(dept) or {}
        if now - old.get("ts", 0) < SNAPSHOT_HOURS * 3600:
            continue
        try:
            items = scraper.bestsellers(dept)
        except NoLiveDataError as exc:
            error = exc.reason
            logger.warning("[Amazon] %s", exc)
            break  # do not insist with the other departments
        ok += 1
        state[dept] = {"ts": now, "at": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(now)), "items": items,
                       "prev_at": old.get("at"), "prev": {x["asin"]: x["rank"] for x in old.get("items") or []}}
    if ok:
        (Path(data_dir) / "amazon_bestsellers.json").write_text(
            json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"state": state, "ok": ok, "error": error}


def discoveries(state: Dict[str, Any], limit: int = 12) -> List[Dict[str, Any]]:
    """Products that entered a top 30 or climbed >= CLIMB_AT between two real snapshots, best climb first."""
    rows, seen = [], set()
    for dept, snap in state.items():
        prev = snap.get("prev") or {}
        if not prev:  # first snapshot: nothing to compare against yet
            continue
        for x in snap["items"]:
            before = prev.get(x["asin"])
            climb = (before if before is not None else 31) - x["rank"]
            if (climb < (CLIMB_AT if before is not None else 1) or x["asin"] in seen or x["price"] is None
                    or not PRICE_RANGE[0] <= x["price"] <= PRICE_RANGE[1]):
                continue
            seen.add(x["asin"])
            rows.append({**x, "department": DEPARTMENTS.get(dept, dept), "rank_prev": before, "climb": climb,
                         "at": snap["at"], "prev_at": snap.get("prev_at"), "url": f"{BASE}/dp/{x['asin']}"})
    rows.sort(key=lambda r: r["climb"], reverse=True)
    return rows[:limit]
