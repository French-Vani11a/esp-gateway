"""Getting the connection key: a key given directly, or one obtained once with a pairing code and kept.

Order:
1. SA_GATEWAY_TOKEN(_FILE) given: use it (manual install, as before).
2. SA_PAIRING_CODE given and not used yet on this gateway: send it to the server, keep the key it
   returns in the key file (mode 0600, next to the buffer) and remember which code was used (as a hash),
   so a restart does not try the same code again. Typing a NEW code pairs again (replaces the key).
3. Otherwise the key kept from an earlier pairing.
The key and the code are never logged.
"""
import hashlib
import logging
import os
import threading
from pathlib import Path

import httpx

log = logging.getLogger("sa.pairing")
RETRY_S = 30


class PairingError(Exception):
    def __init__(self, message: str, final: bool):
        super().__init__(message)
        self.final = final  # True: retrying the same code cannot help


def _code_hash(code: str) -> str:
    norm = "".join(ch for ch in code.upper() if ch.isalnum())
    return hashlib.sha256(norm.encode()).hexdigest()


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def pair(backend_url: str, code: str, verify: bool = True, client: httpx.Client | None = None) -> dict:
    c = client or httpx.Client(base_url=backend_url, timeout=15.0, verify=verify)
    try:
        r = c.post("/api/v1/gateway/v1/pair", json={"code": code}, headers={"User-Agent": "sa-gateway"})
    except httpx.HTTPError as e:
        raise PairingError(f"server unreachable ({type(e).__name__})", final=False) from None
    if r.status_code == 200:
        return r.json()
    try:
        detail = r.json().get("detail")
    except ValueError:
        detail = None
    msg = detail if isinstance(detail, str) else f"HTTP {r.status_code}"
    # 400 wrong/used/expired, 409 gateway disabled, 422 malformed: the same code will never work
    raise PairingError(msg, final=r.status_code in (400, 409, 422))


def resolve_token(s, stop: threading.Event | None = None, client: httpx.Client | None = None) -> str | None:
    """The key to use, pairing first if needed. Returns None only when stopped while waiting."""
    if s.gateway_token:
        return s.gateway_token
    key_file, used_file = Path(s.key_file), Path(s.key_file + ".code")
    stored = key_file.read_text().strip() if key_file.exists() else None
    code = s.pairing_code
    if code and (not used_file.exists() or used_file.read_text().strip() != _code_hash(code)):
        stop = stop or threading.Event()
        while not stop.is_set():
            try:
                res = pair(s.backend_url, code, s.verify_tls, client)
            except PairingError as e:
                if e.final:
                    if stored:
                        log.warning("pairing code not accepted (%s); keeping the existing connection", e)
                        return stored
                    # do not exit: a service manager would restart us into the same refusal again and again
                    log.error("Pairing failed: %s Enter a new pairing code and restart the gateway.", e)
                    stop.wait()
                    return None
                log.warning("pairing: %s; trying again in %ss", e, RETRY_S)
                stop.wait(RETRY_S)
                continue
            _write_private(key_file, res["token"])
            _write_private(used_file, _code_hash(code))
            log.info("paired as gateway %r", res.get("gateway_name"))
            return res["token"]
        return None
    if stored:
        return stored
    raise SystemExit("No connection key: set SA_PAIRING_CODE (from SmartAware: Gateways -> Pair) "
                     "or SA_GATEWAY_TOKEN(_FILE)")
