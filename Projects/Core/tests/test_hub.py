import asyncio
from collections import namedtuple
import json
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from app.core.approvals.dependency import get_approval_repository
from app.core.approvals.models import ApprovalRequest  # noqa: F401  (import check)
from app.core.approvals.repository import SqliteApprovalRepository
from app.core.hub import router as hub_router
from app.core.hub.health import HealthChecker
from app.core.memory.repository import SqliteMemoryRepository
from app.modules.tradingbot.strategy.prices import SqlitePriceRepository
from app.main import app
from app.modules import loader
from app.modules.tradingbot.models import OrderSide
from app.modules.tradingbot.trading_bot import TradingBot


async def _call(path, headers=None, client=("127.0.0.1", 50000)):
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": headers or [],
        "server": ("127.0.0.1", 8000),
        "client": client,
        "scheme": "http",
        "root_path": "",
        "app": app,
    }
    messages = []
    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    start = next(m for m in messages if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    return start["status"], dict(start["headers"]), body


def call(path, **kwargs):
    return asyncio.run(_call(path, **kwargs))


_Usage = namedtuple("_Usage", "total used free")


def _no_network(*_args, **_kwargs):
    raise AssertionError("hub tests must not touch the network")


class FakeAssistant:
    name = "AI Assistant"
    version = "0.2.0"

    def start(self):
        return self.status()

    def status(self):
        return "online"

    def status_details(self):
        return {
            "name": self.name,
            "version": self.version,
            "status": "online",
            "provider": "ollama",
            "model": "test-model",
        }


class HubTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        root = Path(self._tmp.name)
        self.backup_root = root / "backups"
        self.approvals = SqliteApprovalRepository(root / "approvals.db")
        self.memory = SqliteMemoryRepository(root / "memory.db")
        self.prices = SqlitePriceRepository(root / "prices.db")

        self._loaded = dict(loader.loaded_modules)
        self._instances = dict(loader.module_instances)
        loader.loaded_modules.clear()
        loader.module_instances.clear()
        self.bot = TradingBot()
        loader.register_module_instance(FakeAssistant())
        loader.register_module_instance(self.bot)

        self._overrides = dict(app.dependency_overrides)
        app.dependency_overrides[get_approval_repository] = lambda: self.approvals
        app.dependency_overrides[hub_router.get_backup_root] = lambda: self.backup_root
        app.dependency_overrides[hub_router.get_hub_memory_repository] = lambda: self.memory
        app.dependency_overrides[hub_router.get_hub_price_repository] = lambda: self.prices
        app.dependency_overrides[hub_router.get_health_checker] = lambda: HealthChecker(
            opener=_no_network,
            disk_usage=lambda _path: _Usage(total=500 * 1024**3, used=0, free=200 * 1024**3),
        )

    def tearDown(self):
        app.dependency_overrides.clear()
        app.dependency_overrides.update(self._overrides)
        loader.loaded_modules.clear()
        loader.loaded_modules.update(self._loaded)
        loader.module_instances.clear()
        loader.module_instances.update(self._instances)
        self._tmp.cleanup()

    def summary(self):
        status, headers, body = call("/hub/api/summary")
        self.assertEqual(status, 200, body)
        return json.loads(body)


class HubAccessTests(HubTestCase):
    def test_page_is_served_on_this_pc(self):
        status, headers, body = call("/hub")
        self.assertEqual(status, 200)
        self.assertIn(b"Conlon Hub", body)
        self.assertEqual(headers[b"cache-control"], b"no-store")

    def test_ipv6_loopback_is_allowed(self):
        status, _, _ = call("/hub/api/summary", client=("::1", 50000))
        self.assertEqual(status, 200)

    def test_requests_through_the_phone_proxy_are_refused(self):
        headers = [(b"tailscale-user-login", b"owner@example.com")]
        for path in ("/hub", "/hub/api/summary"):
            status, _, body = call(path, headers=headers)
            self.assertEqual(status, 403, path)
            self.assertIn(b"only available on this PC", body)

    def test_any_tailscale_header_is_refused(self):
        status, _, _ = call(
            "/hub/api/summary", headers=[(b"tailscale-user-name", b"Someone")]
        )
        self.assertEqual(status, 403)

    def test_remote_clients_are_refused(self):
        for client in (("192.168.1.20", 50000), ("100.79.0.1", 50000), None):
            status, _, _ = call("/hub/api/summary", client=client)
            self.assertEqual(status, 403, client)

    def test_hub_is_read_only(self):
        methods = {
            method
            for path, operations in app.openapi()["paths"].items()
            if path.startswith("/hub")
            for method in operations
        }
        self.assertEqual(methods, {"get"})


class HubSummaryTests(HubTestCase):
    def test_marvis_and_modules(self):
        data = self.summary()
        self.assertEqual(data["marvis"], {
            "status": "online", "provider": "ollama", "model": "test-model",
        })
        names = {m["name"]: m["status"] for m in data["modules"]}
        self.assertEqual(names["Core"], "online")
        self.assertEqual(names["Trading Bot"], "paper-ready")
        self.assertEqual(names["Home Automation"], "planned")

    def test_paper_account(self):
        self.bot.place_paper_order("BTC-GBP", OrderSide.BUY, Decimal("0.01"), Decimal("50000"))
        data = self.summary()["paper"]
        self.assertEqual(data["starting_cash"], "10000.00")
        self.assertEqual(data["cash_balance"], "9500.00")
        self.assertEqual(data["positions"], {"BTC-GBP": "0.01"})
        self.assertEqual(data["order_count"], 1)
        self.assertEqual(data["recent_orders"][0]["symbol"], "BTC-GBP")
        self.assertEqual(data["recent_orders"][0]["total"], "500.00")

    def test_recent_orders_are_capped_newest_first(self):
        for price in range(1, 8):
            self.bot.place_paper_order("ETH-GBP", OrderSide.BUY, Decimal("0.01"), Decimal(price))
        orders = self.summary()["paper"]["recent_orders"]
        self.assertEqual(len(orders), 5)
        self.assertEqual(orders[0]["price"], "7")

    def test_pending_approvals_count_only(self):
        for owner in ("phone", "bearer"):
            self.approvals.create(
                principal_id=owner,
                capability="trading.place_paper_order",
                arguments={"symbol": "BTC-GBP"},
                summary="secret detail",
            )
        data = self.summary()
        self.assertEqual(data["approvals"], {"pending": 2})
        self.assertNotIn("secret detail", json.dumps(data))

    def test_no_backup_yet(self):
        self.assertEqual(self.summary()["backup"], {"status": "none"})

    def test_last_backup_status(self):
        self.backup_root.mkdir()
        (self.backup_root / "last_backup.json").write_text(json.dumps({
            "status": "success",
            "created_at": "2026-12-22T03:00:00+00:00",
            "path": "C:/somewhere/private",
            "databases": 5,
        }), "utf-8")
        self.assertEqual(self.summary()["backup"], {
            "status": "success",
            "at": "2026-12-22T03:00:00+00:00",
            "databases": 5,
        })

    def test_failed_backup_status(self):
        self.backup_root.mkdir()
        (self.backup_root / "last_backup.json").write_text(json.dumps({
            "status": "failed",
            "attempted_at": "2026-12-22T03:00:00+00:00",
            "error": "disk full",
        }), "utf-8")
        self.assertEqual(self.summary()["backup"], {
            "status": "failed",
            "at": "2026-12-22T03:00:00+00:00",
            "error": "disk full",
        })

    def test_unreadable_backup_status(self):
        self.backup_root.mkdir()
        (self.backup_root / "last_backup.json").write_text("{not json", "utf-8")
        self.assertEqual(self.summary()["backup"], {"status": "unknown"})

    def test_health_is_included(self):
        health = self.summary()["health"]
        self.assertEqual(health["model_server"], {"status": "not-configured"})
        self.assertEqual(health["disk"]["status"], "ok")
        self.assertEqual(health["status"], "attention")
        self.assertIn("No backup has been taken yet.", health["issues"])

    def test_memory_shows_count_and_titles_only(self):
        self.assertEqual(self.summary()["memory"], {"count": 0, "recent": []})
        self.memory.add("decision", "Paper only", "private body text")
        data = self.summary()
        self.assertEqual(data["memory"]["count"], 1)
        self.assertEqual(data["memory"]["recent"][0]["title"], "Paper only")
        self.assertNotIn("private body text", json.dumps(data))

    def test_strategy_without_prices(self):
        self.assertEqual(self.summary()["strategy"], {"status": "no-prices"})

    def test_strategy_with_synthetic_prices(self):
        from tests.test_xau_capabilities import synthetic_bars
        self.prices.import_bars("XAU-USD", "D1", synthetic_bars(400))
        strategy = self.summary()["strategy"]
        self.assertEqual(strategy["status"], "ok")
        self.assertEqual(strategy["timeframe"], "D1")
        self.assertIn(strategy["signal"]["signal"], {"buy", "exit", "hold-long", "stay-out"})
        self.assertEqual(len(strategy["backtest"]["equity_curve"]), 200)
        self.assertEqual(strategy["backtest"]["bars"], 400)

    def test_summary_has_a_timestamp(self):
        self.assertIn("generated_at", self.summary())


class CountPendingTests(unittest.TestCase):
    def test_counts_all_principals_and_expires_stale(self):
        with TemporaryDirectory() as tmp:
            now = [datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)]
            repo = SqliteApprovalRepository(Path(tmp) / "a.db", clock=lambda: now[0])
            for owner in ("a", "b"):
                repo.create(
                    principal_id=owner,
                    capability="trading.place_paper_order",
                    arguments={},
                    summary="s",
                )
            self.assertEqual(repo.count_pending(), 2)
            now[0] += timedelta(minutes=16)
            self.assertEqual(repo.count_pending(), 0)


if __name__ == "__main__":
    unittest.main()
