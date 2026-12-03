"""Fetchers for public open-data portals and the free Census geocoder."""

from __future__ import annotations

import os

import requests

USER_AGENT = "roof-lead-finder/0.1 (open-data client)"


def session() -> requests.Session:
    s = requests.Session()
    s.headers["User-Agent"] = USER_AGENT
    # Respect a custom CA bundle when running behind a corporate proxy.
    bundle = os.environ.get("REQUESTS_CA_BUNDLE") or os.environ.get("SSL_CERT_FILE")
    if bundle:
        s.verify = bundle
    return s
