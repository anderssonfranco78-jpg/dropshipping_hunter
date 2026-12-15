"""The Hub's published metrics (fuente=multi_account_hub) are never overwritten by the Hunter's fallback probe."""

import datetime
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from hunter import social_centinela as sc


def _write(path, updated_at, fuente="multi_account_hub"):
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"fuente": fuente, "updated_at": updated_at,
                   "businesses": [{"id": "steamfur-pro", "cluster_canales": {"youtube_shorts": {"reproducciones_totales": 12}}}]}, f)


class TestHubSnapshotWins(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        self.path = os.path.join(self.dir, "cuentas_metricas.json")

    def test_fresh_hub_snapshot_is_kept_untouched(self):
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        _write(self.path, now)
        before = open(self.path, encoding="utf-8").read()
        with mock.patch.object(sc, "probe_single_channel") as probe:
            out = sc.run_social_centinela(self.dir, probe_live=True)
        probe.assert_not_called()
        self.assertEqual(out["fuente"], "multi_account_hub")
        self.assertEqual(open(self.path, encoding="utf-8").read(), before)

    def test_stale_hub_snapshot_is_refreshed_by_fallback(self):
        old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=48)).isoformat()
        _write(self.path, old)
        out = sc.run_social_centinela(self.dir, probe_live=False)
        self.assertNotIn("fuente", out)
        self.assertEqual(len(out["businesses"]), 9)

    def test_fallback_catalog_matches_real_channels(self):
        steam = next(b for b in sc.CANONICAL_9_BUSINESSES if b["id"] == "steamfur-pro")
        self.assertIn("UCpJo7z99cTA1DFC36nK0Zng", steam["cluster_canales"]["youtube_shorts"]["canal_url"])
        handles = {b["cluster_canales"]["instagram_reels"]["handle"] for b in sc.CANONICAL_9_BUSINESSES}
        self.assertIn("@spinereliefpro.us", handles)
        self.assertFalse(any("_us" in h for h in handles))


if __name__ == "__main__":
    unittest.main()
