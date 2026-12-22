#!/usr/bin/env python3
"""Fetch Polish shelter points (punkty schronienia) and write poland_shelters.json.

Source: dane.gov.pl dataset 28058 "Punkty schronienia w Polsce" (Ministry of the Interior
and the State Fire Service, CC BY 4.0, updated weekly). Its CSV link (gdziesieukryc.pl)
blocks automated downloads, so this reads the rows through the portal's own API.

That API returns at most 100 rows per page and 10,000 rows per query, and its text match
is fuzzy ("pomorskie" also matches "kujawsko-pomorskie"). So each voivodeship is queried
on its own, sorted by id ascending, plus descending when it has more than 10,000 rows;
rows are kept only when the voivodeship matches exactly, and the total must equal the
dataset's row count before anything is written.

Most points are makeshift shelter places (miejsca doraźnego schronienia), not purpose-built
shelters. The source has no capacity, so "plasser" is 0; "dostepnosc" (availability: 24/7,
on request, set hours) is kept for the app. The object type is the same for every row
("Obiekt ochrony ludności"), so it is left out.
"""

import json
import os
import sys
import time

import requests

API = "https://api.dane.gov.pl/1.4"
DATASET_ID = 28058
RESOURCE_ID = 1393918
HEADERS = {"Accept": "application/vnd.api+json; api-version=1.4"}
PAGE_SIZE = 100          # the API rejects larger pages
QUERY_WINDOW = 10_000    # the API fails beyond this many rows per query
OUTPUT_PATH = "poland_shelters.json"
# Finished voivodeships, so a run that fails or times out is resumed by the next one.
PARTIAL_PATH = "partial_poland_shelters.json"
STATUS_PATH = "status/poland.json"
# Refuse to publish if far fewer points than usual come back (~82,000 in October 2026).
MIN_EXPECTED_SHELTERS = 40_000

VOIVODESHIPS = [
    "dolnośląskie", "kujawsko-pomorskie", "lubelskie", "lubuskie", "łódzkie", "małopolskie",
    "mazowieckie", "opolskie", "podkarpackie", "podlaskie", "pomorskie", "śląskie",
    "świętokrzyskie", "warmińsko-mazurskie", "wielkopolskie", "zachodniopomorskie",
]

# Columns in the resource (from the API's headers map).
ID, MUNICIPALITY, COUNTY, VOIVODESHIP, LAT, LON, ADDRESS, AVAILABILITY = (
    "col1", "col5", "col6", "col7", "col8", "col9", "col10", "col11",
)
UNKNOWN_MUNICIPALITY = "Nieznana"
# The source's stand-in when it has no real position: rows from all over Poland share this
# point in the middle of the country. Showing them there would send people to a shelter
# that isn't there, so they are left out.
PLACEHOLDER_POSITION = (52.21593, 19.13442)


def get(path: str, params: dict = None, attempts: int = 8) -> dict:
    for attempt in range(attempts):
        try:
            response = requests.get(f"{API}{path}", params=params, headers=HEADERS, timeout=90)
            if response.status_code < 500 and response.status_code != 429:
                response.raise_for_status()
                return response.json()
        except (requests.ConnectionError, requests.Timeout):
            pass
        if attempt < attempts - 1:
            time.sleep(min(5 * 2 ** attempt, 120))   # the portal is sometimes down for several minutes
    raise RuntimeError(f"{path} kept failing")


def value(row: dict, column: str):
    cell = row["attributes"].get(column)
    return cell.get("val") if isinstance(cell, dict) else None


def fetch_window(voivodeship: str, sort: str, limit: int) -> list:
    rows = []
    for page in range(1, limit // PAGE_SIZE + 2):
        data = get(f"/resources/{RESOURCE_ID}/data", {
            "q": f'{VOIVODESHIP}:"{voivodeship}"',
            "sort": sort,
            "per_page": PAGE_SIZE,
            "page": page,
        })["data"]
        rows += data
        if len(data) < PAGE_SIZE or len(rows) >= limit:
            break
        time.sleep(0.2)
    return rows


def fetch_voivodeship(voivodeship: str, attempts: int = 3) -> dict:
    """All rows of one voivodeship, keyed by id.

    Paging sometimes returns a page twice (seen while the portal reindexes after an
    update), which silently drops another page; so the fetch is repeated until the
    distinct ids match the query's count.
    """
    for attempt in range(attempts):
        count = get(f"/resources/{RESOURCE_ID}/data", {"q": f'{VOIVODESHIP}:"{voivodeship}"', "per_page": 1})["meta"]["count"]
        if count > 2 * QUERY_WINDOW:
            raise RuntimeError(f"{voivodeship}: {count} rows is more than two query windows")
        rows = fetch_window(voivodeship, ID, min(count, QUERY_WINDOW))
        if count > QUERY_WINDOW:
            rows += fetch_window(voivodeship, f"-{ID}", count - QUERY_WINDOW + PAGE_SIZE)
        fetched = len({value(r, ID) for r in rows})
        if fetched == count:
            break
        print(f"  {voivodeship}: got {fetched} of {count} rows, retrying", flush=True)
        time.sleep(30)
    return {value(r, ID): r for r in rows if value(r, VOIVODESHIP) == voivodeship}


def place_name(row: dict) -> str:
    """The locality after the last comma ('ul. Leszczyńska 4, Długie Stare'), else the gmina.

    Warsaw addresses end in the district ('Mokotów') and have no gmina ('Nieznana'), but
    their county is 'Warszawa'; use that, so searching for Warszawa finds them.
    """
    if (value(row, COUNTY) or "").strip() == "Warszawa":
        return "Warszawa"
    address = (value(row, ADDRESS) or "").strip()
    if "," in address:
        locality = address.rsplit(",", 1)[1].strip()
        if locality and not locality[0].isdigit():
            return locality
    municipality = (value(row, MUNICIPALITY) or "").strip()
    return "" if municipality == UNKNOWN_MUNICIPALITY else municipality


def to_feature(row: dict, date: str):
    lat, lon = value(row, LAT), value(row, LON)
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    if (round(lat, 5), round(lon, 5)) == PLACEHOLDER_POSITION:
        return None
    identifier = value(row, ID) or ""
    try:
        number = int(identifier.rsplit("-", 1)[-1], 16)
    except ValueError:
        number = 0
    return {
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)]},
        "properties": {
            "romnr": number,
            "plasser": 0,
            "adresse": (value(row, ADDRESS) or "").strip(),
            "adresse_avstand": None,
            "sted": place_name(row),
            "datauttaksdato": date,
            "dostepnosc": (value(row, AVAILABILITY) or "").strip(),
        },
    }


def has_position(row: dict) -> bool:
    try:
        float(value(row, LAT)), float(value(row, LON))
        return True
    except (TypeError, ValueError):
        return False


def refetch_rows_without_position(rows: dict, attempts: int = 3) -> None:
    """Fetch rows without a usable position again, one by one.

    A page sometimes comes back with ids but no coordinates, which would silently drop
    those shelters (100 in Mazowieckie on 2026-10-28). Rows still without a position
    after this are genuinely missing one in the source and are left out.
    """
    missing = [identifier for identifier, row in rows.items() if not has_position(row)]
    if not missing:
        return
    print(f"  {len(missing)} rows without a position, fetching them again", flush=True)
    for identifier in missing:
        for attempt in range(attempts):
            data = get(f"/resources/{RESOURCE_ID}/data", {"q": f'{ID}:"{identifier}"', "per_page": 5})["data"]
            row = next((r for r in data if value(r, ID) == identifier), None)
            if row and has_position(row):
                rows[identifier] = row
                break
            time.sleep(2 * (attempt + 1))
        time.sleep(0.2)
    still_missing = sum(not has_position(row) for row in rows.values())
    print(f"  {len(missing) - still_missing} recovered, {still_missing} still without a position", flush=True)


def load_partial(date: str) -> dict:
    """Voivodeships already fetched from this version of the source, by name."""
    try:
        with open(PARTIAL_PATH, encoding="utf-8") as f:
            partial = json.load(f)
    except (OSError, ValueError):
        return {}
    if partial.get("sourceDate") != date:
        print("Ignoring progress from another version of the source", flush=True)
        clear_partial()
        return {}
    return partial["voivodeships"]


def save_partial(date: str, voivodeships: dict) -> None:
    with open(PARTIAL_PATH, "w", encoding="utf-8") as f:
        json.dump({"sourceDate": date, "voivodeships": voivodeships}, f, ensure_ascii=False, separators=(",", ":"))


def clear_partial() -> None:
    if os.path.exists(PARTIAL_PATH):
        os.remove(PARTIAL_PATH)


def already_published(date: str) -> bool:
    try:
        with open(STATUS_PATH, encoding="utf-8") as f:
            return bool(date) and json.load(f).get("sourceDate") == date
    except (OSError, ValueError):
        return False


def set_output(name: str, text: str) -> None:
    """Passes a value to later workflow steps; does nothing outside GitHub Actions."""
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write(f"{name}={text}\n")


def main() -> int:
    start = time.time()
    deadline_minutes = float(os.environ.get("FETCH_DEADLINE_MINUTES", "0"))
    dataset = get(f"/datasets/{DATASET_ID}")["data"]["attributes"]
    date = str(dataset.get("modified") or "")[:10]
    set_output("source_date", date)
    if os.environ.get("SKIP_IF_PUBLISHED") == "1" and already_published(date):
        print(f"Dataset updated {date} is already published; nothing to do")
        clear_partial()
        return 0
    total = get(f"/resources/{RESOURCE_ID}/data", {"per_page": 1})["meta"]["count"]
    print(f"Dataset updated {date}, {total} rows", flush=True)

    done = load_partial(date)
    for voivodeship in VOIVODESHIPS:
        if voivodeship in done:
            print(f"  {voivodeship}: {len(done[voivodeship])} (from the previous run)", flush=True)
            continue
        if deadline_minutes and time.time() - start > deadline_minutes * 60:
            print(f"⏱ Time limit reached after {len(done)} voivodeships; progress saved for the next run")
            return 1
        found = fetch_voivodeship(voivodeship)
        print(f"  {voivodeship}: {len(found)} ({(time.time() - start) / 60:.0f} min)", flush=True)
        done[voivodeship] = found
        save_partial(date, done)

    rows = {identifier: row for found in done.values() for identifier, row in found.items()}
    if len(rows) != total:
        clear_partial()   # the saved rows can't be trusted, so the next run starts over
        print(f"❌ Got {len(rows)} rows but the dataset has {total}; not publishing.")
        return 1
    refetch_rows_without_position(rows)
    features = [f for f in (to_feature(r, date) for r in rows.values()) if f]
    print(f"Left out {len(rows) - len(features)} rows without a real position", flush=True)
    features.sort(key=lambda f: f["properties"]["romnr"])  # stable order, so unchanged data gives an unchanged file
    if len(features) < MIN_EXPECTED_SHELTERS:
        print(f"❌ Only {len(features)} points with a position (expected at least {MIN_EXPECTED_SHELTERS}); not publishing.")
        return 1

    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        # Compact JSON: this is the largest file on GitHub Pages, and every deployment counts
        # against the account's Actions storage.
        json.dump({"type": "FeatureCollection", "name": "Punkty schronienia w Polsce", "features": features},
                  f, ensure_ascii=False, separators=(",", ":"))
    clear_partial()
    print(f"✓ Saved {len(features)} points to {OUTPUT_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
