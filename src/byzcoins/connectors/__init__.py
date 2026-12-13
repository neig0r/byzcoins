"""Shared HTTP helpers and registry of Phase 2 museum & archaeological connectors."""

from __future__ import annotations

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

USER_AGENT = "byzcoins/0.1.0 (+https://github.com/byzcoins; academic numismatic research)"


def make_http_client(timeout_s: float = 25.0) -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(timeout_s),
        follow_redirects=True,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/xml, application/json, text/html;q=0.8, */*;q=0.5",
        },
    )


@retry(
    reraise=True,
    stop=stop_after_attempt(3),
    wait=wait_exponential(multiplier=1, min=1, max=8),
    retry=retry_if_exception_type((httpx.TransportError, httpx.TimeoutException)),
)
def fetch_url(client: httpx.Client, url: str, **kwargs) -> httpx.Response:
    resp = client.get(url, **kwargs)
    resp.raise_for_status()
    return resp
