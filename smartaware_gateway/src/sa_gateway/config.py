import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path


def _secret(name: str) -> str | None:
    """Read NAME, or the file named by NAME_FILE. Secrets are never logged."""
    f = os.environ.get(f"{name}_FILE")
    if f:
        return Path(f).read_text().strip()
    return os.environ.get(name)


@dataclass
class Settings:
    backend_url: str
    gateway_token: str | None = field(default=None, repr=False)   # given directly (manual install) ...
    pairing_code: str | None = field(default=None, repr=False)    # ... or obtained once with a pairing code
    key_file: str = ""                                           # where a paired key is kept ("" = next to the buffer)
    adapter: str = "homeassistant"            # homeassistant | simulator
    ha_url: str = "http://127.0.0.1:8123"
    ha_token: str | None = field(default=None, repr=False)
    db_path: str = "/var/lib/sa-gateway/buffer.db"
    buffer_max_rows: int = 200_000            # oldest rows are dropped beyond this (counted + reported)
    verify_tls: bool = True
    min_interval_s: int = 5                   # floor, regardless of server config

    @classmethod
    def from_env(cls) -> "Settings":
        url = os.environ.get("SA_BACKEND_URL", "").rstrip("/")
        token = _secret("SA_GATEWAY_TOKEN")
        code = (_secret("SA_PAIRING_CODE") or "").strip() or None
        if not url:
            raise SystemExit("SA_BACKEND_URL is required")
        if not url.startswith("https://") and os.environ.get("SA_ALLOW_INSECURE_HTTP") != "1":
            raise SystemExit("SA_BACKEND_URL must be https:// (set SA_ALLOW_INSECURE_HTTP=1 for local development only)")
        s = cls(backend_url=url, gateway_token=token, pairing_code=code,
                adapter=os.environ.get("SA_ADAPTER", "homeassistant"),
                ha_url=os.environ.get("HA_URL", "http://127.0.0.1:8123").rstrip("/"),
                ha_token=_secret("HA_TOKEN"),
                db_path=os.environ.get("SA_DB_PATH", cls.db_path),
                buffer_max_rows=int(os.environ.get("SA_BUFFER_MAX_ROWS", cls.buffer_max_rows)),
                verify_tls=os.environ.get("SA_VERIFY_TLS", "1") != "0")
        s.key_file = os.environ.get("SA_KEY_FILE") or str(Path(s.db_path).parent / "gateway.key")
        if s.adapter == "homeassistant" and not s.ha_token:
            raise SystemExit("HA_TOKEN(_FILE) is required for the homeassistant adapter")
        return s


class RedactFilter(logging.Filter):
    """Belt and braces: scrub anything that looks like our tokens from log output."""

    _pat = re.compile(r"(sagw_[0-9a-f]+_[\w-]+|Bearer\s+[\w.\-]+)")

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = self._pat.sub("[REDACTED]", str(record.getMessage()))
        record.args = ()
        return True
