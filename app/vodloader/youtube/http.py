"""The one place HTTP requests to Google are made, so tests can replace it."""

import asyncio
import json as jsonlib
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, Optional


class NetworkError(Exception):
    """The request did not get an answer."""


@dataclass
class Response:
    status: int
    headers: Dict[str, str]         # names in lower case
    body: bytes

    def json(self) -> Any:
        try:
            return jsonlib.loads(self.body) if self.body else {}
        except ValueError:
            return {}


Request = Callable[..., Awaitable[Response]]


async def request(
    method: str,
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    params: Optional[Dict[str, Any]] = None,
    json: Any = None,
    data: Any = None,
    timeout: float = 600,
) -> Response:
    import aiohttp

    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
            # 308 means "resume incomplete" in a resumable upload, not a redirect.
            async with session.request(
                method, url, headers=headers, params=params, json=json, data=data, allow_redirects=False,
            ) as response:
                return Response(
                    response.status,
                    {name.lower(): value for name, value in response.headers.items()},
                    await response.read(),
                )
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
        raise NetworkError(str(e) or type(e).__name__) from e
