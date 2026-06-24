"""
Configuration for the Veloce MCP server.

Loads per-location Veloce credentials from environment variables (.env file).
Each location is a separate Veloce account, so each has its own email/password
pair.
"""

import json
import os

from dotenv import load_dotenv

load_dotenv()

# Path to the editable LTO (Limited Time Offer) item list, stored as data so it
# can be updated through a tool/conversation instead of editing code.
_LTO_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "lto_items.json")


def load_lto_items() -> list[str]:
    """Return the current list of tracked LTO item-name substrings (uppercased)."""
    try:
        with open(_LTO_FILE, encoding="utf-8") as fh:
            items = json.load(fh)
        return [str(i).upper().strip() for i in items if str(i).strip()]
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def save_lto_items(items: list[str]) -> list[str]:
    """Overwrite the tracked LTO item list. Returns the normalized saved list."""
    normalized = [str(i).upper().strip() for i in items if str(i).strip()]
    with open(_LTO_FILE, "w", encoding="utf-8") as fh:
        json.dump(normalized, fh, indent=2)
    return normalized


VELOCE_API_BASE = os.getenv("VELOCE_API_BASE", "https://api.posveloce.com").rstrip("/")

# Canonical location names (the friendly names you use) mapped to the
# environment-variable prefix that holds their credentials. These are example
# placeholders — rename them to match your own locations and add or remove
# entries as needed (and update .env / .env.example to match).
_LOCATION_KEYS = ["DOWNTOWN", "MIDTOWN", "UPTOWN", "WESTSIDE", "EASTSIDE"]


def _load_locations() -> dict[str, dict]:
    """Build {DisplayName: {email, password}} from env vars.

    Only locations that have BOTH an email and a password set are included, so
    the server still runs if you have access to a subset of locations.
    """
    locations: dict[str, dict] = {}
    for key in _LOCATION_KEYS:
        email = os.getenv(f"VELOCE_{key}_EMAIL", "").strip()
        password = os.getenv(f"VELOCE_{key}_PASSWORD", "").strip()
        if email and password:
            locations[key.capitalize()] = {"email": email, "password": password}
    return locations


LOCATIONS: dict[str, dict] = _load_locations()


def resolve_location_name(name: str) -> str:
    """Match a user-supplied location name to a canonical key, case-insensitively.

    Raises ValueError listing the available locations if no match is found.
    """
    if not name:
        raise ValueError(
            f"No location specified. Available locations: {', '.join(LOCATIONS) or '(none configured)'}"
        )
    target = name.strip().lower()
    for canonical in LOCATIONS:
        if canonical.lower() == target:
            return canonical
    # Allow partial / prefix matches (e.g. "down" -> "Downtown")
    matches = [c for c in LOCATIONS if c.lower().startswith(target)]
    if len(matches) == 1:
        return matches[0]
    raise ValueError(
        f"Unknown location '{name}'. Available locations: {', '.join(LOCATIONS) or '(none configured)'}"
    )
