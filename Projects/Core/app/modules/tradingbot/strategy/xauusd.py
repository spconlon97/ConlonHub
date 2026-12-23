"""XAU/USD paper strategy: moving-average trend following with ATR exits.

Rules (long only, because the paper broker cannot sell what it does not hold):
- Signal on a bar's close: the fast SMA crosses above the slow SMA -> buy;
  crosses below -> exit.
- Orders fill at the next bar's open (no look-ahead).
- Stop = entry - stop_atr x ATR, target = entry + target_atr x ATR, using the
  ATR at the signal bar. If a bar touches both, the stop is assumed first.
  A gap through a level fills at that bar's open.
- Size: risk risk_fraction of equity between entry and stop, capped so the
  position never costs more than the cash available.
- cost_per_unit is charged on entry and on exit (spread + commission).

This is a simulation on owner-supplied prices. It never places orders; any
paper order still goes through the approval gate.
"""

from dataclasses import asdict, dataclass

from app.modules.tradingbot.strategy.prices import Bar


STARTING_EQUITY = 10000.0
SYMBOL = "XAU-USD"


@dataclass(frozen=True)
class StrategyConfig:
    fast: int = 20
    slow: int = 50
    atr_period: int = 14
    stop_atr: float = 2.0
    target_atr: float = 3.0
    risk_fraction: float = 0.01
    cost_per_unit: float = 0.30

    def __post_init__(self):
        if not (isinstance(self.fast, int) and isinstance(self.slow, int) and 1 <= self.fast < self.slow):
            raise ValueError("fast and slow must be whole numbers with 1 <= fast < slow.")
        if not isinstance(self.atr_period, int) or self.atr_period < 1:
            raise ValueError("atr_period must be a positive whole number.")
        if self.stop_atr <= 0 or self.target_atr <= 0:
            raise ValueError("stop_atr and target_atr must be greater than zero.")
        if not 0 < self.risk_fraction <= 0.05:
            raise ValueError("risk_fraction must be above 0 and at most 0.05 (5%).")
        if self.cost_per_unit < 0:
            raise ValueError("cost_per_unit cannot be negative.")

    @property
    def bars_needed(self) -> int:
        return max(self.slow + 1, self.atr_period + 1)


def sma(values: list[float], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    total = 0.0
    for i, value in enumerate(values):
        total += value
        if i >= period:
            total -= values[i - period]
        if i >= period - 1:
            out[i] = total / period
    return out


def atr(bars: list[Bar], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(bars)
    ranges = []
    for i in range(1, len(bars)):
        high, low, prev = float(bars[i].high), float(bars[i].low), float(bars[i - 1].close)
        ranges.append(max(high - low, abs(high - prev), abs(low - prev)))
        if len(ranges) >= period:
            out[i] = sum(ranges[-period:]) / period
    return out


def _indicators(bars, config):
    closes = [float(b.close) for b in bars]
    return sma(closes, config.fast), sma(closes, config.slow), atr(bars, config.atr_period)


def _cross(fast, slow, i):
    if i < 1 or None in (fast[i - 1], slow[i - 1], fast[i], slow[i]):
        return None
    if fast[i - 1] <= slow[i - 1] and fast[i] > slow[i]:
        return "up"
    if fast[i - 1] >= slow[i - 1] and fast[i] < slow[i]:
        return "down"
    return None


def _money(value):
    return None if value is None else f"{value:.2f}"


def latest_signal(bars: list[Bar], config: StrategyConfig = StrategyConfig()) -> dict:
    if len(bars) < config.bars_needed:
        return {
            "signal": "not-enough-data",
            "bars": len(bars),
            "bars_needed": config.bars_needed,
        }
    fast, slow, atrs = _indicators(bars, config)
    i = len(bars) - 1
    bar = bars[i]
    cross = _cross(fast, slow, i)
    if cross == "up":
        signal = "buy"
    elif cross == "down":
        signal = "exit"
    else:
        signal = "hold-long" if fast[i] > slow[i] else "stay-out"
    close = float(bar.close)
    result = {
        "signal": signal,
        "time": bar.time.isoformat(),
        "close": str(bar.close),
        "fast_sma": _money(fast[i]),
        "slow_sma": _money(slow[i]),
        "atr": _money(atrs[i]),
    }
    if signal == "buy" and atrs[i]:
        result["stop"] = _money(close - config.stop_atr * atrs[i])
        result["target"] = _money(close + config.target_atr * atrs[i])
    return result


def backtest(bars: list[Bar], config: StrategyConfig = StrategyConfig(), recent: int = 10) -> dict:
    base = {"config": asdict(config), "bars": len(bars)}
    if len(bars) < config.bars_needed:
        return {
            **base, "status": "not-enough-data", "trades": 0, "wins": 0,
            "win_rate_pct": None, "total_return_pct": 0.0, "max_drawdown_pct": 0.0,
            "profit_factor": None, "final_equity": STARTING_EQUITY,
            "equity_curve": [], "recent_trades": [], "open_trade": None,
        }

    fast, slow, atrs = _indicators(bars, config)
    cash = STARTING_EQUITY
    position = None
    pending_entry_atr = None
    pending_exit = False
    trades = []
    curve = []
    cost = config.cost_per_unit

    def close_position(bar, price, reason):
        nonlocal cash, position
        proceeds = position["units"] * (price - cost)
        cash += proceeds
        pnl = proceeds - position["paid"]
        trades.append({
            "entry_time": position["entry_time"],
            "entry_price": round(position["entry_price"], 2),
            "exit_time": bar.time.isoformat(),
            "exit_price": round(price, 2),
            "units": round(position["units"], 4),
            "pnl": round(pnl, 2),
            "exit_reason": reason,
            "equity_at_entry": round(position["equity_at_entry"], 2),
        })
        position = None

    for i, bar in enumerate(bars):
        open_, high, low = float(bar.open), float(bar.high), float(bar.low)

        if pending_exit and position is not None:
            close_position(bar, open_, "signal")
        pending_exit = False

        if pending_entry_atr and position is None:
            stop_distance = config.stop_atr * pending_entry_atr
            units = cash * config.risk_fraction / stop_distance
            units = min(units, cash / (open_ + cost))
            if units > 0:
                paid = units * (open_ + cost)
                position = {
                    "entry_time": bar.time.isoformat(),
                    "entry_price": open_,
                    "units": units,
                    "paid": paid,
                    "stop": open_ - stop_distance,
                    "target": open_ + config.target_atr * pending_entry_atr,
                    "equity_at_entry": cash,
                }
                cash -= paid
        pending_entry_atr = None

        if position is not None:
            stop, target = position["stop"], position["target"]
            if open_ <= stop:
                close_position(bar, open_, "stop")
            elif low <= stop:
                close_position(bar, stop, "stop")
            elif open_ >= target:
                close_position(bar, open_, "target")
            elif high >= target:
                close_position(bar, target, "target")

        cross = _cross(fast, slow, i)
        if cross == "up" and position is None and atrs[i]:
            pending_entry_atr = atrs[i]
        elif cross == "down" and position is not None:
            pending_exit = True

        equity = cash + (position["units"] * float(bar.close) if position else 0.0)
        curve.append({"time": bar.time.isoformat(), "equity": round(equity, 2)})

    peak, max_dd = curve[0]["equity"], 0.0
    for point in curve:
        peak = max(peak, point["equity"])
        if peak > 0:
            max_dd = max(max_dd, (peak - point["equity"]) / peak * 100)
    wins = [t for t in trades if t["pnl"] > 0]
    losses = [t for t in trades if t["pnl"] <= 0]
    gross_loss = -sum(t["pnl"] for t in losses)
    final_equity = curve[-1]["equity"]
    open_trade = None
    if position is not None:
        open_trade = {
            "entry_time": position["entry_time"],
            "entry_price": round(position["entry_price"], 2),
            "units": round(position["units"], 4),
            "stop": round(position["stop"], 2),
            "target": round(position["target"], 2),
        }

    return {
        **base,
        "status": "ok",
        "trades": len(trades),
        "wins": len(wins),
        "win_rate_pct": round(len(wins) / len(trades) * 100, 1) if trades else None,
        "total_return_pct": round((final_equity / STARTING_EQUITY - 1) * 100, 2),
        "max_drawdown_pct": round(max_dd, 2),
        "profit_factor": round(sum(t["pnl"] for t in wins) / gross_loss, 2) if gross_loss > 0 else None,
        "final_equity": final_equity,
        "equity_curve": curve,
        "recent_trades": trades[-recent:],
        "open_trade": open_trade,
    }
