"""Client for the radio-browser.info API.

Handles the network etiquette the project requires: discover mirrors via DNS,
randomize, fail over on errors, and identify ourselves with a real User-Agent.
See https://api.radio-browser.info/ for the contract.

Fetch strategy: the API has no minimum-clickcount filter, but it can ORDER
BY clickcount. For a clicks-only popularity gate we pull the top stations in
one request and verify the tail fell below the gate — a single SELECT is an
internally consistent snapshot. Offset pagination is deliberately avoided:
the API has no unique orderable column (order=stationuuid is silently ignored
and falls back to name), so paging across a live, changing table drifts and
skips rows. A full-table pull (under the server's 100k limit cap, cross-
checked against /json/stats) is the fallback when server-side ordering can't
express the gate.
"""

from __future__ import annotations

import logging
import random
import socket
from typing import Any

import requests

log = logging.getLogger(__name__)

USER_AGENT = "tacet-radio/0.1"
DISCOVERY_HOST = "all.api.radio-browser.info"
# Server-side api_max_limit (config.rs); a full pull must stay under it.
MAX_LIMIT = 100_000
# Only used if DNS discovery fails entirely; never hardcode a single server.
FALLBACK_SERVERS = [
    "de1.api.radio-browser.info",
    "de2.api.radio-browser.info",
]


def discover_servers() -> list[str]:
    """Resolve the mirror network via DNS and return shuffled server names."""
    try:
        infos = socket.getaddrinfo(DISCOVERY_HOST, 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        log.warning("DNS discovery failed (%s); using fallback mirrors", exc)
        servers = list(FALLBACK_SERVERS)
        random.shuffle(servers)
        return servers

    names: set[str] = set()
    for info in infos:
        ip = info[4][0]
        try:
            host, _, _ = socket.gethostbyaddr(ip)
        except socket.herror:
            continue  # no reverse record; can't use the bare IP over HTTPS
        names.add(host)

    servers = sorted(names) or list(FALLBACK_SERVERS)
    random.shuffle(servers)
    return servers


class RadioBrowserClient:
    """Thin API client with mirror failover and consistent full-table pulls."""

    def __init__(
        self,
        servers: list[str] | None = None,
        timeout: float = 120.0,
        session: requests.Session | None = None,
    ) -> None:
        self.servers = servers if servers is not None else discover_servers()
        if not self.servers:
            raise ValueError("no radio-browser servers available")
        self.timeout = timeout
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT

    @property
    def current_server(self) -> str:
        return self.servers[0]

    def get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        """GET a JSON endpoint, failing over across mirrors on any error."""
        last_exc: Exception | None = None
        for _ in range(len(self.servers)):
            server = self.servers[0]
            url = f"https://{server}{path}"
            try:
                resp = self.session.get(url, params=params, timeout=self.timeout)
                resp.raise_for_status()
                return resp.json()
            except (requests.RequestException, ValueError) as exc:
                log.warning("server %s failed (%s); trying next mirror", server, exc)
                last_exc = exc
                self.servers.append(self.servers.pop(0))  # rotate to back
        raise ConnectionError(f"all radio-browser mirrors failed: {last_exc}")

    def fetch_stations(
        self,
        hidebroken: bool = True,
        max_stations: int | None = None,
        order: str | None = None,
        reverse: bool = False,
    ) -> list[dict[str, Any]]:
        """Pull stations in a single request.

        Full pulls (no max_stations) cross-check the count against /json/stats
        so a silent truncation (e.g. the table outgrowing MAX_LIMIT) fails the
        run loudly instead of publishing a short catalog.
        """
        if max_stations is not None and max_stations <= 0:
            raise ValueError("max_stations must be positive")
        limit = MAX_LIMIT if max_stations is None else min(max_stations, MAX_LIMIT)
        params: dict[str, Any] = {"limit": limit}
        if hidebroken:
            params["hidebroken"] = "true"
        if order:
            params["order"] = order
            params["reverse"] = "true" if reverse else "false"
        stations = self.get_json("/json/stations/search", params)
        if not isinstance(stations, list):
            raise ValueError(f"unexpected stations response: {type(stations).__name__}")
        if max_stations is None and hidebroken:
            self._verify_completeness(len(stations))
        return stations

    def _verify_completeness(self, fetched: int) -> None:
        stats = self.get_json("/json/stats")
        if not isinstance(stats, dict):
            raise RuntimeError(f"unexpected /json/stats response shape: {type(stats).__name__}")
        expected = int(stats.get("stations") or 0) - int(stats.get("stations_broken") or 0)
        # Live data shifts between the two calls; tolerate a small shortfall.
        if expected and fetched < expected * 0.99:
            raise RuntimeError(
                f"incomplete snapshot: fetched {fetched} stations but upstream "
                f"reports ~{expected} healthy ones (limit cap {MAX_LIMIT}?)"
            )
        log.info("snapshot completeness ok: %d fetched, ~%d expected", fetched, expected)
