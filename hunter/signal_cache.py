"""Dated cache of real measurements (data/signals_cache.json), shared by PC and cloud through git.

Same policy as Google Trends: reuse a measurement younger than FRESH_HOURS; if the source refuses, show the
last real one (<= MAX_DAYS, with its date); otherwise fail honestly. After FAILS_TO_PAUSE refusals in a row
the source is left alone for the rest of the run. ``report`` counts what each source did in THIS run.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Union

from hunter.provenance import NoLiveDataError

FRESH_HOURS = 20
MAX_DAYS = 7
FAILS_TO_PAUSE = 2


class SignalCache:
    def __init__(self) -> None:
        self.entries: Dict[str, Dict[str, Any]] = {}
        self.report: Dict[str, Dict[str, Any]] = {}
        self._streak: Dict[str, int] = {}

    def note(self, source: str, outcome: str, reason: Optional[str] = None) -> None:
        """outcome: live | cached | fallback (refused, older real data used) | failed | off"""
        row = self.report.setdefault(source, {"live": 0, "cached": 0, "fallback": 0, "failed": 0, "off": 0, "reason": None})
        row[outcome] += 1
        if reason:
            row["reason"] = reason

    def measure(self, source: str, keyword: str, fetch: Callable[[str], Dict[str, Any]]) -> Dict[str, Any]:
        key = f"{source}|{keyword.lower().strip()}"
        cached = self.entries.get(key)
        age = time.time() - (cached or {}).get("_measured_ts", 0)
        if cached and age <= FRESH_HOURS * 3600:
            self.note(source, "cached")
            return dict(cached, _cached=True)
        try:
            result = self._fetch(source, keyword, fetch)
        except NoLiveDataError:
            if cached and age <= MAX_DAYS * 86400:
                self.note(source, "fallback")
                return dict(cached, _cached=True)
            raise
        if (result.get("comparable") is False and cached and cached.get("comparable") is not False
                and age <= MAX_DAYS * 86400):  # an emergency reader never replaces a comparable measurement
            self.note(source, "fallback")
            return dict(cached, _cached=True)
        self.entries[key] = dict(result, _measured_ts=time.time(),
                                 _measured_at=time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()))
        return dict(self.entries[key])

    def _fetch(self, source: str, keyword: str, fetch: Callable[[str], Dict[str, Any]]) -> Dict[str, Any]:
        if self._streak.get(source, 0) >= FAILS_TO_PAUSE:
            raise NoLiveDataError(source, "la fuente no está respondiendo: no se insiste en esta corrida")
        try:
            result = fetch(keyword)
        except Exception as exc:  # refusal, or a parsing bug after a page change: never fabricate
            reason = exc.reason if isinstance(exc, NoLiveDataError) else f"error inesperado: {type(exc).__name__}"
            self._streak[source] = self._streak.get(source, 0) + 1
            self.note(source, "failed", reason)
            raise NoLiveDataError(source, reason) from exc
        self._streak[source] = 0
        self.note(source, "live")
        return result

    def load(self, path: Union[str, Path]) -> None:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            self.entries = {k: v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}
        except (OSError, ValueError):
            self.entries = {}

    def save(self, path: Union[str, Path]) -> None:
        cutoff = time.time() - MAX_DAYS * 86400
        keep = {k: v for k, v in sorted(self.entries.items()) if v.get("_measured_ts", 0) >= cutoff}
        Path(path).write_text(json.dumps(keep, ensure_ascii=False, indent=1), encoding="utf-8")
