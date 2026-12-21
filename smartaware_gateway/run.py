"""Start the SmartAware gateway as a Home Assistant add-on.

Home Assistant writes the add-on's settings to /data/options.json and gives the add-on its own token
(SUPERVISOR_TOKEN) for Home Assistant's API at http://supervisor/core, so no long-lived token is needed.
Everything the gateway keeps (its connection key, the readings buffer) lives in /data, which survives
restarts and updates and is part of Home Assistant backups. Values already set in the environment win
(used for testing outside Home Assistant).
"""
import json
import os
import sys
from pathlib import Path

DEFAULT_SERVER = "https://smartaware.africa"
DATA = Path("/data")


def main() -> None:
    try:
        opts = json.loads((DATA / "options.json").read_text())
    except FileNotFoundError:
        opts = {}
    env = os.environ
    code = (opts.get("pairing_code") or "").strip()
    if code:
        env.setdefault("SA_PAIRING_CODE", code)
    env.setdefault("SA_BACKEND_URL", (opts.get("server") or DEFAULT_SERVER).rstrip("/"))
    env.setdefault("SA_DB_PATH", str(DATA / "buffer.db"))
    env.setdefault("SA_KEY_FILE", str(DATA / "gateway.key"))
    if env.get("SA_ADAPTER", "homeassistant") == "homeassistant":
        token = env.get("SUPERVISOR_TOKEN")
        if not token:
            sys.exit("This add-on has no access to Home Assistant (SUPERVISOR_TOKEN missing). Reinstall the add-on.")
        env.setdefault("HA_URL", "http://supervisor/core")
        env.setdefault("HA_TOKEN", token)
    if not env.get("SA_PAIRING_CODE") and not env.get("SA_GATEWAY_TOKEN") and not Path(env["SA_KEY_FILE"]).exists():
        sys.exit("No pairing code yet. In SmartAware open your site, Gateways, Pair gateway; type the code in this "
                 "add-on's Configuration tab, save, and start the add-on again.")

    from sa_gateway.__main__ import main as gateway_main
    gateway_main()


if __name__ == "__main__":
    main()
