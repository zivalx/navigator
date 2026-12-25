"""A fake internet for tests, installed at `httpx.AsyncClient.send`.

That is the one method both the app's httpx providers and
`connectors.SourceClient` go through.
"""
from collections.abc import Callable
from typing import Any

import httpx

Handler = Callable[[httpx.Request], httpx.Response]


def safe_url(url: httpx.URL) -> str:
    """Scheme, host and path only: a query string can carry an API key."""
    return f"{url.scheme}://{url.host}{url.path}"


class FakeWeb:
    def __init__(self, on_unrouted: Callable[[str], None] | None = None) -> None:
        """`on_unrouted` records an unrouted request (the conftest network
        guard), so a swallowed error still fails the test."""
        self.calls: list[httpx.Request] = []
        self._routes: list[tuple[str, str, Handler]] = []
        self._on_unrouted = on_unrouted

    def route(
        self,
        host: str,
        path: str,
        *,
        json: Any = None,
        text: str | None = None,
        status: int = 200,
        handler: Handler | None = None,
    ) -> None:
        """Answer `host` + `path` (a prefix if it ends with `*`). Latest wins."""
        if handler is None:
            def handler(request: httpx.Request) -> httpx.Response:
                return httpx.Response(status, json=json, text=text)

        self._routes.append((host, path, handler))

    def respond(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        host, path = request.url.host, request.url.path
        for route_host, route_path, handler in reversed(self._routes):
            if route_path.endswith("*"):
                matched = path.startswith(route_path[:-1])
            else:
                matched = path == route_path
            if route_host == host and matched:
                response = handler(request)
                response.request = request
                return response
        target = f"unrouted request: {safe_url(request.url)}"
        if self._on_unrouted is not None:
            self._on_unrouted(target)
        raise RuntimeError(target)
