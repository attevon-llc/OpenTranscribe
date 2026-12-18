"""An ``urllib`` opener and request type that open ``http`` and ``https`` URLs and nothing else.

``urllib.request.build_opener`` installs ``file:`` and ``ftp:`` handlers, so a URL taken from an
argument or a downloaded document could read a local file. The scripts that fetch URLs share this
module so each one refuses those schemes the same way (ruff S310 asks for it).
"""

from __future__ import annotations

import urllib.parse
import urllib.request

# The handlers build_opener would add, less file:, ftp: and data:.
_HANDLERS = (
    urllib.request.HTTPHandler,
    urllib.request.HTTPSHandler,
    urllib.request.HTTPRedirectHandler,
    urllib.request.HTTPDefaultErrorHandler,
    urllib.request.HTTPErrorProcessor,
)


def http_opener(user_agent: str | None = None) -> urllib.request.OpenerDirector:
    """Build an opener holding only the http(s) handlers.

    Args:
        user_agent: Value for the ``User-Agent`` header of every request, or None for urllib's.

    Returns:
        The opener; ``opener.open(url, timeout=...)`` raises for any other scheme.
    """
    opener = urllib.request.OpenerDirector()
    for handler in _HANDLERS:
        opener.add_handler(handler())
    if user_agent:
        opener.addheaders = [('User-Agent', user_agent)]
    return opener


class HttpRequest(urllib.request.Request):
    """A request that refuses any URL that is not http(s), so ``file:`` and the like never open."""

    def __init__(
        self,
        url: str,
        data: bytes | None = None,
        headers: dict[str, str] | None = None,
        method: str | None = None,
    ) -> None:
        """Build the request, raising ``ValueError`` for a non-http(s) URL."""
        if urllib.parse.urlsplit(url).scheme not in ('http', 'https'):
            msg = f'refusing a non-HTTP URL: {url}'
            raise ValueError(msg)
        super().__init__(url, data=data, headers=headers or {}, method=method)
