import tempfile
import unittest
from datetime import date
from pathlib import Path
import pandas as pd
from audit.shadow_archive import supplement, COLS


class ShadowArchiveTests(unittest.TestCase):
    def test_preserves_primary_and_recovers_only_completed_missing_bars(self):
        raw = pd.DataFrame([
            ["2026-11-27T15:30:00Z", "META", 100, 101, 99, 100, 100],
        ], columns=COLS)
        archived = pd.DataFrame([
            ["2026-11-27T15:30:00Z", "META", 105, 106, 104, 105, 100],
            ["2026-11-27T15:35:00Z", "META", 100, 101, 99, 100, 100],
            ["2026-11-27T15:40:00Z", "META", 100, 101, 99, 100, 100],
            ["2026-11-27T15:35:00Z", "QQQ", 100, 101, 99, 100, 0],
        ], columns=COLS)
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "entry-20261127T154201000000Z-01234567.csv.gz"
            archived.to_csv(file, index=False, compression="gzip")
            result, info = supplement(raw, [file], timezone_name="America/New_York",
                                      relevant_dates=[date(2026, 11, 27)])
        self.assertEqual(len(result), 2)
        self.assertEqual(result.iloc[0]["close"], 100)
        self.assertEqual(info["bars_added"], 1)
        self.assertEqual(info["bars_added_by_date"], {"2026-11-27": 1})

if __name__ == "__main__":
    unittest.main()
