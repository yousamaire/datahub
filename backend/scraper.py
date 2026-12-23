"""
Quarry scraper — Data-hub discovery & verification engine.

Pipeline (ported from the Data-hub intelligence engine):
  1. Discovery  -> datahub.discovery.run_full_discovery
       Overture Maps (DuckDB/httpfs), Serper/Google places or DuckDuckGo,
       and the NPI registry for health-related niches.
  2. Enrichment -> datahub.verifier.enrich_batch
       Scans each business website (/about, /team, /contact) for phones,
       emails, social profiles, JSON-LD contacts and decision-makers,
       then scores every record (Confidence Score / Verified status).
  3. Mapping    -> portal record schema consumed by api/ingest and the
       dashboard (Business Name, Phone Number, Public Email, socials,
       decision-maker columns, plus quality metadata).
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import secrets
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

import requests

from datahub import discovery as dh_discovery
from datahub.checks import prep_unscanned
from datahub.states import STATE_HUBS
from datahub.verifier import enrich_batch

STATE_CODES = {code for code, _ in STATE_HUBS.values()}

# Nationwide queries fan out across the largest state markets.
USA_MULTI_STATES = ["California", "Texas", "Florida", "New York"]

USA_PATTERN = re.compile(r"^(usa|u\.?s\.?a?\.?|us|united states|america|nationwide)$", re.IGNORECASE)


def split_industry_location(query: str) -> tuple[str, str]:
    """Split 'roofing contractors in Texas' -> ('roofing contractors', 'Texas')."""
    parts = re.split(r"\b(?:in|near|around|across|within)\b", (query or "").strip(), maxsplit=1, flags=re.IGNORECASE)
    if len(parts) == 2 and parts[1].strip():
        industry = parts[0].strip() or (query or "").strip()
        return industry, parts[1].strip()
    return (query or "").strip(), ""


def normalize_location(location: str) -> str | None:
    """Return a Data-hub compatible location, or None for nationwide (USA) runs."""
    loc = (location or "").strip().strip(",")
    if not loc or USA_PATTERN.match(loc):
        return None
    # Fuzzy-match single-word state typos ("rexas" -> "texas") so state-level
    # discovery still fires instead of falling back to a bogus city lookup.
    if re.fullmatch(r"[A-Za-z]{2,20}", loc):
        low = loc.lower()
        if low not in STATE_HUBS and low.upper() not in STATE_CODES:
            close = difflib.get_close_matches(low, list(STATE_HUBS.keys()), n=1, cutoff=0.78)
            if close:
                loc = close[0]
    # "Austin TX" -> "Austin, TX" so the state code is picked up.
    m = re.match(r"^(.*?)[\s,]+([A-Za-z]{2})$", loc)
    if m and m.group(2).upper() in STATE_CODES and "," not in loc:
        loc = f"{m.group(1).strip()}, {m.group(2).upper()}"
    return loc


def _cand_key(rec: dict) -> str:
    dom = dh_discovery.root_domain(rec.get("Website", ""))
    if dom:
        return dom
    nk = re.sub(r"[^a-z0-9]", "", str(rec.get("Business Name", "")).lower())
    return f"npi_{nk}_{str(rec.get('Location', ''))[:40]}"


def _discover_location(industry: str, location: str, deep_places: bool, errs: list) -> list[dict]:
    try:
        cands, _state_code, _q_count, loc_errs = dh_discovery.run_full_discovery(
            industry, location, deep_places=deep_places
        )
        errs.extend(loc_errs)
        return cands
    except Exception as exc:
        errs.append(f"{location}: {type(exc).__name__}: {exc}")
        return []


def discover_candidates(industry: str, location: str, deep_places: bool, progress_cb=None) -> tuple[list[dict], list[str]]:
    """Run discovery for one location, or fan out across US states for nationwide queries."""
    errs: list[str] = []
    loc = normalize_location(location)

    if loc is None:
        locations = USA_MULTI_STATES
        if progress_cb:
            progress_cb(6, f"Nationwide search — discovering across {len(locations)} states...")
        results: list[list[dict]] = []
        with ThreadPoolExecutor(max_workers=2) as pool:
            futs = [pool.submit(_discover_location, industry, s, deep_places, errs) for s in locations]
            for f in as_completed(futs):
                results.append(f.result())
        raw = [c for group in results for c in group]
    else:
        if progress_cb:
            progress_cb(6, f"Discovering '{industry}' businesses in {loc}...")
        raw = _discover_location(industry, loc, deep_places, errs)

    # Merge + dedupe candidates across sources/states.
    dedup: dict[str, dict] = {}
    for rec in raw:
        key = _cand_key(rec)
        if not key:
            continue
        if key in dedup:
            existing = dedup[key]
            if not existing.get("Phone") and rec.get("Phone"):
                existing["Phone"] = rec["Phone"]
            if not existing.get("Website") and rec.get("Website"):
                existing["Website"] = rec["Website"]
            continue
        dedup[key] = rec
    return list(dedup.values()), errs


def to_portal_record(rec: dict) -> dict:
    """Map a Data-hub enriched record onto the portal's stored record schema."""
    people = rec.get("_people") or []
    top = people[0] if people else None
    second = people[1] if len(people) > 1 else None

    linkedin = str(rec.get("LinkedIn") or "").strip()
    facebook = str(rec.get("Facebook") or "").strip()
    instagram = str(rec.get("Instagram") or "").strip()
    other_socials = str(rec.get("Other Socials") or "").strip()
    threads = other_socials.split(",")[0].strip() if other_socials else ""
    has_social = bool(linkedin or facebook or instagram or other_socials)

    phone = str(rec.get("Phone") or "").strip()
    email = str(rec.get("Email") or "").strip()

    return {
        "Business Name": str(rec.get("Business Name") or "").strip(),
        "Location": str(rec.get("Location") or "").strip(),
        "Website": str(rec.get("Website") or "").strip() or "Not Listed",
        "Phone Number": phone or "Not Found",
        "Alt Phone": str(rec.get("Alt Phone") or "").strip() or "None",
        "Public Email": email or "Not Found",
        "LinkedIn": linkedin or "Not Found",
        "Facebook": facebook or "Not Found",
        "Instagram": instagram or "Not Found",
        "Threads": threads or "Not Found",
        "Has Social": has_social,
        "Primary Decision-Maker": (top or {}).get("name") or "Not Listed",
        "Role / Responsibility": (top or {}).get("title") or ("Executive" if top else "Not Listed"),
        "Personal LinkedIn": (top or {}).get("linkedin") or "Not Found",
        "Alt Decision-Maker": (
            f"{second.get('name')} ({second.get('title')})"
            if second and second.get("name")
            else "None"
        ),
        # Quality metadata preserved inside the stored JSON record.
        "Other Socials": other_socials,
        "Verified": str(rec.get("Verified") or ""),
        "Confidence Score": rec.get("Confidence Score", 0),
        "Phone Sources": str(rec.get("Phone Sources") or ""),
        "Email Check": str(rec.get("Email Check") or ""),
        "Website Status": str(rec.get("Website Status") or ""),
        "Decision Maker Email": (top or {}).get("email") or "",
        "Decision Maker Phone": (top or {}).get("phone") or "",
    }


def run_quarry_scrape(
    query: str,
    max_leads: int = 1000,
    require_social: bool = True,
    require_contact: bool = False,
    progress_cb=None,
) -> list[dict]:
    """
    Execute the Data-hub discovery + verification pipeline.
    Returns deduplicated, filtered lead dictionaries in the portal schema.
    """
    start_time = time.time()
    industry, location = split_industry_location(query)
    if not industry:
        industry = (query or "").strip()

    if progress_cb:
        progress_cb(4, f"Parsing query '{query}' -> industry '{industry}', location '{location or 'USA'}'...")

    candidates, errs = discover_candidates(industry, location, deep_places=True, progress_cb=progress_cb)

    if not candidates:
        if progress_cb:
            progress_cb(100, "No businesses found for that query.")
        return []

    with_site = [c for c in candidates if c.get("Website")]
    no_site = [c for c in candidates if not c.get("Website")]

    if max_leads and max_leads > 0:
        enrich_target = max(max_leads, 400)
    else:
        enrich_target = 1500
    scan_cap = min(len(with_site), min(enrich_target * 2, 3000))
    to_scan = with_site[:scan_cap]
    unscanned_with_site = with_site[scan_cap:]

    if progress_cb:
        progress_cb(
            30,
            f"Found {len(candidates):,} candidates in {time.time() - start_time:.1f}s. "
            f"Verifying {len(to_scan):,} websites...",
        )

    enriched: list[dict] = []
    if to_scan:
        def _enrich_cb(done: int, total: int):
            if progress_cb:
                pct = 30 + int((done / max(total, 1)) * 62)
                progress_cb(pct, f"Verified {done:,} / {total:,} websites ({time.time() - start_time:.1f}s)...")

        enriched = enrich_batch(to_scan, cb=_enrich_cb, workers=60)

    for ns in no_site + unscanned_with_site:
        prep_unscanned(ns)

    all_records = enriched + no_site + unscanned_with_site

    # Best leads first, then apply portal filters.
    all_records.sort(key=lambda r: -(r.get("Confidence Score") or 0))

    final_records: list[dict] = []
    # 0 = "no user limit" but keep the batch ingestible (PHP/SQLite safe size).
    cap = max_leads if (max_leads and max_leads > 0) else 5000
    for rec in all_records:
        item = to_portal_record(rec)
        if require_social and not item["Has Social"]:
            continue
        if require_contact and item["Phone Number"] == "Not Found" and item["Public Email"] == "Not Found":
            continue
        final_records.append(item)
        if cap and len(final_records) >= cap:
            break

    if progress_cb:
        progress_cb(
            100,
            f"Completed in {time.time() - start_time:.1f}s — {len(final_records):,} unique records.",
        )
    return final_records


def sync_leads_to_google_sheets(records: list[dict], webhook_url: str, query_text: str, user_name: str):
    url = (webhook_url or "").strip()
    if not url or not records:
        return None
    try:
        payload = {"user": user_name, "query": query_text, "leads": records}
        resp = requests.post(url, json=payload, timeout=15)
        if resp.status_code == 200:
            try:
                res_json = resp.json()
                return {
                    "ok": True,
                    "added": res_json.get("added", len(records)),
                    "total_sent": res_json.get("total_sent", len(records)),
                }
            except Exception:
                return {"ok": True, "added": len(records), "total_sent": len(records)}
        return {"ok": False, "error": f"HTTP {resp.status_code}"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


# ==========================================
# CLI — used by .github/workflows/run-scraper.yml
# ==========================================
def _progress_reporter(job_id: str):
    api_url = (os.environ.get("PORTAL_API_URL") or "").strip().rstrip("/")
    secret = (os.environ.get("INGEST_SECRET") or "").strip()
    state = {"last_pct": -1, "last_post": 0.0, "stage": ""}

    def _post(pct: int, msg: str):
        print(f"[{pct:3d}%] {msg}", flush=True)
        if not (api_url and secret and job_id):
            return
        now = time.time()
        if now - state["last_post"] < 4 and pct < 100:
            return
        state["last_post"] = now
        try:
            requests.post(
                f"{api_url}/api/scrape/progress/{job_id}",
                json={"progress": pct, "message": msg[:300]},
                headers={"Content-Type": "application/json", "X-Ingest-Secret": secret},
                timeout=8,
            )
        except Exception:
            pass

    def cb(pct: int, msg: str):
        pct = max(0, min(100, int(pct)))
        stage = msg.split(" ")[0] if msg else ""
        if pct != state["last_pct"] or pct >= 100 or stage != state["stage"]:
            state["last_pct"] = pct
            state["stage"] = stage
            _post(pct, msg)

    return cb


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Quarry Business Scraper CLI (Data-hub engine, outputs JSON records)")
    parser.add_argument("query", help='Search query, e.g. "real estate in Texas"')
    parser.add_argument("--max-leads", type=int, default=0, help="Maximum unique records (0 = enrich all candidates)")
    parser.add_argument("--no-social-filter", action="store_true", help="Include businesses without social links")
    parser.add_argument("--require-contact", action="store_true", help="Only keep businesses with phone or email")
    parser.add_argument("--out", default="../public/data/records.json", help="Output JSON file path")
    parser.add_argument("--user", default="cli", help="Username who ran the search (stored as Scraped By)")
    parser.add_argument("--job-id", default="", help="Portal job id for live progress reporting")
    args = parser.parse_args()

    results = run_quarry_scrape(
        query=args.query,
        max_leads=args.max_leads,
        require_social=not args.no_social_filter,
        require_contact=args.require_contact,
        progress_cb=_progress_reporter(args.job_id),
    )

    now = datetime.now(timezone.utc).isoformat()
    batch_id = secrets.token_hex(6)
    formatted = [
        {
            "id": secrets.token_hex(6),
            **rec,
            "Search Query": args.query,
            "Batch ID": batch_id,
            "Scraped By": args.user,
            "Scraped At": now,
        }
        for rec in results
    ]

    out_path = os.path.abspath(args.out)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    existing = {"records": [], "batches": []}
    if os.path.exists(out_path):
        try:
            with open(out_path, "r", encoding="utf-8") as f:
                existing = json.load(f)
        except Exception:
            pass

    payload = {
        "records": formatted + existing.get("records", []),
        "batches": [{"id": batch_id, "query": args.query, "created_by": args.user, "created_at": now, "count": len(formatted)}]
        + existing.get("batches", [])[:49],
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    print(f"Saved {len(formatted)} records to {out_path}")
