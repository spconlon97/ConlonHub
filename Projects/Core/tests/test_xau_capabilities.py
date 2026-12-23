import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app.core.capabilities import builtin
from app.core.capabilities.builtin import build_capability_registry, choose_xau_timeframe
from app.core.capabilities.models import CapabilityAccess
from app.modules.tradingbot.strategy.prices import SqlitePriceRepository
from tests.test_xau_strategy import bars_from_closes


def synthetic_bars(n=80):
    # Synthetic, not market data: a slow rise with a dip.
    closes = [2600 - 4 * i for i in range(20)] + [2520 + 3 * i for i in range(n - 20)]
    return bars_from_closes(closes)


class StrategyCapabilityTests(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.repo = SqlitePriceRepository(Path(self._tmp.name) / "p.db")
        patcher = patch.object(builtin, "get_price_repository", lambda: self.repo)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.registry = build_capability_registry()

    def tearDown(self):
        self._tmp.cleanup()

    def test_both_are_read_only(self):
        for name in ("strategy.xauusd_signal", "strategy.xauusd_backtest"):
            self.assertEqual(self.registry.get(name).access, CapabilityAccess.READ)

    def test_no_prices_yet(self):
        self.assertEqual(self.registry.execute("strategy.xauusd_signal")["signal"], "no-prices")
        self.assertEqual(self.registry.execute("strategy.xauusd_backtest")["status"], "no-prices")

    def test_signal_and_backtest_from_imported_prices(self):
        self.repo.import_bars("XAU-USD", "D1", synthetic_bars())
        signal = self.registry.execute("strategy.xauusd_signal")
        self.assertEqual(signal["timeframe"], "D1")
        self.assertTrue(signal["simulated"])
        self.assertIn(signal["signal"], {"buy", "exit", "hold-long", "stay-out"})
        report = self.registry.execute("strategy.xauusd_backtest")
        self.assertEqual(report["status"], "ok")
        self.assertNotIn("equity_curve", report)
        self.assertLessEqual(len(report["recent_trades"]), 5)

    def test_timeframe_choice(self):
        self.assertIsNone(choose_xau_timeframe(self.repo))
        self.repo.import_bars("XAU-USD", "H1", synthetic_bars(80))
        self.repo.import_bars("XAU-USD", "H4", synthetic_bars(60))
        self.repo.import_bars("BTC-GBP", "D1", synthetic_bars(90))
        self.assertEqual(choose_xau_timeframe(self.repo), "H1")
        self.repo.import_bars("XAU-USD", "D1", synthetic_bars(55))
        self.assertEqual(choose_xau_timeframe(self.repo), "D1")

    def test_strategy_never_places_orders(self):
        self.repo.import_bars("XAU-USD", "D1", synthetic_bars())
        with patch("app.modules.tradingbot.trading_bot.TradingBot.place_paper_order") as place:
            self.registry.execute("strategy.xauusd_signal")
            self.registry.execute("strategy.xauusd_backtest")
        place.assert_not_called()


if __name__ == "__main__":
    unittest.main()
