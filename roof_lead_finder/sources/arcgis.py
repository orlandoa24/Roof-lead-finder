"""Fetch features from an ArcGIS REST FeatureServer/MapServer layer.

Counties often publish permits and parcels (with year built) as ArcGIS layers,
e.g. ``https://services.arcgis.com/.../FeatureServer/0``. Open the layer's page
on the county's open-data hub and copy the "API" / "View API Resources" URL.
"""

from __future__ import annotations

from collections.abc import Iterator

from . import session


def fetch(layer_url: str, where: str = "1=1", limit: int | None = None,
          page_size: int = 2000) -> Iterator[dict]:
    layer_url = layer_url.rstrip("/")
    if layer_url.endswith("/query"):
        layer_url = layer_url[: -len("/query")]
    s = session()
    offset, fetched = 0, 0
    while True:
        page = page_size if limit is None else min(page_size, limit - fetched)
        if page <= 0:
            return
        params = {
            "where": where, "outFields": "*", "returnGeometry": "true", "outSR": "4326",
            "resultOffset": offset, "resultRecordCount": page, "f": "json",
        }
        resp = s.get(f"{layer_url}/query", params=params, timeout=120)
        resp.raise_for_status()
        data = resp.json()
        if "error" in data:
            raise RuntimeError(f"ArcGIS error: {data['error']}")
        features = data.get("features", [])
        for feat in features:
            row = dict(feat.get("attributes") or {})
            geom = feat.get("geometry") or {}
            if "x" in geom and "y" in geom:
                row.setdefault("longitude", geom["x"])
                row.setdefault("latitude", geom["y"])
            elif geom.get("rings"):
                # Parcel polygon: use the average of the outer ring as its point.
                ring = geom["rings"][0]
                row.setdefault("longitude", sum(p[0] for p in ring) / len(ring))
                row.setdefault("latitude", sum(p[1] for p in ring) / len(ring))
            yield row
        fetched += len(features)
        offset += len(features)
        if not features or not data.get("exceededTransferLimit") and len(features) < page:
            return
