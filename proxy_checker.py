import asyncio
import time
from typing import Optional
from urllib.parse import urlparse

import aiohttp
from aiohttp_socks import ProxyConnector

from config import PROXY_CHECK_URL
from storage import list_proxies, mark_proxy_ok, record_proxy_fail


def normalize_proxy(raw: str) -> Optional[str]:
    s = raw.strip()
    if not s:
        return None
    if "://" in s:
        parsed = urlparse(s)
        if parsed.scheme in ("http", "https", "socks4", "socks5", "socks5h") and parsed.hostname and parsed.port:
            return s
        return None
    parts = s.split(":")
    if len(parts) == 2 and parts[1].isdigit():
        return f"http://{parts[0]}:{parts[1]}"
    if len(parts) == 4 and parts[1].isdigit():
        return f"http://{parts[2]}:{parts[3]}@{parts[0]}:{parts[1]}"
    return None


def mask_proxy(proxy_url: str) -> str:
    p = urlparse(proxy_url)
    scheme = p.scheme or "http"
    host = p.hostname or proxy_url
    port = f":{p.port}" if p.port else ""
    auth = "***@" if p.username else ""
    return f"{scheme}://{auth}{host}{port}"


async def test_single_proxy(proxy_url: str, timeout_seconds: int = 10) -> tuple[bool, int]:
    start = time.perf_counter()
    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    try:
        if proxy_url.startswith(("socks4://", "socks5://", "socks5h://")):
            connector = ProxyConnector.from_url(proxy_url)
            async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
                async with session.get(PROXY_CHECK_URL) as resp:
                    ok = resp.status < 500
        else:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(PROXY_CHECK_URL, proxy=proxy_url) as resp:
                    ok = resp.status < 500
        latency = int((time.perf_counter() - start) * 1000)
        return ok, latency
    except Exception:
        return False, 0


async def check_all_proxies() -> dict:
    proxies = await list_proxies()
    if not proxies:
        return {"total": 0, "ok": 0, "failed": 0, "removed": []}

    sem = asyncio.Semaphore(8)
    ok_count = 0
    fail_count = 0
    removed_list: list[str] = []

    async def _worker(px_url: str) -> None:
        nonlocal ok_count, fail_count
        async with sem:
            is_ok, latency = await test_single_proxy(px_url)
        if is_ok:
            await mark_proxy_ok(px_url, latency_ms=latency)
            ok_count += 1
        else:
            _fails, was_removed = await record_proxy_fail(px_url)
            fail_count += 1
            if was_removed:
                removed_list.append(px_url)

    await asyncio.gather(*(_worker(p["proxy_url"]) for p in proxies))
    return {"total": len(proxies), "ok": ok_count, "failed": fail_count, "removed": removed_list}
