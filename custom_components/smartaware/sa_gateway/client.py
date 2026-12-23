import httpx


class BackendError(Exception):
    """kind: network | server | auth | rejected | too_large"""

    def __init__(self, kind: str, message: str, status: int | None = None):
        super().__init__(message)
        self.kind, self.status = kind, status


class BackendClient:
    def __init__(self, base_url: str, token: str, verify: bool = True, client: httpx.Client | None = None):
        self.c = client or httpx.Client(base_url=base_url, timeout=15.0, verify=verify)
        self.c.headers["Authorization"] = f"Bearer {token}"
        self.c.headers["User-Agent"] = "sa-gateway"

    def _req(self, method: str, path: str, **kw) -> dict:
        try:
            r = self.c.request(method, f"/api/v1/gateway/v1{path}", **kw)
        except httpx.HTTPError as e:
            raise BackendError("network", f"backend unreachable ({type(e).__name__})") from None
        if r.status_code in (401, 403):
            raise BackendError("auth", "backend rejected gateway credential", r.status_code)
        if r.status_code == 413:
            raise BackendError("too_large", "batch too large", 413)
        if r.status_code == 429 or r.status_code >= 500:
            raise BackendError("server", f"backend error HTTP {r.status_code}", r.status_code)
        if r.status_code >= 400:
            raise BackendError("rejected", f"backend refused request HTTP {r.status_code}", r.status_code)
        return r.json()

    def get_config(self) -> dict:
        return self._req("GET", "/config")

    def get_refresh_request(self) -> dict:
        return self._req("GET", "/refresh-request")

    def post_readings(self, readings: list[dict]) -> dict:
        return self._req("POST", "/readings", json={"readings": readings})

    def post_heartbeat(self, payload: dict) -> dict:
        return self._req("POST", "/heartbeat", json=payload)

    def post_command_result(self, command_id: str, ok: bool, message: str | None) -> dict:
        return self._req("POST", f"/commands/{command_id}/result", json={"ok": ok, "message": message})

    def push_entity_catalogue(self, entities: list[dict[str, str | None]]) -> dict:
        return self._req("POST", "/entities", json={"entities": entities})
