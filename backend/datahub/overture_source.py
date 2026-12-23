import os
import re
from urllib.parse import urlparse
import duckdb
from .verifier import verify_phone

FALLBACK_RELEASE = os.environ.get("OVERTURE_RELEASE", "2026-09-23.1")
LAST_SOURCE = ""

STATE_BBOX = {
    "AL": (-88.5, 30.2, -84.9, 35.0), "AK": (-179.2, 51.2, -129.9, 71.5),
    "AZ": (-114.9, 31.3, -109.0, 37.0), "AR": (-94.7, 33.0, -89.6, 36.5),
    "CA": (-124.5, 32.5, -114.1, 42.0), "CO": (-109.1, 36.9, -102.0, 41.0),
    "CT": (-73.8, 40.9, -71.8, 42.1), "DE": (-75.8, 38.4, -75.0, 39.9),
    "FL": (-87.7, 24.4, -80.0, 31.0), "GA": (-85.7, 30.3, -80.8, 35.0),
    "HI": (-160.3, 18.9, -154.8, 22.3), "ID": (-117.3, 41.9, -111.0, 49.0),
    "IL": (-91.6, 36.9, -87.0, 42.6), "IN": (-88.2, 37.7, -84.7, 41.8),
    "IA": (-96.7, 40.3, -90.1, 43.6), "KS": (-102.1, 36.9, -94.6, 40.0),
    "KY": (-89.6, 36.5, -81.9, 39.2), "LA": (-94.1, 28.9, -88.8, 33.1),
    "ME": (-71.1, 42.9, -66.9, 47.5), "MD": (-79.5, 37.9, -75.0, 39.8),
    "MA": (-73.6, 41.2, -69.9, 42.9), "MI": (-90.5, 41.6, -82.1, 48.4),
    "MN": (-97.3, 43.4, -89.4, 49.4), "MS": (-91.7, 30.1, -88.1, 35.0),
    "MO": (-95.8, 35.9, -89.1, 40.7), "MT": (-116.1, 44.3, -104.0, 49.0),
    "NE": (-104.1, 40.0, -95.3, 43.0), "NV": (-120.0, 35.0, -114.0, 42.0),
    "NH": (-72.6, 42.7, -70.7, 45.4), "NJ": (-75.6, 38.9, -73.8, 41.4),
    "NM": (-109.1, 31.3, -103.0, 37.0), "NY": (-79.8, 40.4, -71.8, 45.1),
    "NC": (-84.4, 33.8, -75.4, 36.6), "ND": (-104.1, 45.9, -96.5, 49.0),
    "OH": (-84.9, 38.4, -80.5, 42.0), "OK": (-103.0, 33.6, -94.4, 37.0),
    "OR": (-124.6, 41.9, -116.4, 46.3), "PA": (-80.6, 39.7, -74.6, 42.3),
    "RI": (-71.9, 41.1, -71.1, 42.1), "SC": (-83.4, 32.0, -78.5, 35.3),
    "SD": (-104.1, 42.4, -96.4, 46.0), "TN": (-90.4, 34.9, -81.6, 36.7),
    "TX": (-106.7, 25.8, -93.5, 36.5), "UT": (-114.1, 36.9, -109.0, 42.0),
    "VT": (-73.5, 42.7, -71.4, 45.1), "VA": (-83.7, 36.5, -75.2, 39.5),
    "WA": (-124.9, 45.5, -116.9, 49.1), "WV": (-82.7, 37.1, -77.7, 40.7),
    "WI": (-92.9, 42.4, -86.2, 47.4), "WY": (-111.1, 40.9, -104.0, 45.1),
}

INDUSTRY_STEMS = {
    "it & technology": ["software", "it_service", "computer", "cybersecurity", "web_design", "web_development", "internet_service", "telecommunication", "managed_it"],
    "healthcare & medical": ["clinic", "medical", "urgent_care", "hospital", "physician", "doctor", "diagnostic", "physical_therapy", "rehabilitation"],
    "home care & senior care": ["home_health", "home_care", "senior", "assisted_living", "nursing_home", "hospice", "caregiver", "elder", "memory_care"],
    "dental & orthodontics": ["dent", "orthodont", "oral_surg", "endodont"],
    "restaurants & food": ["restaurant", "cafe", "bistro", "pizza", "steakhouse", "catering", "bakery", "diner", "grill"],
    "plumbing": ["plumb", "drain", "water_heater"],
    "hvac": ["hvac", "heating", "air_conditioning", "furnace"],
    "cleaning & janitorial": ["cleaning", "janitor", "maid", "carpet_clean"],
    "construction & contractors": ["contractor", "construction", "builder", "remodel", "roofing", "electrician", "electrical", "painting", "landscap"],
    "agencies & marketing": ["marketing", "advertising", "seo", "staffing", "recruit", "public_relation", "branding", "insurance_agency", "creative_agency"],
    "legal & law": ["lawyer", "attorney", "law_firm", "legal", "notary"],
    "finance & accounting": ["account", "cpa", "tax", "bookkeep", "financial", "wealth", "mortgage"],
    "real estate & property": ["real_estate", "realtor", "property_management", "home_inspect"],
    "automotive": ["auto_repair", "car_dealer", "auto_body", "tire", "mechanic", "auto_detail", "automotive", "collision"],
    "retail & ecommerce": ["retail", "store", "boutique", "furniture", "electronics", "hardware", "wholesale"],
    "logistics & transportation": ["trucking", "freight", "logistics", "moving", "warehous", "courier", "shipping"],
    "beauty & wellness": ["salon", "spa", "gym", "fitness", "chiropract", "yoga", "barber", "beauty", "wellness"],
}

STOP = {"company", "companies", "service", "services", "business", "businesses", "agency", "and", "the", "inc", "practice", "firm", "provider", "providers", "center"}


def word_hits(w, tokens):
    if w in tokens or w + "s" in tokens or w.rstrip("s") in tokens:
        return True
    return len(w) >= 5 and any(len(t) >= 5 and t[:5] == w[:5] for t in tokens)


def get_stems(industry):
    key = industry.lower().strip()
    if key in INDUSTRY_STEMS:
        return INDUSTRY_STEMS[key], False
    words = [w for w in re.split(r"[^a-z0-9]+", key) if len(w) > 2 and w not in STOP]
    best, best_n = None, 0
    for cat in INDUSTRY_STEMS:
        tokens = set(re.split(r"[^a-z0-9]+", cat))
        n = sum(1 for w in words if word_hits(w, tokens))
        if n > best_n:
            best, best_n = cat, n
    if best and words and best_n == len(words):
        return INDUSTRY_STEMS[best], False
    stems = ["_".join(words)] + (words if len(words) == 1 else [])
    stems = [s for s in dict.fromkeys(stems) if s]
    if not stems:
        raise ValueError(f"Could not build a category filter from '{industry}'")
    return stems, True


def connect():
    con = duckdb.connect()
    con.execute(f"SET memory_limit='{os.environ.get('DUCKDB_MEM', '700MB')}'")
    con.execute("SET threads=4")
    con.execute("INSTALL httpfs")
    con.execute("LOAD httpfs")
    con.execute("SET s3_region='us-west-2'")
    return con


def pick_source(con):
    try:
        con.execute("INSTALL spatial")
        con.execute("LOAD spatial")
        con.execute("ATTACH 'https://stac.overturemaps.org/latest.ddb' AS overture (READ_ONLY)")
        con.execute("SELECT 1 FROM overture.place LIMIT 1")
        return "overture.place"
    except Exception:
        path = f"s3://overturemaps-us-west-2/release/{FALLBACK_RELEASE}/theme=places/type=place/*"
        return f"read_parquet('{path}', hive_partitioning=1)"


def clean_site(w):
    if not w:
        return ""
    p = urlparse(w if "//" in w else "https://" + w)
    return f"{p.scheme}://{p.netloc}" if p.netloc else ""


def split_socials(urls):
    s = {"LinkedIn": "", "Facebook": "", "Instagram": "", "Other Socials": ""}
    other = []
    for u in urls or []:
        host = urlparse(u if "//" in u else "https://" + u).netloc.lower()
        host = host[4:] if host.startswith("www.") else host
        if host.endswith("linkedin.com"):
            s["LinkedIn"] = s["LinkedIn"] or u
        elif host.endswith("facebook.com"):
            s["Facebook"] = s["Facebook"] or u
        elif host.endswith("instagram.com"):
            s["Instagram"] = s["Instagram"] or u
        elif host in ("x.com", "twitter.com") or host.endswith("youtube.com"):
            other.append(u)
    s["Other Socials"] = ", ".join(other[:2])
    return s


def fetch_overture(industry, state_code, city="", limit=20000):
    global LAST_SOURCE
    code = (state_code or "").upper()
    if code not in STATE_BBOX:
        raise ValueError("A state code is needed, for example 'Austin, TX'")
    x0, y0, x1, y1 = STATE_BBOX[code]
    stems, custom = get_stems(industry)
    con = connect()
    src = pick_source(con)
    LAST_SOURCE = src[:70]
    cols = {r[0] for r in con.execute(f"DESCRIBE SELECT * FROM {src} LIMIT 0").fetchall()}
    cat = "taxonomy.primary" if "taxonomy" in cols else "categories.primary"
    emails = "emails" if "emails" in cols else "NULL::VARCHAR[]"
    socials = "socials" if "socials" in cols else "NULL::VARCHAR[]"
    fresh_sql = ""
    if "operating_status" in cols:
        fresh_sql += "AND coalesce(operating_status, 'open') = 'open' "
    if "confidence" in cols:
        fresh_sql += "AND coalesce(confidence, 1) >= 0.4"
    conds = []
    for s in stems:
        s = re.sub(r"[^a-z0-9_]", "", s.lower())
        c = f"{cat} ILIKE '%{s}%'"
        if custom:
            c += f" OR names.primary ILIKE '%{s.replace('_', ' ')}%'"
        conds.append(f"({c})")
    params = []
    city_sql = ""
    if city:
        city_sql = "AND addresses[1].locality ILIKE ?"
        params.append(city.strip())
    sql = f"""
        SELECT names.primary, websites, phones, {emails}, {socials},
               addresses[1].freeform, addresses[1].locality,
               addresses[1].region, addresses[1].postcode
        FROM {src}
        WHERE bbox.xmin BETWEEN {x0 - 0.2} AND {x1 + 0.2}
          AND bbox.ymin BETWEEN {y0 - 0.2} AND {y1 + 0.2}
          AND addresses[1].country = 'US'
          AND addresses[1].region IN ('{code}', 'US-{code}')
          {city_sql}
          {fresh_sql}
          AND ({' OR '.join(conds)})
          AND (coalesce(len(websites), 0) > 0 OR coalesce(len(phones), 0) > 0)
        LIMIT {int(limit)}
    """
    rows = con.execute(sql, params).fetchall()
    con.close()
    out = []
    for name, webs, phs, ems, socs, free, loc, reg, zp in rows:
        if not name:
            continue
        phone = ""
        for p in phs or []:
            phone = verify_phone(p)
            if phone:
                break
        region = (reg or "").replace("US-", "")
        rec = {
            "Business Name": name.strip(),
            "Website": clean_site(webs[0]) if webs else "",
            "Phone": phone,
            "Email": (ems[0].lower() if ems else ""),
            "Location": ", ".join(x for x in [free, loc, f"{region} {zp or ''}".strip()] if x),
            "Source": "Overture",
        }
        rec.update(split_socials(socs))
        out.append(rec)
    return out
