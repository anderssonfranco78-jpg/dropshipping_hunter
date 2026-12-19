"""Meta Ad Library through the official Graph API (``/ads_archive``, META_GRAPH_ACCESS_TOKEN).

LIMIT SET BY META, not by this code (developers.facebook.com/docs/graph-api/reference/ads_archive, read
2026-12-19): ads that reached no EU location are only returned if they are about social issues, elections or
politics. So for ordinary products the API only shows US ads that ALSO ran in the EU. Consequences:
- a count is a floor ("at least N"), flagged ``partial``, informative, and never used in any score;
- zero results mean "Meta does not show them here", NOT "no competition" -> NoLiveDataError, never a 0.
The full US list exists only on the website: https://www.facebook.com/ads/library/ (manual check).
The old website endpoint this module used is blocked (403) and is no longer called. ``offline_mode`` keeps
the dev/test fixtures.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import requests

from hunter.provenance import LIVE, NoLiveDataError
from hunter.scrapers.base import BaseScraper

logger = logging.getLogger("hunter.scrapers.meta_ad_library")


class MetaAdLibraryScraper(BaseScraper):
    """Headless scraper for Meta Ad Library to measure competitor scaling footprint."""

    BASE_URL = "https://www.facebook.com/ads/library/"
    API_URL = "https://graph.facebook.com/v27.0/ads_archive"
    OFF_REASON = ("falta META_GRAPH_ACCESS_TOKEN. Aun con token, Meta solo entrega anuncios de EE. UU. que "
                  "también salieron en la Unión Europea; la lista completa solo se ve en su web")

    def __init__(
        self,
        timeout: float = 12.0,
        max_retries: int = 3,
        backoff_factor: float = 1.5,
        offline_mode: bool = False,
    ):
        super().__init__(
            name="MetaAdLibraryScraper",
            timeout=timeout,
            max_retries=max_retries,
            backoff_factor=backoff_factor,
            offline_mode=offline_mode,
        )

    def analyze_scaling_footprint(
        self,
        query: str,
        country: str = "US",
        media_type: str = "video",
    ) -> Dict[str, Any]:
        """Audit Meta Ad Library for active ads and determine the scaling footprint.
        
        Scaling Score formula:
            Scaling Score = (Active Ads * 2.0) + (Video Creatives * 3.0) + (Days Active * 1.5)
            
        Tiers:
            1-3 active ads: "TESTING"
            4-14 active ads: "TRACTION"
            >= 15 active ads: "SCALING_WINNER"
        """
        if not self.offline_mode:
            return self._official(query, country)
        return self._evaluate_scaling_footprint(query, self._offline_fallback(fallback_key=query.lower().strip()))

    @property
    def configured(self) -> bool:
        return bool(os.environ.get("META_GRAPH_ACCESS_TOKEN", "").strip())

    def _official(self, query: str, country: str) -> Dict[str, Any]:
        token = os.environ.get("META_GRAPH_ACCESS_TOKEN", "").strip()
        if not token:
            raise NoLiveDataError(self.name, self.OFF_REASON)
        try:
            resp = self.session.request(
                "GET", self.API_URL, timeout=self.timeout, headers={"Authorization": f"Bearer {token}"},
                params={
                    "search_terms": query[:100], "ad_type": "ALL", "ad_active_status": "ACTIVE",
                    "ad_reached_countries": f'["{country}"]', "limit": 100,
                    # ad_snapshot_url is NOT requested on purpose: Meta embeds the access token in it
                    "fields": "id,page_name,ad_delivery_start_time",
                })
            body = resp.json()
        except (requests.RequestException, ValueError) as exc:
            raise NoLiveDataError(self.name, f"sin respuesta válida: {type(exc).__name__}") from exc
        if resp.status_code != 200 or "error" in body:
            err = body.get("error") or {}
            raise NoLiveDataError(self.name, (
                f"Meta rechazó la consulta (código {err.get('code')}/{err.get('error_subcode')}): "
                f"{err.get('error_user_msg') or err.get('message') or resp.status_code}")[:400])
        ads = body.get("data") or []
        if not ads:
            raise NoLiveDataError(self.name, "la API no muestra anuncios comerciales que solo salen en EE. UU. "
                                             "(0 resultados no significa 0 competencia)")
        now, days = datetime.now(timezone.utc), []
        for ad in ads:
            try:
                start = datetime.fromisoformat(str(ad.get("ad_delivery_start_time")).replace("Z", "+00:00"))
                days.append((now - (start if start.tzinfo else start.replace(tzinfo=timezone.utc))).days)
            except ValueError:
                pass
        return {
            "query": query, "partial": True, "status": LIVE,
            "active_ad_count": len(ads), "more": bool((body.get("paging") or {}).get("next")),
            "advertisers": len({ad.get("page_name") for ad in ads}),
            "max_days_active": max(days, default=None),
            "sample_ads": [{"page_name": ad.get("page_name"), "url": f"{self.BASE_URL}?id={ad.get('id')}"}
                           for ad in ads[:5]],
        }

    def _evaluate_scaling_footprint(
        self, query: str, payload: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Compute scaling score, active ad counts, and scale status from ad library payload."""
        ads = payload.get("data", {}).get("ads", [])
        active_ad_count = payload.get("active_ad_count", len(ads))
        video_creatives = payload.get("unique_video_creatives", max(1, int(active_ad_count * 0.75)))
        days_active = payload.get("max_days_active", 25)

        scaling_score = round(
            (active_ad_count * 2.0) + (video_creatives * 3.0) + (days_active * 1.5), 1
        )

        if active_ad_count >= 15:
            scale_status = "SCALING_WINNER"
        elif active_ad_count >= 4:
            scale_status = "TRACTION"
        else:
            scale_status = "TESTING"

        result = {
            "query": query,
            "active_ad_count": int(active_ad_count),
            "unique_video_creatives": int(video_creatives),
            "max_days_active": int(days_active),
            "scaling_score": scaling_score,
            "scale_status": scale_status,
            "sample_ads": ads[:5] if ads else [],
        }

        logger.info(
            f"[{self.name}] Footprint for '{query}': {active_ad_count} active ads -> Status: {scale_status} (Score: {scaling_score})"
        )
        return result

    def _offline_fallback(
        self,
        fallback_key: Optional[str] = None,
        url: Optional[str] = None,
        params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Provide deterministic mock payloads conforming to Meta Ad Library structures."""
        key = (fallback_key or "").lower()

        # Database of verified active competitor scaling footprints
        catalog = {
            "lumbar": {
                "active_ad_count": 38,
                "unique_video_creatives": 24,
                "max_days_active": 45,
                "ads": [
                    {"page_name": "BackRelief USA", "caption": "Decompress your spine with 24 pneumatic columns. 50% OFF today only."},
                    {"page_name": "ErgoHealth Store", "caption": "Truckers and drivers swear by this lumbar traction belt. Free worldwide shipping."},
                    {"page_name": "SpineFlex Tech", "caption": "Stop wasting $150 on useless pharmacy braces. Claim yours here."},
                ],
            },
            "traction": {
                "active_ad_count": 35,
                "unique_video_creatives": 22,
                "max_days_active": 42,
                "ads": [
                    {"page_name": "BackRelief USA", "caption": "Decompress your spine with 24 pneumatic columns. 50% OFF today only."},
                ],
            },
            "spine": {
                "active_ad_count": 38,
                "unique_video_creatives": 24,
                "max_days_active": 45,
                "ads": [
                    {"page_name": "BackRelief USA", "caption": "Decompress your spine with 24 pneumatic columns."},
                ],
            },
            "turbo": {
                "active_ad_count": 42,
                "unique_video_creatives": 28,
                "max_days_active": 35,
                "ads": [
                    {"page_name": "Apex Detailing Pro", "caption": "130k RPM Violent Turbo Blower. Ditch microfiber towels that scratch paint."},
                    {"page_name": "Tactical Gear Depot", "caption": "The pocket jet fan blowing 180 km/h wind. USB-C fast charge."},
                ],
            },
            "jet fan": {
                "active_ad_count": 42,
                "unique_video_creatives": 28,
                "max_days_active": 35,
                "ads": [
                    {"page_name": "Apex Detailing Pro", "caption": "130k RPM Violent Turbo Blower."},
                ],
            },
            "dental": {
                "active_ad_count": 48,
                "unique_video_creatives": 32,
                "max_days_active": 60,
                "ads": [
                    {"page_name": "SmileRestore Co", "caption": "Remove years of tartar and smoke stains in 5 minutes at home. Smart gum sensor."},
                    {"page_name": "DentiCare Direct", "caption": "Save $350 on dental cleanings. Only vibrates on hard calculus."},
                ],
            },
            "calculus": {
                "active_ad_count": 48,
                "unique_video_creatives": 32,
                "max_days_active": 60,
                "ads": [
                    {"page_name": "SmileRestore Co", "caption": "Remove years of tartar and smoke stains."},
                ],
            },
            "steam": {
                "active_ad_count": 29,
                "unique_video_creatives": 19,
                "max_days_active": 30,
                "ads": [
                    {"page_name": "Purrfect Care", "caption": "3-in-1 Steamy Pet Groomer. Peel off a sheet of fur with zero static."},
                ],
            },
            "pet brush": {
                "active_ad_count": 29,
                "unique_video_creatives": 19,
                "max_days_active": 30,
                "ads": [
                    {"page_name": "Purrfect Care", "caption": "3-in-1 Steamy Pet Groomer."},
                ],
            },
            "mop": {
                "active_ad_count": 12,
                "unique_video_creatives": 8,
                "max_days_active": 18,
                "ads": [
                    {"page_name": "HomeClean Essentials", "caption": "Self cleaning dual chamber mop with squeegee."},
                ],
            },
            "pillow": {
                "active_ad_count": 2,
                "unique_video_creatives": 1,
                "max_days_active": 5,
                "ads": [
                    {"page_name": "Velvet Living", "caption": "Cozy velvet aesthetic throw pillow."},
                ],
            },
            "glass": {
                "active_ad_count": 1,
                "unique_video_creatives": 1,
                "max_days_active": 4,
                "ads": [
                    {"page_name": "Artisan Tea Crafts", "caption": "Handblown borosilicate delicate teapot."},
                ],
            },
        }

        # Check for matching keyword in catalog
        for match_token, fixture in catalog.items():
            if match_token in key:
                return {
                    "status": "success",
                    "active_ad_count": fixture["active_ad_count"],
                    "unique_video_creatives": fixture["unique_video_creatives"],
                    "max_days_active": fixture["max_days_active"],
                    "data": {"ads": fixture["ads"]},
                }

        # Default fallback for unlisted queries (testing phase)
        return {
            "status": "success",
            "active_ad_count": 3,
            "unique_video_creatives": 2,
            "max_days_active": 7,
            "data": {"ads": [{"page_name": "Generic Merchant", "caption": f"Try {key} today!"}]},
        }
