"""
Veloce API client for the MCP server.

Handles per-location authentication, in-memory token caching, automatic
re-authentication on 401, and a generic authenticated GET helper. Also resolves
each location's Veloce location_id (the API returns it after login).

The Veloce API is read-only (all GETs) apart from the two auth endpoints, so
this client only ever reads data.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import requests

from config import LOCATIONS, VELOCE_API_BASE, resolve_location_name

# Cache: canonical location name -> {"token": str, "location_id": str}
_SESSION_CACHE: dict[str, dict] = {}

REQUEST_TIMEOUT = 30


# -----------------------------------------------------------------------------
# Authentication
# -----------------------------------------------------------------------------
def _authenticate(email: str, password: str) -> str:
    """POST /users/authenticate and return the bearer token."""
    resp = requests.post(
        f"{VELOCE_API_BASE}/users/authenticate",
        json={"email": email, "password": password},
        timeout=REQUEST_TIMEOUT,
    )
    resp.raise_for_status()
    token = resp.json().get("token")
    if not token:
        raise RuntimeError("Authentication succeeded but no token was returned.")
    return token


def _fetch_primary_location_id(token: str) -> str:
    """Return the first active location_id for an authenticated account."""
    resp = requests.get(
        f"{VELOCE_API_BASE}/locations",
        headers={"Authorization": f"Bearer {token}"},
        timeout=REQUEST_TIMEOUT,
    )
    resp.raise_for_status()
    locs = resp.json()
    active = [loc for loc in locs if loc.get("isActive", False)]
    pool = active or locs
    if not pool:
        raise RuntimeError("Authenticated, but no locations are visible to this account.")
    return pool[0]["id"]


def _get_session(location: str, force_refresh: bool = False) -> dict:
    """Return a cached {token, location_id} session for a location, logging in if needed."""
    canonical = resolve_location_name(location)
    if not force_refresh and canonical in _SESSION_CACHE:
        return _SESSION_CACHE[canonical]

    creds = LOCATIONS[canonical]
    token = _authenticate(creds["email"], creds["password"])
    location_id = _fetch_primary_location_id(token)
    session = {"token": token, "location_id": location_id}
    _SESSION_CACHE[canonical] = session
    return session


# -----------------------------------------------------------------------------
# Generic authenticated GET (with one re-auth retry on 401)
# -----------------------------------------------------------------------------
def api_get(location: str, path: str, params: dict | None = None) -> object:
    """Authenticated GET against the Veloce API for a given location.

    `path` is relative (e.g. "/sales/locations"). Returns parsed JSON.
    Re-authenticates once and retries if the token has expired (401).
    """
    session = _get_session(location)
    url = f"{VELOCE_API_BASE}{path}"

    def _do(tok: str) -> requests.Response:
        return requests.get(
            url,
            headers={"Authorization": f"Bearer {tok}"},
            params=params,
            timeout=REQUEST_TIMEOUT,
        )

    resp = _do(session["token"])
    if resp.status_code == 401:
        session = _get_session(location, force_refresh=True)
        resp = _do(session["token"])
    resp.raise_for_status()
    return resp.json()


def get_location_id(location: str) -> str:
    """Return the Veloce location_id for a friendly location name."""
    return _get_session(location)["location_id"]


# -----------------------------------------------------------------------------
# Date helpers
# -----------------------------------------------------------------------------
def normalize_range(from_date: str | None, to_date: str | None) -> tuple[str, str]:
    """Convert YYYY-MM-DD inputs to full ISO UTC datetimes the API expects.

    Defaults: if both omitted -> today; if only from given -> to = from.
    `from` becomes T00:00:00Z, `to` becomes T23:59:59Z.
    """
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    f = (from_date or to_date or today).strip()
    t = (to_date or from_date or today).strip()
    _validate_date(f)
    _validate_date(t)
    return f"{f}T00:00:00Z", f"{t}T23:59:59Z"


def _validate_date(d: str) -> None:
    try:
        datetime.strptime(d, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"Date '{d}' must be in YYYY-MM-DD format.") from exc


def last_week_range() -> tuple[str, str]:
    """Return (from_date, to_date) as YYYY-MM-DD for the previous Mon-Sun week."""
    today = datetime.now(timezone.utc).date()
    last_monday = today - timedelta(days=today.weekday() + 7)
    last_sunday = last_monday + timedelta(days=6)
    return last_monday.isoformat(), last_sunday.isoformat()


def preceding_range(from_date: str, days: int = 90) -> tuple[str, str]:
    """Return a (from, to) YYYY-MM-DD window of `days` ending the day before from_date.

    Used as a default baseline for new-item detection.
    """
    _validate_date(from_date)
    start = datetime.strptime(from_date, "%Y-%m-%d").date()
    base_to = start - timedelta(days=1)
    base_from = base_to - timedelta(days=days - 1)
    return base_from.isoformat(), base_to.isoformat()


# -----------------------------------------------------------------------------
# Composite fetchers (shared by the weekly-report and discovery tools)
# -----------------------------------------------------------------------------
def fetch_employee_detail(location: str, from_iso: str, to_iso: str) -> dict:
    """Fetch the data bundle the upsell/LTO reports need for one location/range.

    Returns dict with:
      employee_totals      {emp_id: {"sales_amount", "sales_count"}}
      employee_map         {emp_id: name}
      detail_data          list of per-item sale lines (employeeId, item,
                           bigDivision, division, quantity, salesAmount)
      active_employee_ids  list of emp_ids with sales in the range
    """
    loc_id = get_location_id(location)

    # 1. Per-employee sales aggregate
    agg = api_get(location, "/sales/locations/employees", {
        "locationIDs": [loc_id], "from": from_iso, "to": to_iso,
    })
    employee_totals: dict[str, dict] = {}
    active_employee_ids: list[str] = []
    if isinstance(agg, dict) and agg.get("content"):
        for emp in agg["content"][0].get("employees", []):
            emp_id = emp.get("id")
            if emp_id:
                employee_totals[emp_id] = {
                    "sales_amount": emp.get("salesAmount", 0) or 0,
                    "sales_count": emp.get("salesCount", 0) or 0,
                }
                active_employee_ids.append(emp_id)

    # 2. Employee id -> name
    directory = api_get(location, "/employees", {"locationIDs": [loc_id]})
    employee_map = (
        {e.get("id"): e.get("name", "Unknown") for e in directory}
        if isinstance(directory, list) else {}
    )

    # 3. Per-item detail sales lines
    detail_data = api_get(location, f"/locations/{loc_id}/employees/sales", {
        "from": from_iso, "to": to_iso,
    })
    if not isinstance(detail_data, list):
        detail_data = []

    return {
        "employee_totals": employee_totals,
        "employee_map": employee_map,
        "detail_data": detail_data,
        "active_employee_ids": active_employee_ids,
    }


def fetch_item_sales(location: str, from_iso: str, to_iso: str) -> dict[str, dict]:
    """Aggregate per-item sales for a location/range, keyed by item name.

    Each value: {name, category, division, quantity, sales_amount}.
    Source: /locations/{id}/employees/sales (carries item.name + categories).
    """
    loc_id = get_location_id(location)
    raw = api_get(location, f"/locations/{loc_id}/employees/sales", {
        "from": from_iso, "to": to_iso,
    })
    items: dict[str, dict] = {}
    if not isinstance(raw, list):
        return items
    for sale in raw:
        name = (sale.get("item") or {}).get("name", "")
        if not name:
            continue
        entry = items.setdefault(name, {
            "name": name,
            "category": (sale.get("bigDivision") or {}).get("name", ""),
            "division": (sale.get("division") or {}).get("name", ""),
            "quantity": 0,
            "sales_amount": 0.0,
        })
        entry["quantity"] += sale.get("quantity", 0) or 0
        entry["sales_amount"] += sale.get("salesAmount", 0) or 0
    for entry in items.values():
        entry["sales_amount"] = round(entry["sales_amount"], 2)
    return items
