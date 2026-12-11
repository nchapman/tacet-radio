"""Client for the radio-browser.info API.

Handles the network etiquette the project requires: discover mirrors via DNS,
randomize, fail over on errors, and identify ourselves with a real User-Agent.
See https://api.radio-browser.info/ for the contract.

radio-browser is the enrichment/connection layer of this project: seed
nominations are resolved against it so every catalog station keeps its
stationuuid for live lookup, metadata, and player click reporting. It is not
a discovery gate — popularity metrics there are biased against the
connoisseur stations this catalog exists for.
"""

from __future__ import annotations

import logging
import random
import socket
import time
from typing import Any

import requests

log = logging.getLogger(__name__)

USER_AGENT = "tacet-radio/0.1"
DISCOVERY_HOST = "all.api.radio-browser.info"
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
    """Thin API client with mirror failover."""

    def __init__(
        self,
        servers: list[str] | None = None,
        timeout: float = 120.0,
        session: requests.Session | None = None,
        retry_backoff: float = 1.0,
    ) -> None:
        self.servers = servers if servers is not None else discover_servers()
        if not self.servers:
            raise ValueError("no radio-browser servers available")
        self.timeout = timeout
        self.retry_backoff = retry_backoff
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT

    @property
    def current_server(self) -> str:
        return self.servers[0]

    def get_json(self, path: str, params: dict[str, Any] | None = None) -> Any:
        """GET a JSON endpoint, retrying transient errors, then failing over.

        The mirror network is currently one physical server, so a transient
        502 must be retried in place — failover alone cannot save the run.
        """
        last_exc: Exception | None = None
        for _ in range(len(self.servers)):
            server = self.servers[0]
            url = f"https://{server}{path}"
            for attempt in range(3):
                try:
                    resp = self.session.get(url, params=params, timeout=self.timeout)
                    resp.raise_for_status()
                    return resp.json()
                except (requests.RequestException, ValueError) as exc:
                    # 404 is definitive (e.g. byurl miss), not transient:
                    # never retry or fail over — let the caller decide.
                    if isinstance(exc, requests.HTTPError) and exc.response is not None and exc.response.status_code == 404:
                        raise
                    last_exc = exc
                    if attempt < 2:
                        delay = self.retry_backoff * (2**attempt)
                        log.warning(
                            "%s failed (%s); retry %d in %.1fs", server, exc, attempt + 1, delay
                        )
                        if delay:
                            time.sleep(delay)
            log.warning("server %s exhausted retries; trying next mirror", server)
            self.servers.append(self.servers.pop(0))  # rotate to back
        raise ConnectionError(f"all radio-browser mirrors failed: {last_exc}")
