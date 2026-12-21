import logging
import signal
import sys
import threading

from . import __version__
from .adapters.homeassistant import HomeAssistantAdapter
from .adapters.simulated import SimulatedAdapter
from .agent import Agent
from .buffer import Buffer
from .client import BackendClient
from .config import RedactFilter, Settings
from .pairing import resolve_token


def main() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(levelname)s %(name)s %(message)s")
    for h in logging.getLogger().handlers:
        h.addFilter(RedactFilter())
    logging.getLogger("httpx").setLevel(logging.WARNING)  # httpx logs full URLs; keep quiet
    s = Settings.from_env()
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    token = resolve_token(s, stop)
    if token is None:
        return
    adapter = (SimulatedAdapter(fault_every=0) if s.adapter == "simulator"
               else HomeAssistantAdapter(s.ha_url, s.ha_token))
    agent = Agent(Buffer(s.db_path, s.buffer_max_rows), adapter,
                  BackendClient(s.backend_url, token, verify=s.verify_tls), min_interval_s=s.min_interval_s)
    logging.getLogger("sa").info("sa-gateway %s starting (adapter=%s, backend=%s)", __version__, adapter.name, s.backend_url)
    while not stop.is_set():
        try:
            agent.tick()
        except Exception:  # noqa: BLE001 - never die on an unexpected error; systemd would restart, but loop is cheaper
            logging.getLogger("sa").exception("unexpected error in tick")
        stop.wait(1.0)
    logging.getLogger("sa").info("stopped")


if __name__ == "__main__":
    main()
