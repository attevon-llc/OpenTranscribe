"""``url_origin``: the one parser that turns a request URL into scheme, host and port."""

from __future__ import annotations

import pytest

from app.utils.media_origin import UrlOrigin
from app.utils.media_origin import url_origin


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://M.Example.com/a?m=1", UrlOrigin("https", "m.example.com", 443)),
        ("http://m.example.com", UrlOrigin("http", "m.example.com", 80)),
        ("https://m.example.com:8443/x", UrlOrigin("https", "m.example.com", 8443)),
        ("http://[2001:db8::1]:8080/", UrlOrigin("http", "2001:db8::1", 8080)),
    ],
)
def test_origin_of_a_usable_url(url, expected):
    assert url_origin(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "ftp://m.example.com/x",
        "m.example.com/x",
        "https:///path-only",
        "https://user:pw@m.example.com/x",
        "https://user@m.example.com/x",
        "https://m.example.com:notaport/x",
        "https://m.example.com:99999/x",
        "",
    ],
)
def test_a_url_without_a_usable_origin_has_none(url):
    assert url_origin(url) is None


@pytest.mark.parametrize(
    ("origin", "netloc"),
    [
        (UrlOrigin("https", "m.example.com", 443), "m.example.com"),
        (UrlOrigin("http", "m.example.com", 80), "m.example.com"),
        (UrlOrigin("https", "m.example.com", 8443), "m.example.com:8443"),
        (UrlOrigin("http", "2001:db8::1", 80), "[2001:db8::1]"),
        (UrlOrigin("http", "2001:db8::1", 8080), "[2001:db8::1]:8080"),
    ],
)
def test_netloc_leaves_out_only_the_default_port(origin, netloc):
    assert origin.netloc == netloc
