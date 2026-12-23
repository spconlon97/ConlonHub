import io
import json
import re
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from app.modules.tradingbot.strategy import cli
from app.modules.tradingbot.strategy.prices import (
    Bar,
    PriceImportError,
    SqlitePriceRepository,
    parse_bars_csv,
)


TRADINGVIEW = """time,open,high,low,close,Volume
2026-12-01T00:00:00Z,2600.5,2610.0,2595.0,2605.25,1200
2026-12-02T00:00:00Z,2605.25,2620,2601,2618,900
"""

MT5 = "<DATE>\t<TIME>\t<OPEN>\t<HIGH>\t<LOW>\t<CLOSE>\t<TICKVOL>\n" \
      "2026.12.01\t00:00:00\t2600.50\t2610.00\t2595.00\t2605.25\t1200\n" \
      "2026.12.02\t00:00:00\t2605.25\t2620.00\t2601.00\t2618.00\t900\n"

UNIX = "time;open;high;low;close\n1764547200;2600.5;2610;2595;2605.25\n"

SPLIT = "Date,Time,Open,High,Low,Close\n2026-12-01,13:00,2600.5,2610,2595,2605.25\n"


class ParseTests(unittest.TestCase):
    def test_tradingview_export(self):
        bars = parse_bars_csv(TRADINGVIEW)
        self.assertEqual(len(bars), 2)
        self.assertEqual(bars[0], Bar(
            time=datetime(2026, 12, 1, tzinfo=timezone.utc),
            open=Decimal("2600.5"), high=Decimal("2610.0"),
            low=Decimal("2595.0"), close=Decimal("2605.25"),
        ))

    def test_mt5_tab_export_with_separate_date_and_time(self):
        bars = parse_bars_csv(MT5)
        self.assertEqual(bars[1].time, datetime(2026, 12, 2, tzinfo=timezone.utc))
        self.assertEqual(bars[1].close, Decimal("2618.00"))

    def test_unix_seconds_and_semicolons(self):
        bars = parse_bars_csv(UNIX)
        self.assertEqual(bars[0].time, datetime(2025, 12, 1, tzinfo=timezone.utc))

    def test_date_and_time_columns(self):
        self.assertEqual(
            parse_bars_csv(SPLIT)[0].time,
            datetime(2026, 12, 1, 13, 0, tzinfo=timezone.utc),
        )

    def test_rows_are_sorted_and_duplicates_keep_the_last(self):
        text = "time,open,high,low,close\n" \
               "2026-12-02,2,3,1,2\n2026-12-01,1,2,0.5,1.5\n2026-12-02,2,4,1,3\n"
        bars = parse_bars_csv(text)
        self.assertEqual([b.close for b in bars], [Decimal("1.5"), Decimal("3")])

    def test_rejects_bad_files(self):
        bad = {
            "empty": "",
            "no close": "time,open,high,low\n2026-12-01,1,2,0.5\n",
            "bad number": "time,open,high,low,close\n2026-12-01,1,2,x,1\n",
            "high below close": "time,open,high,low,close\n2026-12-01,1,1.2,0.5,1.5\n",
            "low above open": "time,open,high,low,close\n2026-12-01,1,2,1.1,1.5\n",
            "negative": "time,open,high,low,close\n2026-12-01,-1,2,-2,1\n",
            "bad date": "time,open,high,low,close\nyesterday,1,2,0.5,1.5\n",
            "header only": "time,open,high,low,close\n",
        }
        for name, text in bad.items():
            with self.assertRaises(PriceImportError, msg=name):
                parse_bars_csv(text)

    def test_error_names_the_line(self):
        text = "time,open,high,low,close\n2026-12-01,1,2,0.5,1.5\n2026-12-02,1,2,x,1\n"
        with self.assertRaisesRegex(PriceImportError, "line 3"):
            parse_bars_csv(text)


class RepositoryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.path = Path(self._tmp.name) / "market_prices.db"
        self.repo = SqlitePriceRepository(self.path)

    def tearDown(self):
        self._tmp.cleanup()

    def test_import_and_read_back(self):
        result = self.repo.import_bars("XAU-USD", "D1", parse_bars_csv(TRADINGVIEW))
        self.assertEqual(result, {"symbol": "XAU-USD", "timeframe": "D1", "imported": 2, "total": 2})
        bars = self.repo.bars("XAU-USD", "D1")
        self.assertEqual([b.close for b in bars], [Decimal("2605.25"), Decimal("2618")])

    def test_reimport_replaces_matching_bars(self):
        self.repo.import_bars("XAU-USD", "D1", parse_bars_csv(TRADINGVIEW))
        changed = TRADINGVIEW.replace("2618", "2619")
        self.repo.import_bars("XAU-USD", "D1", parse_bars_csv(changed))
        bars = self.repo.bars("XAU-USD", "D1")
        self.assertEqual(len(bars), 2)
        self.assertEqual(bars[-1].close, Decimal("2619"))

    def test_series_are_separate(self):
        self.repo.import_bars("XAU-USD", "D1", parse_bars_csv(TRADINGVIEW))
        self.repo.import_bars("XAU-USD", "H1", parse_bars_csv(UNIX))
        self.assertEqual(len(self.repo.bars("XAU-USD", "H1")), 1)
        self.assertEqual(self.repo.series(), [
            {"symbol": "XAU-USD", "timeframe": "D1", "bars": 2,
             "first": "2026-12-01T00:00:00+00:00", "last": "2026-12-02T00:00:00+00:00"},
            {"symbol": "XAU-USD", "timeframe": "H1", "bars": 1,
             "first": "2025-12-01T00:00:00+00:00", "last": "2025-12-01T00:00:00+00:00"},
        ])

    def test_symbol_and_timeframe_are_validated(self):
        bars = parse_bars_csv(TRADINGVIEW)
        for symbol, timeframe in (("xau usd", "D1"), ("XAU-USD", "1 day"), ("", "D1")):
            with self.assertRaises(PriceImportError):
                self.repo.import_bars(symbol, timeframe, bars)


class CliTests(unittest.TestCase):
    def test_import_and_list(self):
        with TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "xau.csv"
            csv_path.write_text(TRADINGVIEW, encoding="utf-8")
            db = Path(tmp) / "p.db"
            out = io.StringIO()
            with redirect_stdout(out):
                code = cli.main(["--database", str(db), "--import", str(csv_path), "--timeframe", "D1"])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out.getvalue())["imported"], 2)

            out = io.StringIO()
            with redirect_stdout(out):
                cli.main(["--database", str(db), "--series"])
            self.assertEqual(json.loads(out.getvalue())["series"][0]["bars"], 2)

    def test_utf16_mt5_export(self):
        with TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "XAUUSD_Daily.csv"
            csv_path.write_bytes(MT5.encode("utf-16"))
            out = io.StringIO()
            with redirect_stdout(out):
                code = cli.main(["--database", str(Path(tmp) / "p.db"), "--import", str(csv_path)])
            self.assertEqual(code, 0, out.getvalue())
            self.assertEqual(json.loads(out.getvalue())["imported"], 2)

    def test_bad_file_reports_error(self):
        with TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "bad.csv"
            csv_path.write_text("nonsense", encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out):
                code = cli.main(["--database", str(Path(tmp) / "p.db"), "--import", str(csv_path)])
            self.assertEqual(code, 1)
            self.assertFalse(json.loads(out.getvalue())["ok"])


class NoNetworkTests(unittest.TestCase):
    def test_strategy_package_has_no_network_imports(self):
        package = Path(__file__).resolve().parents[1] / "app" / "modules" / "tradingbot" / "strategy"
        pattern = re.compile(
            r"^\s*(from|import)\s+(socket|urllib|http|requests|httpx|aiohttp|websocket)",
            re.MULTILINE,
        )
        for path in package.glob("*.py"):
            self.assertIsNone(pattern.search(path.read_text("utf-8")), path.name)


if __name__ == "__main__":
    unittest.main()
