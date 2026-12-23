"""Strategy tests use synthetic prices only (never real market data)."""

import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.modules.tradingbot.strategy.prices import Bar
from app.modules.tradingbot.strategy.xauusd import (
    StrategyConfig,
    atr,
    backtest,
    latest_signal,
    sma,
)


T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


def bars_from_closes(closes, spread=1.0):
    bars = []
    previous = closes[0]
    for i, close in enumerate(closes):
        open_ = previous
        high = max(open_, close) + spread
        low = min(open_, close) - spread
        bars.append(Bar(
            time=T0 + timedelta(days=i),
            open=Decimal(str(open_)), high=Decimal(str(high)),
            low=Decimal(str(low)), close=Decimal(str(close)),
        ))
        previous = close
    return bars


SMALL = StrategyConfig(fast=3, slow=5, atr_period=3, stop_atr=2.0, target_atr=3.0, cost_per_unit=0.0)


def down_then_up(n_down=10, n_up=20):
    closes = [2600 - 5 * i for i in range(n_down)] + [2555 + 5 * i for i in range(n_up)]
    return bars_from_closes(closes)


class IndicatorTests(unittest.TestCase):
    def test_sma(self):
        self.assertEqual(sma([1, 2, 3, 4, 5], 3), [None, None, 2.0, 3.0, 4.0])

    def test_atr_uses_true_range(self):
        bars = bars_from_closes([10, 12, 11, 15], spread=0.5)
        values = atr(bars, 2)
        self.assertIsNone(values[0])
        self.assertIsNotNone(values[-1])
        self.assertGreater(values[-1], 0)

    def test_config_validation(self):
        for kwargs in ({"fast": 5, "slow": 5}, {"fast": 0}, {"stop_atr": 0}, {"risk_fraction": 0.5}, {"cost_per_unit": -1}):
            with self.assertRaises(ValueError, msg=kwargs):
                StrategyConfig(**kwargs)


class SignalTests(unittest.TestCase):
    def test_not_enough_data(self):
        signal = latest_signal(bars_from_closes([1, 2, 3]), SMALL)
        self.assertEqual(signal["signal"], "not-enough-data")
        self.assertEqual(signal["bars_needed"], 6)

    def test_buy_on_the_bar_the_fast_average_crosses_up(self):
        bars = down_then_up(10, 20)
        fast, slow = sma([float(b.close) for b in bars], 3), sma([float(b.close) for b in bars], 5)
        cross = next(i for i in range(1, len(bars)) if None not in (fast[i - 1], slow[i - 1]) and fast[i - 1] <= slow[i - 1] and fast[i] > slow[i])
        signal = latest_signal(bars[: cross + 1], SMALL)
        self.assertEqual(signal["signal"], "buy")
        self.assertEqual(signal["close"], str(bars[cross].close))
        self.assertLess(float(signal["stop"]), float(bars[cross].close))
        self.assertGreater(float(signal["target"]), float(bars[cross].close))

    def test_hold_long_and_stay_out(self):
        self.assertEqual(latest_signal(down_then_up(10, 20), SMALL)["signal"], "hold-long")
        falling = bars_from_closes([2600 - 5 * i for i in range(30)])
        self.assertEqual(latest_signal(falling, SMALL)["signal"], "stay-out")

    def test_exit_on_cross_down(self):
        closes = [2500 + 5 * i for i in range(15)] + [2570 - 8 * i for i in range(1, 6)]
        bars = bars_from_closes(closes)
        signals = [latest_signal(bars[: i + 1], SMALL)["signal"] for i in range(len(bars))]
        self.assertIn("exit", signals)


class BacktestTests(unittest.TestCase):
    def test_rising_market_makes_a_profit(self):
        result = backtest(down_then_up(10, 40), SMALL)
        self.assertGreaterEqual(result["trades"], 1)
        self.assertGreater(result["total_return_pct"], 0)
        self.assertEqual(result["equity_curve"][0]["equity"], 10000.0)
        self.assertEqual(len(result["equity_curve"]), 50)

    def test_entry_is_next_bar_open_not_signal_close(self):
        bars = down_then_up(10, 40)
        trade = backtest(bars, SMALL)["recent_trades"][-1]
        entry_bar = next(b for b in bars if b.time.isoformat() == trade["entry_time"])
        self.assertEqual(trade["entry_price"], float(entry_bar.open))

    def test_stop_loss_exits_on_a_gap_down(self):
        closes = [2600 - 5 * i for i in range(10)] + [2555 + 5 * i for i in range(8)]
        bars = bars_from_closes(closes)
        crash_open = Decimal("2400")
        bars.append(Bar(time=bars[-1].time + timedelta(days=1), open=crash_open,
                        high=crash_open + 1, low=crash_open - 10, close=crash_open - 5))
        wide_target = StrategyConfig(fast=3, slow=5, atr_period=3, stop_atr=2.0, target_atr=50.0, cost_per_unit=0.0)
        trades = backtest(bars, wide_target)["recent_trades"]
        self.assertEqual(trades[-1]["exit_reason"], "stop")
        self.assertEqual(trades[-1]["exit_price"], 2400.0)  # filled at the gap open, not the stop

    def test_no_trades_in_a_falling_market(self):
        result = backtest(bars_from_closes([2600 - 5 * i for i in range(40)]), SMALL)
        self.assertEqual(result["trades"], 0)
        self.assertEqual(result["total_return_pct"], 0.0)
        self.assertIsNone(result["win_rate_pct"])

    def test_costs_reduce_return(self):
        bars = down_then_up(10, 40)
        free = backtest(bars, SMALL)["total_return_pct"]
        costly = backtest(bars, StrategyConfig(fast=3, slow=5, atr_period=3, cost_per_unit=2.0))["total_return_pct"]
        self.assertLess(costly, free)

    def test_position_size_never_exceeds_equity(self):
        for trade in backtest(down_then_up(10, 40), SMALL)["recent_trades"]:
            self.assertLessEqual(trade["units"] * trade["entry_price"], trade["equity_at_entry"] + 1e-6)

    def test_drawdown_is_reported(self):
        result = backtest(down_then_up(10, 40), SMALL)
        self.assertGreaterEqual(result["max_drawdown_pct"], 0)

    def test_open_trade_is_marked_to_market(self):
        result = backtest(down_then_up(10, 40), SMALL)
        self.assertIn(result["open_trade"] is None, (True, False))
        self.assertEqual(result["equity_curve"][-1]["equity"], result["final_equity"])

    def test_too_little_data(self):
        result = backtest(bars_from_closes([1, 2, 3]), SMALL)
        self.assertEqual(result["trades"], 0)
        self.assertEqual(result["status"], "not-enough-data")


if __name__ == "__main__":
    unittest.main()
