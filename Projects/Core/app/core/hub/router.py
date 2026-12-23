"""Conlon Hub home page: a read-only status view for this PC only.

Shows MARVIS, module status, the paper account, a count of pending approvals
and the last backup. It never shows conversations, approval contents,
credentials or file paths, and it offers no actions.

Access: only loopback clients, and never a request that carries Tailscale
identity headers, so the phone proxy (Tailscale Serve, which also connects
from loopback) cannot reach it.
"""

import json
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse

from app.core.approvals.dependency import get_approval_repository
from app.core.approvals.repository import SqliteApprovalRepository
from app.core.backup import STATUS_FILE, default_backup_root, default_databases_dir
from app.core.hub.health import HealthChecker, summarize
from app.core.memory.repository import SqliteMemoryRepository
from app.core.capabilities.builtin import choose_xau_timeframe
from app.modules.tradingbot.strategy.prices import SqlitePriceRepository
from app.modules.tradingbot.strategy.xauusd import SYMBOL as XAU_SYMBOL, backtest, latest_signal
from app.core.registry import get_modules
from app.modules.loader import get_module_instance


_PAGE = Path(__file__).with_name("hub.html")
_LOOPBACK = {"127.0.0.1", "::1"}
_RECENT_ORDERS = 5
_NO_STORE = {"Cache-Control": "no-store"}


def require_this_pc(request: Request) -> None:
    proxied = any(
        name.lower().startswith("tailscale-") for name in request.headers.keys()
    )
    client = request.client.host if request.client else None
    if proxied or client not in _LOOPBACK:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="The hub is only available on this PC.",
        )


def get_backup_root() -> Path:
    return default_backup_root()


def get_health_checker() -> HealthChecker:
    return HealthChecker()


def get_hub_memory_repository() -> SqliteMemoryRepository:
    return SqliteMemoryRepository()


def get_hub_price_repository() -> SqlitePriceRepository:
    return SqlitePriceRepository()


_CURVE_POINTS = 200
_strategy_cache: dict = {}


def _downsample(points: list, limit: int = _CURVE_POINTS) -> list:
    if len(points) <= limit:
        return points
    step = (len(points) - 1) / (limit - 1)
    return [points[round(i * step)] for i in range(limit)]


def _strategy(prices: SqlitePriceRepository):
    timeframe = choose_xau_timeframe(prices)
    if timeframe is None:
        return {"status": "no-prices"}
    series = next(
        s for s in prices.series() if s["symbol"] == XAU_SYMBOL and s["timeframe"] == timeframe
    )
    key = (str(prices.database_path), timeframe, series["bars"], series["last"])
    if key not in _strategy_cache:
        bars = prices.bars(XAU_SYMBOL, timeframe)
        report = backtest(bars, recent=5)
        report["equity_curve"] = _downsample(report["equity_curve"])
        _strategy_cache.clear()
        _strategy_cache[key] = {
            "status": "ok",
            "symbol": XAU_SYMBOL,
            "timeframe": timeframe,
            "first": series["first"],
            "last": series["last"],
            "signal": latest_signal(bars),
            "backtest": report,
        }
    return _strategy_cache[key]


router = APIRouter(
    prefix="/hub",
    tags=["Conlon Hub"],
    dependencies=[Depends(require_this_pc)],
)


@router.get("", response_class=HTMLResponse)
def get_hub_page():
    return HTMLResponse(_PAGE.read_text(encoding="utf-8"), headers=_NO_STORE)


def _marvis():
    assistant = get_module_instance("AI Assistant")
    if assistant is None:
        return {"status": "not-loaded", "provider": None, "model": None}
    details = assistant.status_details()
    return {
        "status": details["status"],
        "provider": details["provider"],
        "model": details["model"],
    }


def _paper():
    bot = get_module_instance("Trading Bot")
    if bot is None:
        return None
    account = bot.account
    orders = list(bot.list_paper_orders())
    return {
        "starting_cash": str(account.starting_cash),
        "cash_balance": str(account.cash_balance),
        "positions": {
            symbol: str(quantity)
            for symbol, quantity in sorted(account.positions.items())
        },
        "order_count": len(orders),
        "recent_orders": [
            {
                "symbol": order.symbol,
                "side": order.side.value,
                "quantity": str(order.quantity),
                "price": str(order.price),
                "total": str(order.total),
                "status": order.status.value,
            }
            for order in reversed(orders[-_RECENT_ORDERS:])
        ],
    }


def _backup(backup_root: Path):
    path = Path(backup_root) / STATUS_FILE
    if not path.exists():
        return {"status": "none"}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"status": "unknown"}
    if not isinstance(data, dict):
        return {"status": "unknown"}
    if data.get("status") == "success":
        return {
            "status": "success",
            "at": data.get("created_at"),
            "databases": data.get("databases"),
        }
    if data.get("status") == "failed":
        return {
            "status": "failed",
            "at": data.get("attempted_at"),
            "error": data.get("error"),
        }
    return {"status": "unknown"}


@router.get("/api/summary")
def get_hub_summary(
    approvals: SqliteApprovalRepository = Depends(get_approval_repository),
    backup_root: Path = Depends(get_backup_root),
    checker: HealthChecker = Depends(get_health_checker),
    memory: SqliteMemoryRepository = Depends(get_hub_memory_repository),
    prices: SqlitePriceRepository = Depends(get_hub_price_repository),
):
    modules = [
        {"name": entry["name"], "status": entry["status"], "version": entry["version"]}
        for entry in get_modules()["modules"].values()
    ]
    backup = _backup(backup_root)
    assistant = get_module_instance("AI Assistant")
    health = summarize(
        checker.model_server(getattr(assistant, "provider", None)),
        checker.disk(default_databases_dir()),
        checker.backup_age(backup),
    )
    return JSONResponse(
        {
            "generated_at": datetime.now().astimezone().isoformat(),
            "marvis": _marvis(),
            "modules": modules,
            "paper": _paper(),
            "approvals": {"pending": approvals.count_pending()},
            "backup": backup,
            "health": health,
            "strategy": _strategy(prices),
            "memory": {
                "count": memory.count(),
                "recent": [
                    {"kind": n.kind, "title": n.title, "created_at": n.created_at}
                    for n in memory.recent(limit=5)
                ],
            },
        },
        headers=_NO_STORE,
    )
