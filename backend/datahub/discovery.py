import os
import random
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed, TimeoutError as FutTimeout
from urllib.parse import urlparse
import requests
from ddgs import DDGS
from .states import STATE_HUBS
from .industries import resolve_industry_categories
from .verifier import verify_phone
from .overture_source import fetch_overture


def root_domain(url):
    try:
        netloc = urlparse(str(url)).netloc.lower().strip()
        return netloc[4:] if netloc.startswith("www.") else netloc
    except Exception:
        return ""

TIME_BUDGET = 120


def get_key():
    k = os.environ.get("SERPER_API_KEY", "")
    if not k:
        try:
            import streamlit as st
            k = str(st.secrets.get("SERPER_API_KEY", ""))
        except Exception:
            k = ""
    k = k.strip()
    return "" if (not k or k.startswith(("paste_", "your_"))) else k


SERPER_KEY = get_key()
WEB_URL = "https://google.serper.dev/search"
MAP_URL = "https://google.serper.dev/places"
NPI_URL = "https://npiregistry.cms.hhs.gov/api/"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0.0.0 Safari/537.36"}

BAD_DOMAINS = {
    "yelp.com", "yellowpages.com", "bbb.org", "mapquest.com", "facebook.com", "linkedin.com",
    "instagram.com", "twitter.com", "x.com", "youtube.com", "tiktok.com", "indeed.com",
    "glassdoor.com", "chamberofcommerce.com", "dnb.com", "zoominfo.com", "crunchbase.com",
    "wikipedia.org", "reddit.com", "healthgrades.com", "zocdoc.com", "vitals.com", "webmd.com",
    "angi.com", "homeadvisor.com", "thumbtack.com", "houzz.com", "nextdoor.com", "manta.com",
    "care.com", "caring.com", "seniorly.com", "aplaceformom.com", "sharecare.com", "npidb.org",
    "carelistings.com", "senioradvisor.com", "assistedliving.org", "seniorliving.com",
    "superpages.com", "bizapedia.com", "opencorporates.com", "buzzfile.com", "dandb.com",
    "alignable.com", "porch.com", "bark.com", "expertise.com", "birdeye.com", "pinterest.com",
    "tripadvisor.com", "usnews.com", "forbes.com", "medicare.gov", "cms.gov",
}

HEALTH_KW = {"health", "healthcare", "medical", "clinic", "dental", "dentist", "hospital", "nursing", "home care", "home health", "therapy", "chiropractic", "pharmacy", "doctor", "physician", "rehab", "orthodontic", "hospice", "assisted"}

NPI_TAX = [
    (("dent", "orthodont"), ["Dentist"]),
    (("home", "senior", "hospice", "elder", "assisted", "nursing", "caregiver"), ["Home Health", "Assisted Living Facility", "Hospice Care, Community Based"]),
    (("chiropract",), ["Chiropractor"]),
]

LISTICLE_A = re.compile(r"^(best|top)\b|\bnear me\b", re.I)
LISTICLE_B = re.compile(r"^\d+\s+.+\s(in|near)\s+[A-Z]")
GENERIC = {"care", "home", "health", "services", "service", "medical", "center", "centre", "inc", "llc", "the", "and", "group", "clinic", "agency", "senior", "living"}


def listicle(name):
    return bool(LISTICLE_A.search(name) or LISTICLE_B.search(name))


def digits(p):
    return re.sub(r"\D", "", str(p))[-10:]


def name_tokens(s):
    return {t for t in re.split(r"[^a-z]+", s.lower()) if len(t) >= 3 and t not in GENERIC}


def is_valid_site(u):
    d = root_domain(u)
    return bool(d and "." in d and not d.endswith((".gov", ".edu")) and not any(b == d or d.endswith("." + b) for b in BAD_DOMAINS))


def site_of(u):
    p = urlparse(u)
    return f"{p.scheme}://{p.netloc}"


def resolve_location(loc):
    c = loc.strip().lower()
    if c in STATE_HUBS:
        return True, STATE_HUBS[c][0], STATE_HUBS[c][1]
    for _, (code, hubs) in STATE_HUBS.items():
        if c == code.lower():
            return True, code, hubs
    base = loc.strip()
    p = [x.strip() for x in base.split(",")]
    st_code = p[1].upper() if len(p) == 2 and len(p[1]) == 2 else ""
    city = p[0]
    suf = f", {st_code}" if st_code else ""
    return False, st_code, [base, f"North {city}{suf}", f"South {city}{suf}", f"East {city}{suf}", f"West {city}{suf}", f"Downtown {city}{suf}"]


def overture_task(industry, state_code, city, errs):
    try:
        rows = fetch_overture(industry, state_code, city, limit=20000)
        for r in rows:
            if r["Website"] and not is_valid_site(r["Website"]):
                r["Website"] = ""
        return rows
    except Exception as e:
        errs.append(f"Overture: {type(e).__name__}: {e}")
        return []


def ddg_search(q, city_label, errs):
    out = []
    try:
        time.sleep(random.uniform(0.1, 0.3))
        with DDGS() as d:
            for r in d.text(q, region="us-en", backend="auto", max_results=30):
                h = r.get("href", "")
                tt = re.split(r"[|\-\u2013\u2014:]", r.get("title", ""))[0].strip()
                if h and is_valid_site(h) and not listicle(tt):
                    out.append({"Business Name": tt if 2 < len(tt) < 65 else root_domain(h), "Website": site_of(h), "Phone": verify_phone(r.get("body", "")), "Location": city_label})
    except Exception as e:
        errs.append(f"DDGS: {type(e).__name__}")
    return out


def serper_search(q, city_label, deep_places, errs):
    out = []
    hdrs = {"X-API-KEY": SERPER_KEY, "Content-Type": "application/json"}
    r = requests.post(WEB_URL, headers=hdrs, json={"q": q, "gl": "us", "hl": "en", "num": 20}, timeout=10)
    if r.status_code != 200:
        errs.append(f"Serper HTTP {r.status_code}: {r.text[:80]}")
        return None
    for it in r.json().get("organic", []):
        lk = it.get("link", "")
        tt = re.split(r"[|\-\u2013\u2014:]", it.get("title", ""))[0].strip()
        if lk and is_valid_site(lk) and not listicle(tt):
            out.append({"Business Name": tt if 2 < len(tt) < 65 else root_domain(lk), "Website": site_of(lk), "Phone": verify_phone(it.get("snippet", "")), "Location": city_label})
    for pg in ([1, 2] if deep_places else [1]):
        pl = {"q": q, "gl": "us", "hl": "en"}
        if pg > 1:
            pl["page"] = pg
        rm = requests.post(MAP_URL, headers=hdrs, json=pl, timeout=10).json()
        for it in rm.get("places", []):
            ws = it.get("website", "")
            if ws and is_valid_site(ws):
                out.append({"Business Name": it.get("title", "").strip(), "Website": site_of(ws), "Phone": verify_phone(it.get("phoneNumber", "")), "Location": it.get("address") or city_label})
    return out


def hit_serper_or_web(q, city_label, deep_places, errs):
    if SERPER_KEY:
        try:
            res = serper_search(q, city_label, deep_places, errs)
            if res is not None:
                return res
        except Exception as e:
            errs.append(f"Serper: {type(e).__name__}")
    return ddg_search(q, city_label, errs)


def tidy(s):
    return " ".join(w if (w.isupper() and len(w) <= 3) else w.capitalize() for w in str(s).split())


def npi_call(tax, city, state_code, errs):
    out = []
    p = {"version": "2.1", "enumeration_type": "NPI-2", "taxonomy_description": tax, "city": city, "limit": 200}
    if state_code:
        p["state"] = state_code
    try:
        data = requests.get(NPI_URL, params=p, headers=HEADERS, timeout=12).json()
    except Exception as e:
        errs.append(f"NPI: {type(e).__name__}")
        return out
    if data.get("Errors"):
        errs.append("NPI: " + str(data["Errors"][0].get("description", ""))[:80])
    for it in data.get("results", []):
        b = it.get("basic", {})
        org = str(b.get("organization_name", "")).strip()
        if not org:
            continue
        addrs = it.get("addresses", [])
        ad = next((a for a in addrs if a.get("address_purpose") == "LOCATION"), addrs[0] if addrs else {})
        zip5 = str(ad.get("postal_code", ""))[:5]
        parts = [ad.get("address_1", ""), ad.get("city", ""), f"{ad.get('state', '')} {zip5}".strip()]
        loc = ", ".join(x for x in parts if x) or city
        people = []
        name = f"{b.get('authorized_official_first_name', '')} {b.get('authorized_official_last_name', '')}".strip()
        if name:
            people.append({
                "name": tidy(name),
                "title": tidy(b.get("authorized_official_title_or_position", "")),
                "email": "",
                "linkedin": "",
                "phone": verify_phone(b.get("authorized_official_telephone_number", "")),
                "source": "NPI Registry",
                "source_url": f"https://npiregistry.cms.hhs.gov/provider-view/{it.get('number', '')}",
                "confidence": 85,
            })
        out.append({"Business Name": org.title(), "Website": "", "Phone": verify_phone(ad.get("telephone_number", "")), "Location": loc, "_people": people})
    return out


def fetch_npi_supplement(industry, state_code, cities, errs):
    low = industry.lower()
    if not any(k in low for k in HEALTH_KW):
        return []
    taxes = ["Clinic/Center", "General Acute Care Hospital"]
    for keys, vals in NPI_TAX:
        if any(k in low for k in keys):
            taxes = vals
            break
    clean = [c.split(",")[0].strip() for c in cities if not c.startswith(("North ", "South ", "East ", "West ", "Downtown "))][:6]
    jobs = [(t, c) for c in clean for t in taxes][:12]
    out = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        for res in pool.map(lambda j: npi_call(j[0], j[1], state_code, errs), jobs):
            out.extend(res)
    return out


def attach_npi_officials(ded):
    npi = {}
    for it in ded.values():
        if it.get("_people") and not it["Website"] and it.get("Phone"):
            npi[digits(it["Phone"])] = it
    merged = set()
    for it in ded.values():
        if not it["Website"] or not it.get("Phone"):
            continue
        m = npi.get(digits(it["Phone"]))
        if m and id(m) not in merged and (name_tokens(it["Business Name"]) & name_tokens(m["Business Name"])):
            it["_people"] = list(it.get("_people", [])) + m["_people"]
            it["_npi_phone"] = m["Phone"]
            merged.add(id(m))
    return {k: v for k, v in ded.items() if id(v) not in merged}


def run_full_discovery(industry, location, deep_places=True):
    is_state, state_code, cities = resolve_location(location)
    categories = resolve_industry_categories(industry)
    q_pairs = [(f"{categories[i % len(categories)]} in {c}", c) for i, c in enumerate(cities[:8])]
    city = "" if is_state else location.split(",")[0].strip()
    errs, raw = [], []

    pool = ThreadPoolExecutor(max_workers=20)
    futs = [pool.submit(overture_task, industry, state_code, city, errs)]
    futs.append(pool.submit(fetch_npi_supplement, industry, state_code, cities, errs))
    for q, label in q_pairs:
        futs.append(pool.submit(hit_serper_or_web, q, label, deep_places, errs))
    try:
        for f in as_completed(futs, timeout=TIME_BUDGET):
            try:
                raw.extend(f.result())
            except Exception as e:
                errs.append(f"Source failed: {type(e).__name__}")
    except FutTimeout:
        errs.append("Some sources timed out and were skipped")
    pool.shutdown(wait=False, cancel_futures=True)

    ded = {}
    for it in raw:
        d = root_domain(it["Website"])
        nk = re.sub(r"[^a-z0-9]", "", it["Business Name"].lower())
        key = d if d else f"npi_{nk}_{it['Location']}"
        if key in ded:
            if not ded[key].get("Phone") and it.get("Phone"):
                ded[key]["Phone"] = it["Phone"]
            continue
        ded[key] = it

    ded = attach_npi_officials(ded)
    ordered = sorted(ded.values(), key=lambda x: (0 if x["Website"] else 1))
    return ordered, state_code, len(q_pairs), list(dict.fromkeys(errs))
