"""Fetch rows from a Socrata open-data portal (data.<city>.gov/resource/<id>).

Many US cities publish building permits on Socrata. Find a dataset on the
city's portal, copy the dataset id from its URL (e.g. ``abcd-1234``), and
optionally narrow it with a SoQL ``$where`` filter, for example::

    issue_date >= '2000-01-01' AND (upper(description) like '%ROOF%' OR upper(work_class) = 'NEW')

An app token (free from the portal) raises the rate limit; set SOCRATA_APP_TOKEN.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

from . import session

PAGE_SIZE = 50_000


def _flatten(row: dict) -> dict:
    flat = {}
    for key, value in row.items():
        if isinstance(value, dict) and "human_address" in value:
            flat[key] = value  # location column: keep the object for coordinate parsing
        elif isinstance(value, dict) and "url" in value:
            flat[key] = value["url"]
        else:
            flat[key] = value
    return flat


def fetch(domain: str, dataset: str, where: str | None = None, limit: int | None = None,
          app_token: str | None = None) -> Iterator[dict]:
    domain = domain.replace("https://", "").replace("http://", "").strip("/")
    url = f"https://{domain}/resource/{dataset}.json"
    s = session()
    token = app_token or os.environ.get("SOCRATA_APP_TOKEN")
    if token:
        s.headers["X-App-Token"] = token
    offset, fetched = 0, 0
    while True:
        page = PAGE_SIZE if limit is None else min(PAGE_SIZE, limit - fetched)
        if page <= 0:
            return
        params = {"$limit": page, "$offset": offset, "$order": ":id"}
        if where:
            params["$where"] = where
        resp = s.get(url, params=params, timeout=120)
        resp.raise_for_status()
        rows = resp.json()
        for row in rows:
            yield _flatten(row)
        fetched += len(rows)
        offset += len(rows)
        if len(rows) < page:
            return
