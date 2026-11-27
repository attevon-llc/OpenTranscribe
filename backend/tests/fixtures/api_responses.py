"""Reading a response the way most API tests do: expect success, then look at the body."""

from __future__ import annotations

from typing import Any


def ok_json(response) -> Any:
    """Return the JSON body of ``response`` after asserting that it is a 200.

    The failure message is the response text, so a 4xx/5xx shows its own detail.
    """
    assert response.status_code == 200, response.text
    return response.json()
