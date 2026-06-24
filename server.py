"""
Veloce MCP Server
=================

A read-only Model Context Protocol server that lets restaurant staff talk to
their Veloce POS data in natural language. Built with the FastMCP SDK.

Exposes the most question-worthy Veloce endpoints as tools, the location list as
a resource, and a daily-briefing prompt. All operations are read-only.

Run it for local testing with the MCP Inspector:
    mcp dev server.py
Or register it with an MCP client (e.g. Claude Desktop) — see README.md.
"""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP

import veloce_client as vc
from config import LOCATIONS, load_lto_items, save_lto_items

mcp = FastMCP("Veloce", log_level="ERROR")


# =============================================================================
# RESOURCE — the list of locations this server can reach
# =============================================================================
@mcp.resource("veloce://locations", mime_type="application/json")
def locations_resource() -> list[dict]:
    """All locations this server has credentials for."""
    return [{"name": name, "email": creds["email"]} for name, creds in LOCATIONS.items()]


# =============================================================================
# TOOLS
# =============================================================================
@mcp.tool()
def list_locations() -> list[dict]:
    """List the locations available to query.

    Returns each location's friendly name. Use these names with the other tools.
    """
    return [{"name": name} for name in LOCATIONS]


@mcp.tool()
def get_sales_summary(
    location: str,
    from_date: str | None = None,
    to_date: str | None = None,
) -> dict:
    """Get an overall sales summary for a location over a date range.

    Returns gross sales, net sales, discounts, taxes and transaction counts
    (whatever the Veloce API provides). Dates are YYYY-MM-DD; if omitted,
    defaults to today.
    """
    f, t = vc.normalize_range(from_date, to_date)
    data = vc.api_get(location, "/sales/locations", {
        "locationIDs": [vc.get_location_id(location)],
        "from": f,
        "to": t,
        "consolidated": True,
    })
    if isinstance(data, dict) and data.get("content"):
        return data["content"][0]
    if isinstance(data, list) and data:
        return data[0]
    return {"note": "No sales data returned for this range.", "raw": data}


@mcp.tool()
def get_daily_sales(
    location: str,
    from_date: str,
    to_date: str,
) -> list:
    """Get day-by-day sales for a location over a date range (YYYY-MM-DD).

    Useful for spotting trends or comparing days within a period.
    """
    f, t = vc.normalize_range(from_date, to_date)
    return vc.api_get(location, "/sales/locations", {
        "locationIDs": [vc.get_location_id(location)],
        "from": f,
        "to": t,
        "groupByDate": True,
    })


@mcp.tool()
def get_payment_breakdown(
    location: str,
    from_date: str | None = None,
    to_date: str | None = None,
) -> list:
    """Get sales broken down by payment / tender type (cash, debit/credit,
    Uber, Skip, DoorDash, gift card, etc.) for a location and date range.
    """
    f, t = vc.normalize_range(from_date, to_date)
    return vc.api_get(location, "/sales/tenderTypes", {
        "locationIDs": [vc.get_location_id(location)],
        "from": f,
        "to": t,
    })


@mcp.tool()
def get_top_products(
    location: str,
    from_date: str,
    to_date: str,
    limit: int = 20,
    sort_by: str = "sales",
) -> list:
    """Get top-selling products for a location over a date range.

    sort_by: "sales" (dollar amount, default) or "quantity" (units sold).
    limit: how many products to return (default 20). Dates are YYYY-MM-DD.
    """
    f, t = vc.normalize_range(from_date, to_date)
    rows = vc.api_get(location, "/sales/products", {
        "locationID": vc.get_location_id(location),
        "from": f,
        "to": t,
        "groupByName": True,
    })
    if not isinstance(rows, list):
        return rows

    def _amount(r):
        return r.get("salesAmount", 0) or 0

    def _qty(r):
        return r.get("quantity", 0) or 0

    key = _qty if sort_by.lower().startswith("q") else _amount
    rows_sorted = sorted(rows, key=key, reverse=True)
    return rows_sorted[: max(1, limit)]


@mcp.tool()
def get_category_sales(
    location: str,
    from_date: str,
    to_date: str,
    level: str = "category",
) -> list:
    """Get sales grouped by menu category for a location and date range.

    level: "category" for big divisions (e.g. Food, Beverage) or
    "subcategory" for divisions (finer grouping). Dates are YYYY-MM-DD.
    """
    f, t = vc.normalize_range(from_date, to_date)
    endpoint = "/sales/divisions" if level.lower().startswith("sub") else "/sales/bigDivisions"
    return vc.api_get(location, endpoint, {
        "locationID": vc.get_location_id(location),
        "from": f,
        "to": t,
    })


@mcp.tool()
def get_hourly_sales(location: str, day: str) -> list:
    """Get sales broken down by hour for a single day (YYYY-MM-DD).

    Useful for finding peak hours / staffing patterns.
    """
    vc._validate_date(day)
    return vc.api_get(location, "/sales/hourly", {
        "locationID": vc.get_location_id(location),
        "day": f"{day}T00:00:00Z",
    })


@mcp.tool()
def get_service_mode_sales(
    location: str,
    from_date: str,
    to_date: str,
) -> list:
    """Get sales by service mode (dine-in, takeout, delivery, etc.) for a
    location over a date range (YYYY-MM-DD).
    """
    f, t = vc.normalize_range(from_date, to_date)
    return vc.api_get(location, "/sales/modes", {
        "locationID": vc.get_location_id(location),
        "from": f,
        "to": t,
    })


@mcp.tool()
def get_employee_sales(
    location: str,
    from_date: str,
    to_date: str,
) -> list:
    """Get per-employee (per-server) sales totals for a location over a date
    range (YYYY-MM-DD), sorted by sales amount descending.

    Joins the per-employee sales aggregate (which returns employee IDs) with the
    employee directory (which maps IDs to names).
    """
    f, t = vc.normalize_range(from_date, to_date)
    loc_id = vc.get_location_id(location)

    # 1. Per-employee totals (keyed by employee id)
    agg = vc.api_get(location, "/sales/locations/employees", {
        "locationIDs": [loc_id],
        "from": f,
        "to": t,
    })
    employees = []
    if isinstance(agg, dict) and agg.get("content"):
        employees = agg["content"][0].get("employees", [])

    # 2. Map employee id -> name
    directory = vc.api_get(location, "/employees", {"locationIDs": [loc_id]})
    name_by_id = (
        {e.get("id"): e.get("name", "Unknown") for e in directory}
        if isinstance(directory, list)
        else {}
    )

    result = [
        {
            "employee": name_by_id.get(emp.get("id"), "Unknown"),
            "sales_count": emp.get("salesCount", 0),
            "sales_amount": round(emp.get("salesAmount", 0) or 0, 2),
        }
        for emp in employees
    ]
    result.sort(key=lambda x: x["sales_amount"], reverse=True)
    return result


@mcp.tool()
def get_refunds_and_voids(
    location: str,
    from_date: str,
    to_date: str,
) -> dict:
    """Get refunds and voids for a location over a date range (YYYY-MM-DD).

    Useful for loss prevention and spotting unusual exception activity.
    """
    f, t = vc.normalize_range(from_date, to_date)
    loc_id = vc.get_location_id(location)
    params = {"locationIDs": [loc_id], "from": f, "to": t}
    return {
        "refunds": vc.api_get(location, "/transactions/refunds", params),
        "voids": vc.api_get(location, "/transactions/voids", params),
    }


# =============================================================================
# WEEKLY REPORT TOOLS (reproduce the veloce_weekly_reports.py logic)
# =============================================================================
@mcp.tool()
def get_upsell_report(location: str, from_date: str, to_date: str) -> dict:
    """Server upsell-performance report for a location over a date range.

    Upsells = the entire BEVERAGES category + the FOOD > FOOD UPGRADES division
    + the FOOD > SIDES division, expressed per server and as a % of that
    server's total sales. Returns the same JSON structure as the weekly script.
    Dates are YYYY-MM-DD (typically a Mon-Sun week).
    """
    f, t = vc.normalize_range(from_date, to_date)
    data = vc.fetch_employee_detail(location, f, t)
    totals, names = data["employee_totals"], data["employee_map"]
    active = data["active_employee_ids"]

    emp_upsell = {eid: {"beverages": 0.0, "food_upgrades": 0.0, "sides": 0.0} for eid in active}
    for sale in data["detail_data"]:
        eid = sale.get("employeeId")
        if eid not in emp_upsell:
            continue
        amt = sale.get("salesAmount", 0) or 0
        category = (sale.get("bigDivision") or {}).get("name", "").upper()
        division = (sale.get("division") or {}).get("name", "").upper()
        if category == "BEVERAGES":
            emp_upsell[eid]["beverages"] += amt
        elif category == "FOOD" and division == "FOOD UPGRADES":
            emp_upsell[eid]["food_upgrades"] += amt
        elif category == "FOOD" and division == "SIDES":
            emp_upsell[eid]["sides"] += amt

    servers = []
    team_sales = team_upsell = 0.0
    for eid in active:
        total_sales = totals[eid]["sales_amount"]
        u = emp_upsell[eid]
        upsell_total = u["beverages"] + u["food_upgrades"] + u["sides"]
        team_sales += total_sales
        team_upsell += upsell_total
        servers.append({
            "name": names.get(eid, "Unknown"),
            "total_sales": round(total_sales, 2),
            "upsell_total": round(upsell_total, 2),
            "upsell_percent": round((upsell_total / total_sales * 100) if total_sales else 0, 1),
            "beverages": round(u["beverages"], 2),
            "food_upgrades": round(u["food_upgrades"], 2),
            "sides": round(u["sides"], 2),
        })
    servers.sort(key=lambda x: x["upsell_total"], reverse=True)
    return {
        "report": "upsell",
        "location": location,
        "period": {"from": from_date, "to": to_date},
        "team_totals": {
            "total_sales": round(team_sales, 2),
            "total_upsell": round(team_upsell, 2),
            "upsell_percent": round((team_upsell / team_sales * 100) if team_sales else 0, 1),
        },
        "servers": servers,
    }


@mcp.tool()
def get_lto_report(
    location: str,
    from_date: str,
    to_date: str,
    lto_items: list[str] | None = None,
) -> dict:
    """Limited Time Offer sales report per server for a location/date range.

    Matches sold items against the tracked LTO list (case-insensitive substring).
    If `lto_items` is omitted, uses the saved list (see get_lto_items /
    set_lto_items). Returns the same JSON structure as the weekly script.
    """
    items_to_match = [i.upper().strip() for i in lto_items] if lto_items else load_lto_items()
    f, t = vc.normalize_range(from_date, to_date)
    data = vc.fetch_employee_detail(location, f, t)
    totals, names = data["employee_totals"], data["employee_map"]
    active = data["active_employee_ids"]

    def _is_lto(name: str) -> bool:
        n = name.upper().strip()
        return any(lto in n for lto in items_to_match)

    emp_lto: dict[str, dict] = {}
    for sale in data["detail_data"]:
        eid = sale.get("employeeId")
        if eid not in totals:
            continue
        item_name = (sale.get("item") or {}).get("name", "")
        if not _is_lto(item_name):
            continue
        rec = emp_lto.setdefault(eid, {"quantity": 0, "sales_amount": 0.0})
        rec["quantity"] += sale.get("quantity", 0) or 0
        rec["sales_amount"] += sale.get("salesAmount", 0) or 0

    servers = []
    team_sales = team_lto_sales = 0.0
    team_lto_qty = 0
    for eid in active:
        total_sales = totals[eid]["sales_amount"]
        lto = emp_lto.get(eid, {"quantity": 0, "sales_amount": 0.0})
        team_sales += total_sales
        team_lto_sales += lto["sales_amount"]
        team_lto_qty += lto["quantity"]
        servers.append({
            "name": names.get(eid, "Unknown"),
            "total_sales": round(total_sales, 2),
            "lto_sales": round(lto["sales_amount"], 2),
            "lto_quantity": lto["quantity"],
            "lto_percent": round((lto["sales_amount"] / total_sales * 100) if total_sales else 0, 1),
        })
    servers.sort(key=lambda x: x["lto_sales"], reverse=True)
    return {
        "report": "lto",
        "location": location,
        "period": {"from": from_date, "to": to_date},
        "lto_items_tracked": items_to_match,
        "team_totals": {
            "total_sales": round(team_sales, 2),
            "total_lto_sales": round(team_lto_sales, 2),
            "total_lto_quantity": team_lto_qty,
            "lto_percent": round((team_lto_sales / team_sales * 100) if team_sales else 0, 1),
        },
        "servers": servers,
    }


@mcp.tool()
def get_avm_report(location: str, from_date: str, to_date: str) -> dict:
    """Average Meal Value report (net sales / meal count) with a daily breakdown
    for a location over a date range (YYYY-MM-DD).
    """
    from datetime import datetime as _dt
    f, t = vc.normalize_range(from_date, to_date)
    daily = vc.api_get(location, "/sales/locations", {
        "locationIDs": [vc.get_location_id(location)],
        "from": f, "to": t, "groupByDate": True,
    })
    if not isinstance(daily, list):
        daily = []

    days = []
    total_sales = 0.0
    total_meals = 0
    for rec in daily:
        sales = rec.get("salesAmount", 0) or 0
        meals = rec.get("mealCount", 0) or 0
        date_str = (rec.get("accountingTime") or rec.get("date") or "")[:10]
        dow = ""
        if date_str:
            try:
                dow = _dt.strptime(date_str, "%Y-%m-%d").strftime("%A")
            except ValueError:
                pass
        total_sales += sales
        total_meals += meals
        days.append({
            "date": date_str,
            "day_of_week": dow,
            "net_sales": round(sales, 2),
            "meal_count": meals,
        })
    days.sort(key=lambda x: x["date"])
    return {
        "report": "avm",
        "location": location,
        "period": {"from": from_date, "to": to_date},
        "summary": {
            "total_sales": round(total_sales, 2),
            "total_meal_count": total_meals,
            "avg_meal_value": round(total_sales / total_meals, 2) if total_meals else 0,
            "days_count": len(days),
        },
        "days": days,
    }


# =============================================================================
# LTO DISCOVERY & LIST MANAGEMENT
# =============================================================================
@mcp.tool()
def get_lto_items() -> list[str]:
    """Return the LTO item names currently tracked by get_lto_report."""
    return load_lto_items()


@mcp.tool()
def set_lto_items(items: list[str]) -> dict:
    """Replace the tracked LTO item list (used by get_lto_report when no list is
    passed). Names are stored uppercased and matched as case-insensitive
    substrings, so partial names like 'BLUEBERRY' will match any blueberry item.
    """
    saved = save_lto_items(items)
    return {"saved": True, "lto_items": saved}


@mcp.tool()
def search_menu_items(
    location: str,
    keyword: str,
    from_date: str | None = None,
    to_date: str | None = None,
) -> list[dict]:
    """Find sold menu items whose name contains a keyword (case-insensitive).

    Searches items that sold in the given range; if dates are omitted, looks at
    roughly the last 90 days. Handy for locating candidate LTO items by name.
    """
    if not from_date and not to_date:
        from_date, to_date = vc.preceding_range(
            vc.normalize_range(None, None)[1][:10], days=90
        )
    f, t = vc.normalize_range(from_date, to_date)
    items = vc.fetch_item_sales(location, f, t)
    kw = keyword.upper().strip()
    matches = [v for v in items.values() if kw in v["name"].upper()]
    matches.sort(key=lambda x: x["sales_amount"], reverse=True)
    return matches


@mcp.tool()
def find_new_items(
    location: str,
    recent_from: str,
    recent_to: str,
    baseline_from: str | None = None,
    baseline_to: str | None = None,
) -> list[dict]:
    """Surface items that sold in a recent period but NOT in an earlier baseline.

    These are likely newly introduced items (e.g. new LTOs). If the baseline
    period is omitted, it defaults to the 90 days immediately before recent_from.
    All dates YYYY-MM-DD. Results are sorted by recent sales, descending.
    """
    if not baseline_from or not baseline_to:
        baseline_from, baseline_to = vc.preceding_range(recent_from, days=90)
    rf, rt = vc.normalize_range(recent_from, recent_to)
    bf, bt = vc.normalize_range(baseline_from, baseline_to)
    recent = vc.fetch_item_sales(location, rf, rt)
    baseline = vc.fetch_item_sales(location, bf, bt)
    baseline_names = {n.upper() for n in baseline}
    new_items = [v for n, v in recent.items() if n.upper() not in baseline_names]
    new_items.sort(key=lambda x: x["sales_amount"], reverse=True)
    return new_items


# =============================================================================
# PROMPT — a ready-made daily briefing
# =============================================================================
@mcp.prompt()
def daily_briefing(location: str, day: str) -> str:
    """Generate a concise end-of-day sales briefing for a location and date."""
    return (
        f"Give me an end-of-day sales briefing for the {location} location on {day}. "
        f"Use get_sales_summary for the headline numbers, get_payment_breakdown for how "
        f"guests paid, get_top_products for the best sellers, get_hourly_sales for the "
        f"busiest hours, and get_refunds_and_voids to flag any unusual activity. "
        f"Summarize it for a restaurant manager in a few short paragraphs, in CAD, and "
        f"call out anything that looks off."
    )


if __name__ == "__main__":
    mcp.run()
