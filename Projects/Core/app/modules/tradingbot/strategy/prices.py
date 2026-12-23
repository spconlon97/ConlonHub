"""Owner-supplied price bars (CSV exports), stored locally.

Prices are never fetched: the owner exports a CSV from their charting or
broker platform and imports it. Times without a zone are treated as UTC.
"""

import csv
import io
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from app.core.database.migrations import migrate_database


TIMEFRAMES = ("M1", "M5", "M15", "M30", "H1", "H4", "D1", "W1")
_SYMBOL = re.compile(r"^[A-Z0-9]{2,10}-[A-Z0-9]{2,10}$")
_TIME_KEYS = ("time", "datetime", "timestamp", "date")
_DATE_FORMATS = (
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
    "%Y.%m.%d %H:%M:%S", "%Y.%m.%d %H:%M", "%Y.%m.%d",
    "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M", "%Y/%m/%d",
)


class PriceImportError(ValueError):
    pass


@dataclass(frozen=True)
class Bar:
    time: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal


def default_database_path() -> Path:
    return Path(__file__).resolve().parents[6] / "Databases" / "market_prices.db"


def _parse_time(text: str) -> datetime:
    text = text.strip()
    if re.fullmatch(r"\d{9,13}", text):
        seconds = int(text)
        if seconds > 10**11:
            seconds //= 1000
        return datetime.fromtimestamp(seconds, tz=timezone.utc)
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        moment = None
        for fmt in _DATE_FORMATS:
            try:
                moment = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
        if moment is None:
            raise ValueError(f"unrecognised date/time {text!r}") from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _number(text: str, name: str) -> Decimal:
    try:
        value = Decimal(text.strip())
    except (InvalidOperation, AttributeError):
        raise ValueError(f"{name} is not a number") from None
    if not value.is_finite() or value <= 0:
        raise ValueError(f"{name} must be a positive number")
    return value


def parse_bars_csv(text: str) -> list[Bar]:
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) < 2:
        raise PriceImportError("The file needs a header row and at least one price row.")
    header_line = lines[0]
    delimiter = max(("\t", ";", ","), key=header_line.count)
    reader = csv.reader(io.StringIO("\n".join(lines)), delimiter=delimiter)
    header = [h.strip().strip("<>").strip().lower() for h in next(reader)]
    columns = {name: index for index, name in enumerate(header)}

    missing = [name for name in ("open", "high", "low", "close") if name not in columns]
    if missing:
        raise PriceImportError(f"Missing column(s): {', '.join(missing)}.")
    date_index = columns.get("date")
    time_index = columns.get("time")
    split_time = date_index is not None and time_index is not None
    if not split_time:
        time_key = next((k for k in _TIME_KEYS if k in columns), None)
        if time_key is None:
            raise PriceImportError("Missing a time or date column.")
        time_index = columns[time_key]

    by_time: dict[datetime, Bar] = {}
    for line_number, row in enumerate(reader, start=2):
        try:
            if split_time:
                moment = _parse_time(f"{row[date_index]} {row[time_index]}")
            else:
                moment = _parse_time(row[time_index])
            open_ = _number(row[columns["open"]], "open")
            high = _number(row[columns["high"]], "high")
            low = _number(row[columns["low"]], "low")
            close = _number(row[columns["close"]], "close")
        except (ValueError, IndexError) as error:
            raise PriceImportError(f"line {line_number}: {error}") from None
        if high < max(open_, close, low) or low > min(open_, close):
            raise PriceImportError(f"line {line_number}: high/low do not contain open and close")
        by_time[moment] = Bar(moment, open_, high, low, close)

    return [by_time[t] for t in sorted(by_time)]


class SqlitePriceRepository:
    def __init__(self, database_path=None):
        self.database_path = Path(database_path or default_database_path())
        migrate_database(self.database_path, "market_prices")

    def _connect(self):
        return sqlite3.connect(self.database_path)

    @staticmethod
    def _check(symbol: str, timeframe: str) -> None:
        if not isinstance(symbol, str) or not _SYMBOL.match(symbol):
            raise PriceImportError("Symbol must look like XAU-USD.")
        if timeframe not in TIMEFRAMES:
            raise PriceImportError(f"Timeframe must be one of {', '.join(TIMEFRAMES)}.")

    def import_bars(self, symbol: str, timeframe: str, bars: list[Bar]) -> dict:
        self._check(symbol, timeframe)
        with closing(self._connect()) as connection:
            with connection:
                connection.executemany(
                    "INSERT OR REPLACE INTO price_bars "
                    "(symbol, timeframe, time, open, high, low, close) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [
                        (symbol, timeframe, b.time.isoformat(), str(b.open), str(b.high), str(b.low), str(b.close))
                        for b in bars
                    ],
                )
                total = connection.execute(
                    "SELECT COUNT(*) FROM price_bars WHERE symbol = ? AND timeframe = ?",
                    (symbol, timeframe),
                ).fetchone()[0]
        return {"symbol": symbol, "timeframe": timeframe, "imported": len(bars), "total": total}

    def bars(self, symbol: str, timeframe: str) -> list[Bar]:
        self._check(symbol, timeframe)
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT time, open, high, low, close FROM price_bars "
                "WHERE symbol = ? AND timeframe = ? ORDER BY time",
                (symbol, timeframe),
            ).fetchall()
        return [
            Bar(datetime.fromisoformat(r[0]), Decimal(r[1]), Decimal(r[2]), Decimal(r[3]), Decimal(r[4]))
            for r in rows
        ]

    def series(self) -> list[dict]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT symbol, timeframe, COUNT(*), MIN(time), MAX(time) FROM price_bars "
                "GROUP BY symbol, timeframe ORDER BY symbol, timeframe"
            ).fetchall()
        return [
            {"symbol": r[0], "timeframe": r[1], "bars": r[2], "first": r[3], "last": r[4]}
            for r in rows
        ]
