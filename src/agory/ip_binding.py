"""Parse the source networks configured for a simulator API key."""

from functools import lru_cache
from ipaddress import IPv4Network, IPv6Network, ip_address, ip_network

from agory.models import ExchangeError


@lru_cache(maxsize=512)
def _networks(value: str) -> tuple[IPv4Network | IPv6Network, ...]:
    return tuple(ip_network(item) for item in value.split(','))


def validate(value: str) -> None:
    if not value:
        return
    if value.count(',') >= 20:
        raise ExchangeError('59503', 'Each API key can bind up to 20 IP addresses')
    try:
        if len(value) > 1000 or '%' in value or not value.isascii():
            raise ValueError
        _networks(value)
    except ValueError as exc:
        raise ExchangeError('51000', 'Parameter ip error') from exc


def authorize(value: str, peer: str) -> None:
    if not value:
        return
    try:
        address = ip_address(peer)
        if any(address in network for network in _networks(value)):
            return
        source = str(address)
    except ValueError:
        source = ''
    raise ExchangeError(
        '50110', f"Your IP {source} is not included in your API key's IP whitelist."
    )
