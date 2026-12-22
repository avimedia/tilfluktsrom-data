#!/usr/bin/env python3
"""Publish a freshly fetched file to docs/ only if the shelters really changed.

    python3 publish.py <country> [<new file>]

Without <new file>, the fetch script has already written docs/<country>_shelters.json.
The new file is compared with the committed one on the fields the apps use. Extraction
dates, ids and row order are ignored: they change on every fetch in some sources, and
each new file makes every phone download it again.

Unchanged: the committed file is kept byte for byte (same sha256 in the manifest).
Either way status/<country>.json records that the source was checked today, which
generate_manifest.py publishes as "lastChecked". A fetch that fails must not get here.

A file with far fewer shelters than the published one is refused; pass --allow-shrink after
checking that the source really shrank.

--source-date YYYY-MM-DD is also stored, for fetchers that can skip a version of the
source they have already handled (Poland).
"""

import argparse
import json
import subprocess
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
# The apps reject a file that lost half its shelters; stop well before that.
MINIMUM_RETAINED = 0.8
APP_PROPERTIES = ("plasser", "adresse", "adresse_avstand", "sted", "dostepnosc")


def content(raw: bytes) -> Counter:
    """The shelters as the apps see them, regardless of order."""
    return Counter(
        json.dumps(
            [f["geometry"]["coordinates"], [f["properties"].get(key) for key in APP_PROPERTIES]],
            ensure_ascii=False,
        )
        for f in json.loads(raw)["features"]
    )


def committed(path: str, root: Path = ROOT):
    """The file's bytes in the last commit, or None if it isn't there."""
    result = subprocess.run(["git", "show", f"HEAD:{path}"], cwd=root, capture_output=True)
    return result.stdout if result.returncode == 0 else None


def publish(country: str, new_file: Path = None, source_date: str = None, root: Path = ROOT, allow_shrink: bool = False) -> bool:
    """Returns True if docs/<country>_shelters.json changed."""
    name = f"docs/{country}_shelters.json"
    target = root / name
    new = (new_file or target).read_bytes()
    old = committed(name, root)

    new_content = content(new)
    if not new_content:
        raise SystemExit(f"❌ {country}: the new file has no shelters; not publishing")
    old_content = content(old) if old else Counter()
    new_count, old_count = sum(new_content.values()), sum(old_content.values())
    if new_count < old_count * MINIMUM_RETAINED and not allow_shrink:
        raise SystemExit(f"❌ {country}: only {new_count} shelters, {old_count} are published; not publishing")
    changed = old_content != new_content
    target.parent.mkdir(exist_ok=True)
    target.write_bytes(new if changed else old)
    if new_file and new_file.resolve() != target.resolve():
        new_file.unlink()

    status = {"lastChecked": datetime.now(timezone.utc).strftime("%Y-%m-%d")}
    if source_date:
        status["sourceDate"] = source_date
    status_path = root / "status" / f"{country}.json"
    status_path.parent.mkdir(exist_ok=True)
    status_path.write_text(json.dumps(status, indent=2) + "\n", encoding="utf-8")

    print(f"{country}: {'shelters changed, new file published' if changed else 'shelters unchanged, file kept'}")
    return changed


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("country")
    parser.add_argument("new_file", nargs="?", type=Path)
    parser.add_argument("--source-date")
    parser.add_argument("--allow-shrink", action="store_true")
    args = parser.parse_args()
    publish(args.country, args.new_file, args.source_date, allow_shrink=args.allow_shrink)
