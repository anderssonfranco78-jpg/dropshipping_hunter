"""Multi-source radar: YouTube API + page, Amazon demand, Shopping filter, Reddit/Meta credentials, live count.

No test touches the network: every HTTP session is a fake.
"""

import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from hunter.dashboard_data import build_health, live_sources
from hunter.hunter_engine import HunterEngine
from hunter.history import previous_bases
from hunter.market import buy_score, market_score, verdict
from hunter.provenance import CACHED, LIVE, NO_LIVE_DATA, SIGNALS, UNAVAILABLE, NoLiveDataError
from hunter.radar import radar_payload, run_radar
from hunter.scrapers import amazon_demand as amz
from hunter.scrapers.meta_ad_library import MetaAdLibraryScraper
from hunter.scrapers.reddit_demand import RedditDemandScraper
from hunter.scrapers.shopping_suggest import ShoppingSuggestScraper
from hunter.scrapers.youtube_shorts import YouTubeShortsScraper, extract_shorts, parse_accessibility
from hunter.signal_cache import SignalCache

SECRETS = ("YOUTUBE_API_KEY", "YT_API_KEY", "META_GRAPH_ACCESS_TOKEN", "REDDIT_CLIENT_ID", "REDDIT_CLIENT_SECRET")
YT = {"median_views_top10": 100_000, "max_views": 3_800_000, "over_1m": 1, "over_100k": 6}


def http(status=200, body=None, text=""):
    return MagicMock(status_code=status, text=text, json=MagicMock(return_value=body))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = patch.dict(os.environ, {k: "" for k in SECRETS})
        env.start(); self.addCleanup(env.stop)
        nap = patch("time.sleep"); nap.start(); self.addCleanup(nap.stop)


class TestYouTube(Base):
    def test_accessibility_text_of_the_new_page_format(self):
        self.assertEqual(parse_accessibility("Cute, fast brush #Shorts, 1.2 thousand views, 1 day ago - play Short"),
                         {"title": "Cute, fast brush #Shorts", "views": 1200, "age_days": 1})
        self.assertEqual(parse_accessibility("A, 20 million views, 2 months ago - play Short")["views"], 20_000_000)
        self.assertEqual(parse_accessibility("A, 853 views - play Short")["views"], 853)
        self.assertEqual(parse_accessibility("A, No views, 3 hours ago - play Short")["views"], 0)
        self.assertIsNone(parse_accessibility("A live stream"))

    def test_short_without_overlay_metadata_is_still_read(self):
        page = {"x": {"shortsLockupViewModel": {
            "accessibilityText": "Brush, 68 thousand views, 3 weeks ago - play Short",
            "onTap": {"innertubeCommand": {"reelWatchEndpoint": {"videoId": "abc"}}}}}}
        self.assertEqual(extract_shorts(page), [{"title": "Brush", "views": 68_000, "age_days": 21,
                                                 "url": "https://www.youtube.com/shorts/abc"}])

    PAGE = [{"title": "a", "views": 1000, "url": "https://www.youtube.com/shorts/a", "age_days": 30},
            {"title": "b", "views": 3000, "url": "https://www.youtube.com/shorts/b"}]

    def scraper(self, page, *api_replies):
        session = MagicMock()
        session.get.side_effect = list(api_replies)
        with patch.dict(os.environ, {"YOUTUBE_API_KEY": "clave-secreta"}):
            yt = YouTubeShortsScraper(session=session)
        yt._search = MagicMock(side_effect=page if isinstance(page, Exception) else
                               lambda q: [dict(x) for x in page])
        return yt, session

    @staticmethod
    def video(vid, views, duration="PT45S", **stats):
        return {"id": vid, "snippet": {"title": vid, "publishedAt": "2020-01-01T00:00:00Z"},
                "statistics": {"viewCount": str(views), **stats}, "contentDetails": {"duration": duration}}

    def test_api_gives_exact_figures_for_the_same_sample(self):
        yt, session = self.scraper(self.PAGE, http(body={"items": [self.video("a", 1042, likeCount="50")]}))
        r = yt.measure("cat brush")  # b is missing in the API reply: its page figure stays
        self.assertEqual((r["via"], r["comparable"], r["shorts_found"]), ("pagina+api", True, 2))
        self.assertEqual([x["views"] for x in r["top"]], [3000, 1042])
        self.assertEqual(r["likes_per_100_views"], round(5000 / 1042, 2))  # b has no likes: not counted as zero
        self.assertEqual(session.get.call_count, 1)  # no search quota spent
        for call in session.get.call_args_list:  # the key travels in a header, never in the URL
            self.assertNotIn("clave-secreta", str(call.args) + str(call.kwargs["params"]))

    def test_quota_exhausted_keeps_the_page_and_stops_asking(self):
        yt, session = self.scraper(self.PAGE, http(403, {"error": {"errors": [{"reason": "quotaExceeded"}]}}))
        with self.assertLogs("hunter.scrapers.youtube_shorts"):
            self.assertEqual(yt.measure("a")["via"], "pagina")
            self.assertEqual(yt.measure("b")["via"], "pagina")
        self.assertEqual(session.get.call_count, 1)
        self.assertIn("quotaExceeded", yt.api_error)

    def test_api_search_is_an_emergency_that_never_scores(self):
        yt, _ = self.scraper(NoLiveDataError("YouTubeShorts", "cambió su página"),
                             http(body={"items": [{"id": {"videoId": v}} for v in "ab"]}),
                             http(body={"items": [self.video("a", 9_000_000), self.video("b", 5, "PT3M59S")]}))
        r = yt.measure("cat brush")
        self.assertEqual((r["via"], r["comparable"], r["shorts_found"]), ("api", False, 1))  # long video dropped
        m = market_score(r, {"momentum_pct": 0.0, "low_volume": False})
        self.assertEqual((m["video_score"], m["crowding"], m["score"]), (None, None, 65))
        self.assertTrue(any("no puntúan" in x for x in m["reasons"]))

    def test_emergency_reader_never_replaces_a_comparable_measurement(self):
        c = SignalCache()
        c.measure("youtube", "x", lambda kw: {"v": "pagina", "comparable": True})
        c.entries["youtube|x"]["_measured_ts"] -= 2 * 86400
        self.assertEqual(c.measure("youtube", "x", lambda kw: {"v": "api", "comparable": False})["v"], "pagina")
        self.assertEqual(c.measure("youtube", "nuevo", lambda kw: {"v": "api", "comparable": False})["v"], "api")


def card(asin, title, bought=None, price="$19.99"):
    badge = f"<span> {bought} bought in past month</span>" if bought else ""
    return (f'<div data-asin="{asin}" data-component-type="s-search-result"><h2 class="a"><span>{title}</span></h2>'
            f'{badge}<span class="a-offscreen">{price}</span></div>')


class TestAmazon(Base):
    def test_only_matching_titles_count_as_demand(self):
        page = "<html>" + "".join([
            card("B000000001", "Steam Cat Brush 3 in 1", "2K+"), card("B000000002", "Cat Steamy Brushes", "1.5K+"),
            card("B000000003", "Cat Grooming Brush with Steam"), card("B000000004", "Stanley Tumbler", "70K+"),
            card("B000000001", "Steam Cat Brush 3 in 1", "2K+")])  # sponsored duplicate
        r = amz.summarize("steamy cat brush", amz.parse_search(page))
        self.assertEqual((r["listings"], r["matched"], r["units_month_top10"], r["low_sample"]), (4, 3, 3500, False))
        self.assertEqual(r["median_price"], 19.99)

    def test_word_matching(self):
        self.assertTrue(amz.title_matches("oil sprayer for cooking", "Cooking Oil Spray Bottle"))
        self.assertFalse(amz.title_matches("car vacuum", "Cart Vacuum Sealer"))

    def test_other_currency_is_ignored(self):
        self.assertIsNone(amz.parse_search(card("B000000001", "Cat brush", price="SVC61.59"))[0]["price"])

    def test_robot_page_is_an_honest_failure(self):
        session = MagicMock(); session.get.return_value = http(text="<html>Robot Check</html>")
        with self.assertRaises(NoLiveDataError):
            amz.AmazonDemandScraper(session=session).measure("cat brush")

    def test_discoveries_need_two_real_snapshots(self):
        def item(asin, rank, price=25.0):
            return {"asin": asin, "rank": rank, "title": asin, "price": price}
        scraper = MagicMock()
        scraper.bestsellers.return_value = [item("OLD", 20), item("SAME", 2)]
        first = amz.update_bestsellers(self.tmp, scraper, now=1_000_000)
        self.assertEqual((first["ok"], amz.discoveries(first["state"])), (len(amz.DEPARTMENTS), []))
        self.assertEqual(amz.update_bestsellers(self.tmp, scraper, now=1_003_600)["ok"], 0)  # still fresh
        scraper.bestsellers.return_value = [item("OLD", 5), item("SAME", 1), item("NEW", 10), item("PRICEY", 3, 400.0)]
        second = amz.update_bestsellers(self.tmp, scraper, now=1_000_000 + 21 * 3600)
        found = {x["asin"]: x["rank_prev"] for x in amz.discoveries(second["state"])}
        self.assertEqual(found, {"OLD": 20, "NEW": None})


class TestScoring(Base):
    def test_amazon_adjusts_but_never_creates_a_score(self):
        a = {"units_month_top10": 100_000, "matched": 20, "median_price": 20.0}
        self.assertEqual(buy_score(a), 90)
        self.assertIsNone(market_score(None, None, {"amazon": a})["score"])
        self.assertEqual(market_score(YT, None, {"amazon": a})["score"], 82)  # 0.8*80 + 0.2*90
        self.assertEqual(market_score(YT, None)["score"], 80)

    def test_missing_badges_are_not_read_as_zero_sales(self):
        for a in ({"units_month_top10": 0, "matched": 6}, {"units_month_top10": 9000, "matched": 1, "low_sample": True}):
            self.assertIsNone(buy_score(a))
            self.assertEqual(market_score(YT, None, {"amazon": a})["score"], 80)

    def test_shopping_reddit_and_meta_only_explain(self):
        m = market_score(YT, None, {"shopping": {"suggestions": 0}, "reddit": {"posts_year": 3, "upvotes": 900},
                                    "meta": {"active_ad_count": 7}})
        self.assertEqual(m["score"], 80)
        self.assertTrue(any("nadie busca" in r for r in m["reasons"]))
        self.assertTrue(any("al menos 7" in r for r in m["reasons"]))


class TestMissingDataNeverPauses(Base):
    def test_runs_without_market_data_do_not_pause_a_store_product(self):
        self.assertEqual(verdict("WINNER", None, True, ["VIGILAR", "VIGILAR"])["code"], "MANTENER")
        self.assertEqual(verdict("WINNER", 30, True, ["VIGILAR", "VIGILAR"])["code"], "PAUSAR")
        self.assertEqual(verdict("DISQUALIFIED", None, True, [])["code"], "PAUSAR")

    def test_unmeasured_runs_are_skipped_in_history(self):
        runs = [{"products": {"p": {"base": "VIGILAR", "market": None}}},
                {"products": {"p": {"base": "LANZAR", "market": 80}}},
                {"products": {"p": {"base": "DESCARTAR", "market": None}}}]
        self.assertEqual(previous_bases(runs, "p"), ["LANZAR", "DESCARTAR"])


class TestCredentialSources(Base):
    def test_without_credentials_nothing_is_requested(self):
        for scraper in (RedditDemandScraper(session=MagicMock()), MetaAdLibraryScraper()):
            scraper.session = MagicMock()
            self.assertFalse(scraper.configured)
            with self.assertRaises(NoLiveDataError):
                (getattr(scraper, "measure", None) or scraper.analyze_scaling_footprint)("cat brush")
            self.assertEqual(scraper.session.method_calls, [])

    def test_reddit_oauth_summary(self):
        with patch.dict(os.environ, {"REDDIT_CLIENT_ID": "i", "REDDIT_CLIENT_SECRET": "s"}):
            r = RedditDemandScraper(session=MagicMock())
        r.session.request.side_effect = [http(body={"access_token": "t"}), http(body={"data": {"children": [
            {"data": {"title": "a", "score": 5, "num_comments": 2, "permalink": "/r/x/1"}},
            {"data": {"title": "b", "score": 50, "num_comments": 3, "permalink": "/r/x/2"}}]}})]
        out = r.measure("cat brush")
        self.assertEqual((out["posts_year"], out["upvotes"], out["comments"], out["top"][0]["title"]), (2, 55, 5, "b"))

    def meta(self, response):
        scraper = MetaAdLibraryScraper()
        scraper.session = MagicMock()
        scraper.session.request.return_value = response
        with patch.dict(os.environ, {"META_GRAPH_ACCESS_TOKEN": "token-secreto"}):
            return scraper.analyze_scaling_footprint("cat brush"), scraper.session.request.call_args

    def test_meta_count_is_a_partial_floor_and_token_stays_out_of_the_url(self):
        out, call = self.meta(http(body={"data": [{"id": "1", "page_name": "A"}, {"id": "2", "page_name": "A"}]}))
        self.assertEqual((out["partial"], out["active_ad_count"], out["advertisers"], out["max_days_active"]), (True, 2, 1, None))
        self.assertNotIn("token-secreto", str(call.args) + str(call.kwargs["params"]))

    def test_meta_zero_and_permission_errors_are_explained_not_zero(self):
        with self.assertRaises(NoLiveDataError) as zero:
            self.meta(http(body={"data": []}))
        self.assertIn("no significa 0 competencia", str(zero.exception))
        with self.assertRaises(NoLiveDataError) as denied:
            self.meta(http(400, {"error": {"code": 10, "error_subcode": 2332002, "message": "sin permiso"}}))
        self.assertIn("10/2332002", str(denied.exception))

    def test_shopping_counts_matching_phrases(self):
        session = MagicMock()
        session.get.return_value = http(body=["cat brush", ["cat brush for shedding", "dog bed"], []])
        self.assertEqual(ShoppingSuggestScraper(session=session).measure("cat brush")["suggestions"], 1)


class TestSignalCache(Base):
    def test_fresh_reuse_then_dated_fallback_then_honest_failure(self):
        c = SignalCache()
        fetch = MagicMock(return_value={"v": 1})
        self.assertNotIn("_cached", c.measure("amazon", "Cat Brush", fetch))
        self.assertTrue(c.measure("amazon", "cat brush ", fetch)["_cached"])
        self.assertEqual(fetch.call_count, 1)
        fetch.side_effect = NoLiveDataError("x", "503")
        entry = c.entries["amazon|cat brush"]
        entry["_measured_ts"] = time.time() - 3 * 86400
        self.assertTrue(c.measure("amazon", "cat brush", fetch)["_cached"])
        entry["_measured_ts"] = time.time() - 8 * 86400
        with self.assertRaises(NoLiveDataError):
            c.measure("amazon", "cat brush", fetch)
        self.assertEqual(c.report["amazon"], {"live": 1, "cached": 1, "fallback": 1, "failed": 2, "off": 0, "reason": "503"})

    def test_source_is_left_alone_after_two_refusals_and_bugs_never_escape(self):
        c = SignalCache()
        fetch = MagicMock(side_effect=KeyError("html cambió"))
        for kw in "abcd":
            with self.assertRaises(NoLiveDataError):
                c.measure("amazon", kw, fetch)
        self.assertEqual(fetch.call_count, 2)

    def test_roundtrip_and_broken_file(self):
        c, path = SignalCache(), self.tmp / "c.json"
        c.measure("youtube", "x", lambda kw: {"v": 1})
        c.save(path)
        again = SignalCache(); again.load(path)
        self.assertEqual(again.entries, c.entries)
        path.write_text("<<<<<<< conflicto", encoding="utf-8")
        again.load(path)
        self.assertEqual(again.entries, {})


class TestIntegration(Base):
    def engine(self):
        e = HunterEngine(youtube=True, demand=True)
        e.GOOGLE_GAP_SEC = (0.0, 0.0)
        e.trends_scraper.get_trend_analysis = MagicMock(return_value={"momentum_pct": 5.0, "status": LIVE})
        e.youtube_scraper.measure = MagicMock(return_value=dict(YT))
        e.amazon_scraper.measure = MagicMock(return_value={"units_month_top10": 10_000, "matched": 9})
        e.shopping_scraper.measure = MagicMock(side_effect=NoLiveDataError("s", "HTTP 500"))
        return e

    def test_products_status_and_health_count(self):
        from hunter.audit_engine import AuditEngine
        from hunter.user_products import product_to_candidate
        from tests.test_user_products import TODAY, product

        e = self.engine()
        cands = e.harvest_products([product_to_candidate(product(id=i), today=TODAY) for i in ("a", "b", "c")])
        self.assertEqual([c.data_status["amazon"] for c in cands], [LIVE, CACHED, CACHED])  # same keyword: 1 request
        self.assertEqual(cands[0].data_status["shopping"], NO_LIVE_DATA)
        self.assertEqual((cands[0].data_status["reddit"], cands[0].data_status["meta"]), (UNAVAILABLE, UNAVAILABLE))
        h = build_health([AuditEngine().audit_candidate(c) for c in cands], False, source_report=e.signals.report)
        states = {x["id"]: x["state"] for x in h["live_sources"]["detail"]}
        self.assertEqual(states, {"trends": "viva", "youtube": "viva", "amazon": "viva", "shopping": "caida",
                                  "reddit": "apagada", "meta": "apagada", "tiktok": "apagada", "freight": "apagada"})
        self.assertEqual((h["live_sources"]["responding"], h["live_sources"]["total"]), (3, 8))
        self.assertEqual(h["alerts_red"], [])
        self.assertEqual(len(h["alerts_yellow"]), 1)  # one line for the source, not one per product
        self.assertIn("HTTP 500", h["alerts_yellow"][0])

    def test_offline_never_measures_demand(self):
        e = HunterEngine(offline_mode=True, youtube=True, demand=True)
        self.assertEqual(e.demand_sources(), [])

    def test_reused_measurement_is_not_reported_as_live(self):
        ls = live_sources({"amazon": {"live": 0, "cached": 9, "failed": 0}}, {s: {} for s in SIGNALS})
        self.assertEqual((ls["live_now"], ls["cached"], ls["responding"]), (0, 1, 1))

    def test_refused_source_with_older_real_data_is_fallback_not_responding(self):
        ls = live_sources({"amazon": {"failed": 2, "fallback": 9, "reason": "HTTP 503"}}, {s: {} for s in SIGNALS})
        row = next(x for x in ls["detail"] if x["id"] == "amazon")
        fresh = live_sources({"amazon": {"failed": 2, "cached": 9}}, {s: {} for s in SIGNALS})
        self.assertEqual((fresh["fallback"], fresh["down"]), (1, 0))  # same when the stored data is from today
        self.assertEqual((row["state"], row["reason"], ls["fallback"], ls["responding"]), ("respaldo", "HTTP 503", 1, 0))

    def test_radar_stores_demand_and_survives_a_dead_source(self):
        (self.tmp / "radar_ideas.json").write_text(json.dumps({"ideas": [
            {"id": "i", "name": "I", "video_keyword": "cat brush", "trends_keyword": "cat brush"}]}), encoding="utf-8")
        e = self.engine()
        run_radar(self.tmp, e.trends_scraper, e.youtube_scraper, rising_per_run=0, demand_fn=e.measured,
                  demand_sources=e.demand_sources())
        row = radar_payload(self.tmp)[0]
        self.assertEqual(list(row["demand"]), ["amazon"])
        self.assertEqual(row["market"]["buy_score"], 65)


class TestSummary(Base):
    def test_sources_header_and_old_files(self):
        from scripts.actualizar_ahora import source_lines
        health = {"live_sources": live_sources({"amazon": {"live": 3}, "youtube": {"failed": 2, "reason": "HTTP 429"}},
                                               {s: {} for s in SIGNALS})}
        text = "\n".join(source_lines(health))
        self.assertIn("Fuentes: 1 de 8 respondiendo", text)
        self.assertIn("HTTP 429", text)
        self.assertEqual(source_lines({}), [])


if __name__ == "__main__":
    unittest.main()
