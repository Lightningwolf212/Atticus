#!/usr/bin/env python3
"""Build data/ships.json from the Star Citizen Wiki API.

starcitizen.tools (the wiki that hosts "List of pledge vehicles") gets its ship data from
this same API, so the numbers match the wiki's ship pages. The wiki's own list page is
rendered with JavaScript and can't be scraped reliably, so we read the API directly.

Usage (needs internet, Python 3.8+, no extra packages):
    python tools/import_ships.py              # pledge vehicles (ships + ground + gravlev)
    python tools/import_ships.py --ships-only # skip ground vehicles and gravlevs
    python tools/import_ships.py --all        # also in-game-only vehicles with no pledge SKU
    python tools/import_ships.py --dry-run    # print the report, don't write ships.json

Please credit api.star-citizen.wiki if you publish anything built on this data.
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://api.star-citizen.wiki/api/vehicles"
UA = "org-fleet-bot-ship-import/1.0 (Star Citizen org Discord bot)"
ROOT = Path(__file__).resolve().parent.parent


# ----------------------------------------------------------------------------- HTTP
def get_json(url, retries=4):
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": UA})
            with urllib.request.urlopen(req, timeout=180) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            if attempt == retries - 1:
                raise
            wait = 3 * (attempt + 1)
            print(f"    request failed ({exc}); retrying in {wait}s")
            time.sleep(wait)


def with_page(url, page):
    parts = urllib.parse.urlsplit(url)
    q = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query) if k != "page"]
    q.append(("page", str(page)))
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(q)))


def next_url(data, current):
    links = data.get("links") if isinstance(data.get("links"), dict) else {}
    if links.get("next"):
        return links["next"], True
    meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
    cur, last = meta.get("current_page"), meta.get("last_page")
    if cur and last:
        return (with_page(current, cur + 1) if cur < last else None), True
    return None, False  # no pagination info found


def fetch_all(api, page_size, delay):
    first = api + ("?" + urllib.parse.urlencode({"page[size]": page_size}) if page_size else "")
    items, seen, url, pages, had_meta = [], set(), first, 0, False
    while url and url not in seen:
        seen.add(url)
        data = get_json(url)
        pages += 1
        batch = data.get("data") or []
        items.extend(batch)
        print(f"  page {pages}: +{len(batch)} (total {len(items)})")
        url, found = next_url(data, url)
        had_meta = had_meta or found
        if url:
            time.sleep(delay)

    if not had_meta and items:
        # Couldn't see pagination metadata: probe ?page=2,3,... until nothing new appears.
        print("  (no pagination metadata found; probing page numbers)")
        known = {v.get("uuid") for v in items}
        page = 2
        while page <= 300:
            batch = (get_json(with_page(first, page)).get("data")) or []
            fresh = [v for v in batch if v.get("uuid") not in known]
            if not fresh:
                break
            items.extend(fresh)
            known.update(v.get("uuid") for v in fresh)
            print(f"  page {page}: +{len(fresh)} (total {len(items)})")
            page += 1
            time.sleep(delay)
    return items


# ----------------------------------------------------------------------------- mapping
def loc(value):
    """Localised dict like {"en_EN": "Small", ...} -> 'Small'."""
    if isinstance(value, dict):
        return value.get("en_EN") or next((v for v in value.values() if v), None)
    return value or None


def num(value, default=0):
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return default


def kind_of(v):
    if v.get("is_spaceship"):
        return "ship"
    if v.get("is_gravlev"):
        return "gravlev"
    if v.get("is_vehicle"):
        return "ground"
    return "other"


def is_pledge(v):
    if v.get("msrp"):
        return True
    return any(s.get("source") == "pledge_store" for s in (v.get("skus") or []))


def score(v):
    """Pick the best record when several share a name (e.g. *_Display variants)."""
    s = 0
    if is_pledge(v):
        s += 4
    if "display" not in (v.get("class_name") or "").lower():
        s += 2
    if v.get("shipmatrix_name") == v.get("name"):
        s += 1
    if (v.get("crew") or {}).get("max"):
        s += 1
    return s


def to_entry(v):
    crew = v.get("crew") or {}
    cmin = num(crew.get("min"), 0) or 1
    cmax = num(crew.get("max"), 0) or cmin
    cmin = min(cmin, cmax)
    career, role = v.get("career"), v.get("role")
    role_text = " / ".join(x for x in (career, role) if x) or None
    notes = []
    status = loc(v.get("production_status"))
    if status and status.lower() not in ("flight-ready", "flight ready"):
        notes.append(f"Status: {status}.")
    if num(v.get("ore_capacity"), 0):
        notes.append(f"Ore capacity: {num(v.get('ore_capacity'))} SCU.")
    return {
        "name": (v.get("name") or "").strip(),
        "manufacturer": (v.get("manufacturer") or {}).get("name"),
        "role": role_text,
        "size": loc(v.get("size")),
        "crew_min": cmin,
        "crew_max": cmax,
        "cargo_scu": num(v.get("cargo_capacity")),
        "scm_speed": num((v.get("speed") or {}).get("scm")),
        "notes": " ".join(notes) or None,
    }


# ----------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(ROOT / "data" / "ships.json"))
    ap.add_argument("--api", default=API, help="override API URL (for testing)")
    ap.add_argument("--all", action="store_true", help="include vehicles with no pledge SKU")
    ap.add_argument("--ships-only", action="store_true", help="exclude ground vehicles and gravlevs")
    ap.add_argument("--page-size", type=int, default=None, help="try page[size]=N to speed up paging")
    ap.add_argument("--delay", type=float, default=0.5, help="seconds between page requests")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    print(f"Fetching {args.api} ...")
    raw = fetch_all(args.api, args.page_size, args.delay)
    if not raw:
        sys.exit("The API returned no vehicles. Nothing written.")

    wanted_kinds = {"ship"} if args.ships_only else {"ship", "gravlev", "ground"}
    report, excluded_nonpledge, excluded_kind = [], [], []

    groups = {}
    for v in raw:
        if not v.get("name") or v.get("is_power_suit"):
            continue
        if kind_of(v) not in wanted_kinds:
            excluded_kind.append(v["name"])
            continue
        if not args.all and not is_pledge(v):
            excluded_nonpledge.append(v["name"])
            continue
        groups.setdefault(v["name"].strip().lower(), []).append(v)

    entries = []
    for key, candidates in groups.items():
        best = max(candidates, key=score)
        if len(candidates) > 1:
            dropped = ", ".join(c.get("class_name") or "?" for c in candidates if c is not best)
            report.append(f"duplicate '{best['name']}': kept {best.get('class_name')}, dropped {dropped}")
        entries.append(to_entry(best))
    entries.sort(key=lambda e: ((e["manufacturer"] or "~").lower(), e["name"].lower()))

    missing_speed = [e["name"] for e in entries if e["scm_speed"] == 0]
    missing_mfr = [e["name"] for e in entries if not e["manufacturer"]]
    by_kind = {}
    for key, candidates in groups.items():
        k = kind_of(max(candidates, key=score))
        by_kind[k] = by_kind.get(k, 0) + 1

    lines = [
        f"API records fetched: {len(raw)}",
        f"Entries written: {len(entries)}  ({', '.join(f'{n} {k}' for k, n in sorted(by_kind.items()))})",
        f"Excluded (no pledge SKU; rerun with --all to include): {len(set(excluded_nonpledge))}",
        *(f"    - {n}" for n in sorted(set(excluded_nonpledge))),
        f"Excluded by vehicle type: {len(set(excluded_kind))}",
        *(f"    - {n}" for n in sorted(set(excluded_kind))),
        f"Duplicate names resolved: {sum(1 for r in report if r.startswith('duplicate'))}",
        *(f"    - {r}" for r in report),
        f"Entries with SCM speed 0 / unknown (normal for ground vehicles & some concepts): {len(missing_speed)}",
        *(f"    - {n}" for n in missing_speed),
        f"Entries with no manufacturer: {len(missing_mfr)}",
        *(f"    - {n}" for n in missing_mfr),
    ]
    text = "\n".join(lines)
    print("\n" + text)

    if args.dry_run:
        print("\n--dry-run: nothing written.")
        return
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.with_suffix(".json.bak").write_text(out.read_text(encoding="utf-8"), encoding="utf-8")
    out.write_text(json.dumps(entries, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (out.parent / "ships_import_report.txt").write_text(text + "\n", encoding="utf-8")
    print(f"\nWrote {len(entries)} ships to {out}")
    print(f"Report saved to {out.parent / 'ships_import_report.txt'}")


if __name__ == "__main__":
    main()
