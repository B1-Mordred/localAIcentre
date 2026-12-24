"""Avoid impossible direct-network preflights for B1's managed Firecrawl only."""

from pathlib import Path


ROOT = Path('/app/backend/open_webui/retrieval')
LOADER_OLD = '''    # Check if the URLs are valid
    safe_urls = safe_validate_urls([urls] if isinstance(urls, str) else urls)'''
LOADER_NEW = '''    # B1's isolated UI delegates public DNS and connection checks to the
    # mandatory filtered proxy behind its private Firecrawl service only.
    from open_webui.b1_web_fetch import uses_managed_firecrawl, managed_public_urls
    candidate_urls = [urls] if isinstance(urls, str) else urls
    if uses_managed_firecrawl(config):
        def public_address(host):
            _assert_addresses_allowed([host])
            addr = ipaddress.ip_address(host)
            return all(ip.is_global and not ip.is_multicast for ip in [addr, *_embedded_ipv4(addr)])

        safe_urls = managed_public_urls(
            candidate_urls,
            lambda u: validators.url(u) is True,
            public_address,
            lambda h: not WEB_FETCH_FILTER_LIST or is_host_allowed(h, WEB_FETCH_FILTER_LIST),
        )
    else:
        safe_urls = safe_validate_urls(candidate_urls)'''
CONTENT_OLD = '''    # Validate URL before making any request (blocks private IPs, non-HTTP, filter list)
    validate_url(url)'''
CONTENT_NEW = '''    # B1: no local DNS, HTTP probe, or YoutubeLoader outside the managed
    # fetch network. get_web_loader retains syntax/filter checks; the mandatory
    # proxy validates resolved addresses, including redirect destinations.
    from open_webui.b1_web_fetch import uses_managed_firecrawl
    if uses_managed_firecrawl(config):
        loader = get_web_loader(url, config)
        docs = loader.load()
        content = ' '.join(doc.page_content for doc in docs)
        if not content.strip():
            raise ValueError('No readable page text was retrieved by the managed web loader')
        return content, docs

    # Validate URL before making any request (blocks private IPs, non-HTTP, filter list)
    validate_url(url)'''


def patch_managed_fetch(root: Path = ROOT):
    updates = []
    for relative, old, new in [('web/utils.py', LOADER_OLD, LOADER_NEW), ('utils.py', CONTENT_OLD, CONTENT_NEW)]:
        path = root / relative
        source = path.read_text(encoding='utf-8')
        if source.count(new) == 1:
            continue
        if source.count(old) != 1:
            raise RuntimeError(f'Open WebUI managed fetch anchor changed: {relative}')
        updated = source.replace(old, new, 1)
        compile(updated, str(path), 'exec')
        updates.append((path, updated))
    for path, updated in updates:
        path.write_text(updated, encoding='utf-8')


if __name__ == '__main__':
    patch_managed_fetch()
