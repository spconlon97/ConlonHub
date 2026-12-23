"""Health checks for the hub page: model server, disk space, backup age.

Each check returns plain data and never raises; a failed probe is reported
as a status, not an error.
"""

import json
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from urllib.request import urlopen


LOW_DISK_BYTES = 5 * 1024**3
BACKUP_MAX_AGE = timedelta(hours=36)
_PROBE_TIMEOUT = 2.0
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _tags_url(chat_endpoint: str) -> str | None:
    parts = urlsplit(chat_endpoint)
    if parts.scheme not in {"http", "https"} or parts.hostname not in _LOOPBACK_HOSTS:
        return None
    return urlunsplit((parts.scheme, parts.netloc, "/api/tags", "", ""))


class HealthChecker:
    def __init__(self, opener=urlopen, disk_usage=shutil.disk_usage, clock=None):
        self._opener = opener
        self._disk_usage = disk_usage
        self._clock = clock or (lambda: datetime.now().astimezone())

    def model_server(self, provider) -> dict:
        name = getattr(provider, "provider_name", None)
        if name == "openai":
            return {"status": "not-used"}
        if name != "ollama":
            return {"status": "not-configured"}
        url = _tags_url(getattr(provider, "endpoint", "") or "")
        if url is None:
            return {"status": "not-checked"}
        try:
            with self._opener(url, timeout=_PROBE_TIMEOUT) as response:
                data = json.loads(response.read().decode("utf-8"))
        except Exception:  # noqa: BLE001 - any failure means "not answering"
            return {"status": "unreachable"}
        names = {
            entry.get("name") or entry.get("model")
            for entry in data.get("models", [])
            if isinstance(entry, dict)
        }
        if provider.model not in names:
            return {"status": "model-missing", "model": provider.model}
        return {"status": "ok", "model": provider.model}

    def disk(self, path: Path) -> dict:
        try:
            usage = self._disk_usage(Path(path).anchor or str(path))
        except OSError:
            return {"status": "unknown"}
        return {
            "status": "low" if usage.free < LOW_DISK_BYTES else "ok",
            "free_gb": round(usage.free / 1024**3, 1),
            "total_gb": round(usage.total / 1024**3, 1),
        }

    def backup_age(self, backup: dict) -> dict:
        if backup.get("status") != "success" or not backup.get("at"):
            return {"status": backup.get("status", "unknown")}
        try:
            taken = datetime.fromisoformat(backup["at"])
        except (TypeError, ValueError):
            return {"status": "unknown"}
        if taken.tzinfo is None:
            taken = taken.astimezone()
        hours = (self._clock() - taken).total_seconds() / 3600
        return {
            "status": "stale" if hours > BACKUP_MAX_AGE.total_seconds() / 3600 else "ok",
            "hours": round(hours, 1),
        }


def summarize(model_server: dict, disk: dict, backup_age: dict) -> dict:
    issues = []
    if model_server["status"] == "not-configured":
        issues.append("No AI provider is configured for MARVIS.")
    elif model_server["status"] == "unreachable":
        issues.append("The local model server (Ollama) is not answering.")
    elif model_server["status"] == "model-missing":
        issues.append(f"Ollama is running but {model_server['model']} is not installed.")
    if disk["status"] == "low":
        issues.append(f"Only {disk['free_gb']} GB free on the data drive.")
    if backup_age["status"] == "stale":
        issues.append(f"The last backup is {backup_age['hours']:.0f} hours old.")
    elif backup_age["status"] == "failed":
        issues.append("The last backup failed.")
    elif backup_age["status"] == "none":
        issues.append("No backup has been taken yet.")
    return {
        "status": "attention" if issues else "ok",
        "issues": issues,
        "model_server": model_server,
        "disk": disk,
        "backup_age": backup_age,
    }
