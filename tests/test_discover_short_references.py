import unittest
from unittest.mock import patch

import requests
from analysis.short_side import scanner_short_references


class DiscoverShortReferences(unittest.TestCase):
    @patch.dict("os.environ", {"POLYGON_API_KEY": "fixture"})
    @patch("analysis.short_side._saved_scanner_short_references")
    @patch("requests.get")
    def test_newest_per_ticker_and_zero_are_preserved(self, get, saved):
        saved.return_value = {"APUS": {"volume_date": "2026-11-27"}, "OTHER": {}}
        get.return_value.json.return_value = {"results": [
            {"ticker": "APUS", "settlement_date": "2026-11-13", "short_interest": 17472},
            {"ticker": "APUS", "settlement_date": "2026-10-30", "short_interest": 18244},
            {"ticker": "OTHER", "settlement_date": "2026-11-13", "short_interest": 0}]}
        rows = scanner_short_references(["APUS", "OTHER"])
        self.assertEqual(rows["APUS"], {"interest_date": "2026-11-13", "interest_shares": 17472,
                                        "volume_date": "2026-11-27"})
        self.assertEqual(rows["OTHER"]["interest_shares"], 0)
        self.assertEqual(get.call_args.kwargs["params"]["ticker.any_of"], "APUS,OTHER")

    @patch.dict("os.environ", {"POLYGON_API_KEY": "fixture"})
    @patch("analysis.short_side._saved_scanner_short_references")
    @patch("requests.get")
    def test_failed_provider_preserves_independent_record(self, get, saved):
        saved.return_value = {"APUS": {"volume_date": "2026-11-27"}}
        get.side_effect = requests.Timeout("fixture timeout")
        with self.assertLogs("analysis.short_side"):
            row = scanner_short_references(["APUS"])["APUS"]
        self.assertIn("interest_error", row)
        self.assertEqual(row["volume_date"], "2026-11-27")
        self.assertNotIn("interest_shares", row)
