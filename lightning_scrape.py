"""Saves the Met Office lightning feed for all the HOCO sites.

GitHub refuses files over 100 MB. The old script kept adding to one file, so once that was full every push was refused and
the strikes of busy days were lost. Now every month has its own file in the folder strikes/ (2026-12.json), and a busy
month is split into 2026-06_1.json, 2026-06_2.json and so on, each at most 10 MB. strikes/index.json lists the files with the time
of their first and last strike, so a page only downloads the file with the day it needs.

Format of every file: {"lightning_strikes": [{"strike_time": ..., "coordinates": [lon, lat]}], "total_strikes": n}
"""
import glob
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

FEED = os.environ.get("LIGHTNING_URL", "https://data.consumer-digital.api.metoffice.gov.uk/v1/lightning")
# A second copy of the same feed. Only its last days are used, to fill a gap after a day on which this script did not run.
BACKUP = os.environ.get("BACKUP_URL", "https://raw.githubusercontent.com/HandryOutlook/lightning_data_new_2026/main/lightning_data_2026_summer.json")
BACKUP_DAYS = 14
MAX_BYTES = int(os.environ.get("MAX_BYTES", 10_000_000))
FOLDER = "strikes"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept": "application/json",
    "Referer": "https://www.metoffice.gov.uk/",
}


def fetch(url, tries=4):
    """Gets one page of the feed. Tries again when it fails, and repairs the stray commas the feed sometimes contains."""
    for attempt in range(1, tries + 1):
        try:
            response = requests.get(url, headers=HEADERS, timeout=90)
            response.raise_for_status()
            try:
                return response.json()
            except ValueError:
                return json.loads(re.sub(r",\s*([\]}])", r"\1", response.text))
        except (requests.exceptions.RequestException, ValueError) as error:
            print(f"Attempt {attempt} of {tries} failed for {url}: {error}")
            if attempt < tries:
                time.sleep(5 * attempt)
    return None


def key(strike):
    lon, lat = strike["coordinates"][:2]
    return strike["strike_time"], float(lon), float(lat)


def to_line(strike):
    return json.dumps({"strike_time": strike["strike_time"], "coordinates": strike["coordinates"][:2]}, separators=(",", ":"))


def month_files(month):
    return glob.glob(f"{FOLDER}/{month}.json") + glob.glob(f"{FOLDER}/{month}_*.json")


def write(path, text):
    """Never leaves a half-written file behind, and leaves an unchanged file alone."""
    if os.path.exists(path):
        with open(path, encoding="utf-8") as file:
            if file.read() == text:
                return
    with open(path + ".tmp", "w", encoding="utf-8", newline="\n") as file:
        file.write(text)
    os.replace(path + ".tmp", path)


def save_month(month, strikes):
    """Adds the strikes that are not there yet, in order of time. Returns how many were new."""
    old_files, known = month_files(month), {}
    for path in old_files:
        with open(path, encoding="utf-8") as file:
            known.update((key(strike), strike) for strike in json.load(file)["lightning_strikes"])
    before = len(known)
    for strike in strikes:
        known.setdefault(key(strike), strike)
    if len(known) == before:
        return 0
    parts, size = [[]], 0
    for _, strike in sorted(known.items()):
        line = to_line(strike)
        if size + len(line) > MAX_BYTES and parts[-1]:
            parts.append([])
            size = 0
        parts[-1].append(line)
        size += len(line) + 2
    names = [f"{FOLDER}/{month}.json"] if len(parts) == 1 else [f"{FOLDER}/{month}_{n}.json" for n in range(1, len(parts) + 1)]
    for path, lines in zip(names, parts):   # one strike per line, so git only has to store what is new
        write(path, '{"lightning_strikes":[\n' + ",\n".join(lines) + f'\n],"total_strikes":{len(lines)}}}\n')
    for path in old_files:
        if path not in names:
            os.remove(path)
    return len(known) - before


def save_index():
    """The list of files with their first and last strike. Written on every run: it also shows that the script still works."""
    files = []
    for path in glob.glob(f"{FOLDER}/20*.json"):
        with open(path, encoding="utf-8") as file:
            strikes = json.load(file)["lightning_strikes"]
        files.append({"file": os.path.basename(path), "from": strikes[0]["strike_time"], "to": strikes[-1]["strike_time"], "strikes": len(strikes)})
    files.sort(key=lambda item: item["from"])
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    total = sum(item["strikes"] for item in files)
    write(f"{FOLDER}/index.json", '{"updated":"%s","total_strikes":%d,"files":[\n%s\n]}\n' % (now, total, ",\n".join(json.dumps(item) for item in files)))
    print(f"{total} strikes in {len(files)} files.")


def save(strikes):
    months, bad = {}, 0
    for strike in strikes:
        try:
            key(strike)
            months.setdefault(re.match(r"\d{4}-\d{2}", strike["strike_time"]).group(), []).append(strike)
        except (KeyError, TypeError, ValueError, AttributeError):
            bad += 1
    for month, items in sorted(months.items()):
        print(f"{month}: {save_month(month, items)} new strikes.")
    if bad:
        print(f"::warning::{bad} strikes had no usable time or place and were skipped.")


def main():
    os.makedirs(FOLDER, exist_ok=True)
    strikes, failed = [], []
    first = fetch(FEED)
    if first is not None:
        strikes += first.get("lightning_strikes", [])
        for chunk in first.get("chunks", []):
            page = fetch(f"{FEED}?chunk={chunk['chunk']}")
            if page is None:
                failed.append(chunk["chunk"])
            else:
                strikes += page.get("lightning_strikes", [])
        print(f"{len(strikes)} strikes in the feed.")
    second = fetch(BACKUP, tries=2) if BACKUP else None
    if second is not None:
        since = (datetime.now(timezone.utc) - timedelta(days=BACKUP_DAYS)).strftime("%Y-%m-%d")
        recent = [strike for strike in second.get("lightning_strikes", []) if str(strike.get("strike_time")) >= since]
        print(f"{len(recent)} strikes of the last {BACKUP_DAYS} days in the second copy.")
        strikes += recent
    save(strikes)
    if first is None:
        sys.exit("The lightning feed could not be read.")   # a failed run sends an e-mail
    save_index()
    if failed:
        print(f"::warning::Parts {failed} of the feed could not be read. Everything else was saved.")


if __name__ == "__main__":
    main()
