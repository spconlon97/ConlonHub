import io
import json
import unittest
from collections import namedtuple
from datetime import datetime, timedelta, timezone
from urllib.error import URLError

from app.core.hub.health import LOW_DISK_BYTES, HealthChecker, summarize


Usage = namedtuple("Usage", "total used free")
NOW = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)


class FakeProvider:
    provider_name = "ollama"

    def __init__(self, endpoint="http://127.0.0.1:11434/api/chat", model="qwen3.5:9b"):
        self.endpoint = endpoint
        self.model = model


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def opener_returning(models, calls=None):
    def opener(url, timeout):
        if calls is not None:
            calls.append((url, timeout))
        return FakeResponse(json.dumps({"models": [{"name": m} for m in models]}).encode())
    return opener


def failing_opener(url, timeout):
    raise URLError("refused")


class ModelServerTests(unittest.TestCase):
    def test_ok_when_model_is_installed(self):
        calls = []
        checker = HealthChecker(opener=opener_returning(["qwen3.5:9b", "other"], calls))
        self.assertEqual(checker.model_server(FakeProvider()), {"status": "ok", "model": "qwen3.5:9b"})
        self.assertEqual(calls[0][0], "http://127.0.0.1:11434/api/tags")

    def test_model_missing(self):
        checker = HealthChecker(opener=opener_returning(["other"]))
        self.assertEqual(checker.model_server(FakeProvider())["status"], "model-missing")

    def test_unreachable(self):
        checker = HealthChecker(opener=failing_opener)
        self.assertEqual(checker.model_server(FakeProvider()), {"status": "unreachable"})

    def test_bad_json_is_unreachable(self):
        checker = HealthChecker(opener=lambda url, timeout: FakeResponse(b"nope"))
        self.assertEqual(checker.model_server(FakeProvider())["status"], "unreachable")

    def test_non_loopback_endpoint_is_never_probed(self):
        def opener(url, timeout):
            raise AssertionError("must not probe a remote host")
        checker = HealthChecker(opener=opener)
        provider = FakeProvider(endpoint="http://192.168.1.5:11434/api/chat")
        self.assertEqual(checker.model_server(provider), {"status": "not-checked"})

    def test_other_providers_are_not_probed(self):
        class OpenAI:
            provider_name = "openai"

        class Unconfigured:
            provider_name = "unconfigured"
        checker = HealthChecker(opener=failing_opener)
        self.assertEqual(checker.model_server(OpenAI()), {"status": "not-used"})
        self.assertEqual(checker.model_server(Unconfigured()), {"status": "not-configured"})
        self.assertEqual(checker.model_server(None), {"status": "not-configured"})

    def test_unconfigured_is_an_issue(self):
        result = summarize({"status": "not-configured"}, {"status": "ok", "free_gb": 9, "total_gb": 9}, {"status": "ok", "hours": 1})
        self.assertIn("No AI provider is configured for MARVIS.", result["issues"])


class DiskTests(unittest.TestCase):
    def test_ok_and_low(self):
        gb = 1024**3
        ok = HealthChecker(disk_usage=lambda p: Usage(100 * gb, 0, 50 * gb)).disk("C:/x")
        self.assertEqual(ok, {"status": "ok", "free_gb": 50.0, "total_gb": 100.0})
        low = HealthChecker(disk_usage=lambda p: Usage(100 * gb, 0, LOW_DISK_BYTES - 1)).disk("C:/x")
        self.assertEqual(low["status"], "low")

    def test_error_is_unknown(self):
        def boom(path):
            raise OSError("no drive")
        self.assertEqual(HealthChecker(disk_usage=boom).disk("Z:/x"), {"status": "unknown"})


class BackupAgeTests(unittest.TestCase):
    def checker(self):
        return HealthChecker(clock=lambda: NOW)

    def test_fresh_and_stale(self):
        fresh = {"status": "success", "at": (NOW - timedelta(hours=10)).isoformat()}
        stale = {"status": "success", "at": (NOW - timedelta(hours=40)).isoformat()}
        self.assertEqual(self.checker().backup_age(fresh), {"status": "ok", "hours": 10.0})
        self.assertEqual(self.checker().backup_age(stale)["status"], "stale")

    def test_non_success_passes_through(self):
        self.assertEqual(self.checker().backup_age({"status": "none"}), {"status": "none"})
        self.assertEqual(self.checker().backup_age({"status": "success", "at": "garbage"}), {"status": "unknown"})


class SummarizeTests(unittest.TestCase):
    def test_all_ok(self):
        result = summarize({"status": "ok", "model": "m"}, {"status": "ok", "free_gb": 9, "total_gb": 9}, {"status": "ok", "hours": 1})
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["issues"], [])

    def test_issues_are_listed(self):
        result = summarize(
            {"status": "unreachable"},
            {"status": "low", "free_gb": 2.0, "total_gb": 100.0},
            {"status": "stale", "hours": 50.0},
        )
        self.assertEqual(result["status"], "attention")
        self.assertEqual(len(result["issues"]), 3)


if __name__ == "__main__":
    unittest.main()
