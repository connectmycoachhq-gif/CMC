"""Offline geography for the DMV: ZIP and city lookups plus distances.

The ZIP centroids in data/dmv_zips.json cover VA, MD and DC. This replaces a paid
geocoding API for the MVP; swap in Google Geocoding later for street addresses.
"""
import json
import math
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data" / "dmv_zips.json"


@lru_cache(maxsize=1)
def _zips():
    rows = json.loads(DATA.read_text())
    return {r["zip"]: r for r in rows}


@lru_cache(maxsize=1)
def _cities():
    out = {}
    for r in _zips().values():
        out.setdefault((r["city"].lower(), r["state"]), []).append(r)
    return out


def zip_info(zip_code):
    return _zips().get((zip_code or "").strip()[:5])


def zip_point(zip_code):
    r = zip_info(zip_code)
    return (r["lat"], r["lng"]) if r else None


def in_service_area(zip_code, prefixes):
    z = (zip_code or "").strip()
    return bool(z) and any(z.startswith(p.strip()) for p in prefixes.split(",") if p.strip())


def resolve_place(text, prefixes=None):
    """Turn "22201", "Arlington", "Arlington, VA" or "Silver Spring MD" into (lat, lng, label)."""
    text = (text or "").strip()
    if not text:
        return None
    digits = "".join(ch for ch in text if ch.isdigit())
    if len(digits) == 5:
        r = zip_info(digits)
        if r:
            return r["lat"], r["lng"], f"{r['city']}, {r['state']} {r['zip']}"
        return None
    cleaned = text.replace(",", " ").split()
    state = None
    if cleaned and cleaned[-1].upper() in ("VA", "MD", "DC"):
        state = cleaned[-1].upper()
        cleaned = cleaned[:-1]
    city = " ".join(cleaned).lower()
    if city in ("dc", "washington dc"):
        city, state = "washington", "DC"
    matches = []
    for (c, st), rows in _cities().items():
        if c == city and (state is None or st == state):
            matches.extend(rows)
    if prefixes:
        in_area = [r for r in matches if in_service_area(r["zip"], prefixes)]
        matches = in_area or matches
    if not matches:
        return None
    # When the same city name exists in two states, prefer the one with the most ZIPs.
    by_state = {}
    for r in matches:
        by_state.setdefault(r["state"], []).append(r)
    rows = max(by_state.values(), key=len)
    lat = sum(r["lat"] for r in rows) / len(rows)
    lng = sum(r["lng"] for r in rows) / len(rows)
    return lat, lng, f"{rows[0]['city']}, {rows[0]['state']}"


def miles_between(a, b):
    """Great-circle distance in miles between two (lat, lng) points."""
    if not a or not b or a[0] is None or b[0] is None:
        return None
    lat1, lng1, lat2, lng2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(h))
