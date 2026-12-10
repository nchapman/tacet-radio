"""Client for the radio-browser.info API.

Handles the network etiquette the project requires: discover mirrors via DNS,
randomize, fail over on errors, and identify ourselves with a real User-Agent.
See https://api.radio-browser.info/ for the contract.
"""

from __future__ import annotations

import logging
import random
import socket
import time
from typing import Any, Iterator

import requests

log = logging.getLogger(__name__)

USER_AGENT = "tacet-radio/0.1"
DISCOVERY_HOST = "all.api.radio-browser.info"
# Only used if DNS discovery fails entirely; never hardcode a single server.
FALLBACK_SERVERS = [
    "de1.api.radio-browser.info",
    "nl1.api.radio-browser.info",
    "at1.api.radio-browser.info",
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
    """Thin API client with mirror failover and stable-order pagination."""

    def __init__(
        self,
        servers: list[str] | None = None,
        timeout: float = 30.0,
        session: requests.Session | None = None,
        page_pause: float = 0.5,
    ) -> None:
        self.servers = servers if servers is not None else discover_servers()
        if not self.servers:
            raise ValueError("no radio-browser servers available")
        self.timeout = timeout
        self.page_pause = page_pause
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

    def iter_stations(
        self,
        page_size: int = 5000,
        hidebroken: bool = True,
        max_stations: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Yield stations page by page.

        Ordered by stationuuid so offset pagination is stable even while the
        upstream data changes underneath us.
        """
        offset = 0
        seen: set[str] = set()
        while True:
            params: dict[str, Any] = {
                "order": "stationuuid",
                "reverse": "false",
                "offset": offset,
                "limit": page_size,
            }
            if hidebroken:
                params["hidebroken"] = "true"
            page = self.get_json("/json/stations/search", params)
            if not isinstance(page, list) or not page:
                return

            fresh = 0
            for station in page:
                uuid = station.get("stationuuid")
                if not uuid or uuid in seen:
                    continue
                seen.add(uuid)
                fresh += 1
                yield station
                if max_stations is not None and len(seen) >= max_stations:
                    return

            # A page of entirely-seen rows means pagination is not advancing.
            if fresh == 0:
                log.warning("pagination stalled at offset %d; stopping", offset)
                return
            offset += len(page)
            # No short-page early return: a mirror may clamp `limit` below
            # page_size, which would silently truncate the catalog. Empty
            # pages and the stall detector above are the safe terminators.
            if self.page_pause:
                time.sleep(self.page_pause)
