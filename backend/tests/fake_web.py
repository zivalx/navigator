"""A fake internet for tests, installed at `httpx.AsyncClient.send`.

That is the one method both the app's httpx providers and
`connectors.SourceClient` go through.
"""
from collections.abc import Callable
from typing import Any

import httpx

Handler = Callable[[httpx.Request], httpx.Response]


class FakeWeb:
    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []
        self._routes: list[tuple[str, str, Handler]] = []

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
        raise RuntimeError(f"unrouted request: {host}{path}")
