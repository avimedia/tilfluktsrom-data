#!/usr/bin/env python3
"""Check that the published shelter data is reachable, consistent and still being refreshed.

Reads what the apps read (GitHub Pages), so it also catches a stuck deployment. Prints a
Markdown list of problems and exits 1 if there are any. Run daily by health_check.yml.
"""

import gzip
import hashlib
import json
import sys
import time
import urllib.request
from datetime import date, datetime, timezone

BASE_URL = "https://avimedia.github.io/tilfluktsrom-data/"
# Days since the source was last checked: the job's schedule plus room for GitHub's delays,
# but less than two missed runs. Sweden is daily, Lithuania monthly, the others weekly.
MAX_AGE_DAYS = {"norway": 10, "sweden": 4, "denmark": 10, "estonia": 10, "lithuania": 38, "poland": 10}


def fetch(name: str, attempts: int = 3) -> bytes:
    # The query string avoids an old copy from the CDN.
    request = urllib.request.Request(f"{BASE_URL}{name}?check={time.time_ns()}", headers={"Accept-Encoding": "gzip"})
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                body = response.read()
                return gzip.decompress(body) if response.headers.get("Content-Encoding") == "gzip" else body
        except OSError:
            if attempt == attempts - 1:
                raise
            time.sleep(10)


def problems_with(country: str, entry: dict, today: date, get=fetch) -> list:
    if entry is None:
        return [f"**{country}**: missing from the manifest"]
    problems = []
    checked = entry.get("lastChecked")
    if not checked:
        problems.append(f"**{country}**: no `lastChecked` in the manifest")
    elif (age := (today - date.fromisoformat(checked)).days) > MAX_AGE_DAYS[country]:
        problems.append(f"**{country}**: source last checked {checked}, {age} days ago (limit {MAX_AGE_DAYS[country]})")
    try:
        body = get(entry["file"])
        if hashlib.sha256(body).hexdigest() != entry["sha256"]:
            problems.append(f"**{country}**: the published file doesn't match the manifest's sha256")
        elif (count := len(json.loads(body)["features"])) != entry["count"] or count == 0:
            problems.append(f"**{country}**: {count} shelters in the file, {entry['count']} in the manifest")
    except (OSError, ValueError, KeyError) as error:
        problems.append(f"**{country}**: the published file can't be read ({error})")
    return problems


def check(get=fetch, today: date = None) -> list:
    today = today or datetime.now(timezone.utc).date()
    try:
        countries = json.loads(get("manifest.json"))["countries"]
    except (OSError, ValueError, KeyError) as error:
        return [f"The manifest can't be read ({error})"]
    return [p for country in MAX_AGE_DAYS for p in problems_with(country, countries.get(country), today, get)]


if __name__ == "__main__":
    found = check()
    # A deployment may be under way, with a new manifest and old files; look again before reporting.
    if found and "--no-retry" not in sys.argv:
        time.sleep(180)
        found = check()
    print("\n".join(f"- {p}" for p in found) if found else "All countries are published, consistent and recently checked.")
    sys.exit(1 if found else 0)
