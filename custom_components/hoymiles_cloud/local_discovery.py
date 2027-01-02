"""Find the verified DTS of a selected cloud plant on the local network."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
import ipaddress
from pathlib import Path

from .local_api import LocalDtsClient, LocalEndpoint, is_local_ipv4

_MAX_DISCOVERY_HOSTS = 254


def known_neighbors() -> set[str]:
    """Read resolved IPv4 neighbors when Linux exposes them."""
    try:
        rows = Path("/proc/net/arp").read_text(encoding="ascii").splitlines()[1:]
    except OSError:
        return set()
    return {
        fields[0] for row in rows
        if len(fields := row.split()) >= 4 and fields[3] != "00:00:00:00:00:00"
    }


def discovery_hosts(adapters: list[dict]) -> list[str]:
    """Prefer default interfaces and limit probing to 254 local IPv4 hosts."""
    hosts: dict[str, None] = {}
    local_addresses = {ip["address"] for adapter in adapters for ip in adapter.get("ipv4", [])}
    for adapter in sorted(adapters, key=lambda item: not item.get("default", False)):
        if not adapter.get("enabled"):
            continue
        for ip in adapter.get("ipv4", []):
            if not is_local_ipv4(ip["address"]):
                continue
            subnet = ipaddress.IPv4Interface(f'{ip["address"]}/{max(ip["network_prefix"], 24)}').network
            for address in subnet.hosts():
                host = str(address)
                if host not in local_addresses:
                    hosts[host] = None
                if len(hosts) >= _MAX_DISCOVERY_HOSTS:
                    return list(hosts)
    return list(hosts)


async def discover_dts(
    hosts: Iterable[str], inverter_sn: str, *, neighbors: set[str] | None = None,
) -> list[LocalEndpoint]:
    """Probe a bounded set of candidates and retain matching gateway identities."""
    limit = asyncio.Semaphore(32)

    async def probe(host: str) -> LocalEndpoint | None:
        async with limit:
            try:
                return await LocalDtsClient(host, connect_timeout=3).identify(inverter_sn)
            except (OSError, EOFError, ValueError):
                return None

    candidates = list(hosts)
    if neighbors:
        candidates.sort(key=lambda host: host not in neighbors)
    endpoints = await asyncio.gather(*(probe(host) for host in candidates))
    return [endpoint for endpoint in endpoints if endpoint is not None]
