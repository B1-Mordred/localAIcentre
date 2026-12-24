"""Delegate public DNS/connect checks only to B1's isolated Firecrawl stack.

The UI has no external route or public DNS. Firecrawl and its browser are on
internal networks and can reach the Internet only via the existing Squid proxy,
which rejects non-public destinations after resolving them. Never select this
path for arbitrary third-party loader endpoints or local/direct HTTP clients.
"""

import ipaddress
from urllib.parse import urlsplit


def uses_managed_firecrawl(config, fallback_engine=None, fallback_url=None):
    config = config or {}
    engine = config.get('web.loader.engine', config.get('web_loader_engine'))
    endpoint = config.get('web.loader.firecrawl_api_url', config.get('firecrawl_api_url'))
    engine = fallback_engine if engine is None else engine
    endpoint = fallback_url if endpoint is None else endpoint
    return engine == 'firecrawl' and str(endpoint or '').rstrip('/') == 'http://tool-firecrawl:3002'


def managed_public_urls(urls, valid_syntax, global_address, host_allowed):
    """Validate locally without DNS; the mandatory proxy validates resolved IPs.

    Keep upstream syntax, filter-list and embedded-IPv4 checks. Reject credentials,
    confusing encodings/characters, nonstandard ports and literal private IPs
    before handing a URL to the managed service. Names resolving to private IPs
    and redirects to those addresses are blocked by the proxy at connection time.
    """
    valid = []
    for url in urls:
        if not isinstance(url, str) or not valid_syntax(url):
            continue
        if any(ord(ch) <= 32 or ord(ch) == 127 or ch == '\\' for ch in url):
            continue
        try:
            parsed = urlsplit(url)
            host = parsed.hostname or ''
            if (parsed.scheme not in {'http', 'https'} or not host
                    or parsed.username is not None or parsed.password is not None
                    or parsed.port not in {None, 80, 443} or '%' in host
                    or not host_allowed(host)):
                continue
            try:
                ipaddress.ip_address(host)
            except ValueError:
                # Dotless/internal names are never useful public-web sources.
                name = host.rstrip('.').lower()
                if '.' not in name or name.endswith(('.localhost', '.local', '.internal', '.lan', '.germering')):
                    continue
            else:
                if not global_address(host):
                    continue
        except (ValueError, TypeError):
            continue
        valid.append(url)
    return valid
