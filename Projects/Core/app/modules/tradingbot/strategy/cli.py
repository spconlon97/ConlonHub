"""Import owner-exported price CSVs and run the XAU/USD paper strategy.

    python -m app.modules.tradingbot.strategy.cli --import FILE [--symbol XAU-USD] [--timeframe D1]
    python -m app.modules.tradingbot.strategy.cli --series
    python -m app.modules.tradingbot.strategy.cli --signal [--timeframe D1]
    python -m app.modules.tradingbot.strategy.cli --backtest [--timeframe D1]
"""

import argparse
import json
import sys
from pathlib import Path

from app.modules.tradingbot.strategy.prices import (
    TIMEFRAMES,
    PriceImportError,
    SqlitePriceRepository,
    parse_bars_csv,
)
from app.modules.tradingbot.strategy.xauusd import SYMBOL, backtest, latest_signal


MAX_FILE_BYTES = 50 * 1024 * 1024


def read_export(path: Path) -> str:
    """Read a CSV export as text; MT5 can save UTF-16, most tools UTF-8."""
    data = path.read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    return data.decode("utf-8-sig")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="XAU/USD paper strategy.")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--import", dest="import_file", metavar="FILE", type=Path)
    action.add_argument("--series", action="store_true")
    action.add_argument("--signal", action="store_true")
    action.add_argument("--backtest", action="store_true")
    parser.add_argument("--symbol", default=SYMBOL)
    parser.add_argument("--timeframe", default="D1", choices=TIMEFRAMES)
    parser.add_argument("--database", type=Path, default=None)
    args = parser.parse_args(argv)

    try:
        repo = SqlitePriceRepository(args.database)
        if args.import_file:
            path = args.import_file
            if not path.is_file():
                raise PriceImportError(f"File not found: {path}")
            if path.stat().st_size > MAX_FILE_BYTES:
                raise PriceImportError("File is larger than 50 MB.")
            text = read_export(path)
            result = repo.import_bars(args.symbol, args.timeframe, parse_bars_csv(text))
        elif args.series:
            result = {"series": repo.series()}
        elif args.signal:
            result = latest_signal(repo.bars(args.symbol, args.timeframe))
        else:
            report = backtest(repo.bars(args.symbol, args.timeframe))
            report.pop("equity_curve")
            result = report
    except (PriceImportError, UnicodeDecodeError, OSError) as error:
        print(json.dumps({"ok": False, "error": str(error)}))
        return 1
    print(json.dumps({"ok": True, **result}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
