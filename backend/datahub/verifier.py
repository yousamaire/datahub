import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from urllib.parse import urljoin, urlparse
import requests
from bs4 import BeautifulSoup
from .people import extract_people
from .checks import clean_phone, has_mx, name_check, score_business

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}

EMAIL_RE = re.compile(r"\b[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}\b")
PHONE_RE = re.compile(r"(?<!\d)(?:\+?1[-.\s]?)?\(?([2-9][0-9]{2})\)?[-.\s]?([2-9][0-9]{2})[-.\s]?([0-9]{4})\b")

BAD_EMAIL = (
    "sentry", "example", "wixpress", "squarespace", "shopify", "wordpress", "wpengine",
    "godaddy", "bluehost", "hostgator", "john@doe", "jane@doe", "test@", "noreply",
    "no-reply", "domain.com", "email.com", "yourdomain", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp",
)
BAD_SOCIAL = ("/sharer", "/share", "/intent/", "/login", "/signup", "/policies", "/help", "/watch?", "/hashtag/", "share.php", "/plugins/", "/dialog/")
BLOCK_CODES = (401, 403, 405, 429, 503)


def verify_phone(raw):
    return clean_phone(raw)


def text_phones(text):
    found = set()
    for m in PHONE_RE.finditer(text):
        if "fax" in text[max(0, m.start() - 14):m.start()].lower():
            continue
        p = clean_phone(m.group(0))
        if p:
            found.add(p)
    return found


def ld_org_info(soup):
    phones, names = [], []

    def walk(o):
        if isinstance(o, list):
            for x in o:
                walk(x)
        elif isinstance(o, dict):
            t = o.get("@type")
            if "Person" not in (t if isinstance(t, list) else [t]):
                if o.get("telephone"):
                    phones.append(str(o["telephone"]))
                if isinstance(o.get("name"), str):
                    names.append(o["name"])
            for v in o.values():
                if isinstance(v, (dict, list)):
                    walk(v)

    for sc in soup.find_all("script", type="application/ld+json"):
        try:
            walk(json.loads(sc.string or sc.get_text() or ""))
        except Exception:
            continue
    return phones, names


def host_of(u):
    h = urlparse(u if "//" in u else "https://" + u).netloc.lower()
    return h[4:] if h.startswith("www.") else h


def classify(url):
    h = host_of(url)
    if h.endswith("linkedin.com"):
        return "li"
    if h.endswith("facebook.com"):
        return "fb"
    if h.endswith("instagram.com"):
        return "ig"
    if h in ("x.com", "twitter.com"):
        return "x"
    if h.endswith("youtube.com"):
        return "yt"
    return ""


def verify_social(href, kind):
    low = href.lower().strip()
    if any(x in low for x in BAD_SOCIAL):
        return ""
    clean = href.split("?")[0].rstrip("/")
    if clean.startswith("//"):
        clean = "https:" + clean
    path = urlparse(clean if "//" in clean else "https://" + clean).path.strip("/")
    if kind == "li":
        return clean if path.startswith(("company/", "school/")) else ""
    if kind in ("fb", "ig", "x"):
        return clean if len(path) > 1 else ""
    if kind == "yt":
        return clean if path.startswith(("@", "c/", "channel/", "user/")) else ""
    return ""


def add_social(url, sc, others):
    kind = classify(url)
    if not kind:
        return
    v = verify_social(url, kind)
    if not v:
        return
    if kind == "li":
        sc["LinkedIn"] = sc["LinkedIn"] or v
    elif kind == "fb":
        sc["Facebook"] = sc["Facebook"] or v
    elif kind == "ig":
        sc["Instagram"] = sc["Instagram"] or v
    else:
        others.add(v)


def person_key(p):
    return re.sub(r"[^a-z]", "", p["name"].lower())


def merge_person(old, new):
    for f in ("email", "linkedin", "facebook", "instagram", "phone", "phone_source"):
        old[f] = old.get(f) or new.get(f, "")
    if new["source"] not in old["source"]:
        old["source"] += " + " + new["source"]
        old["confidence"] = min(100, max(old["confidence"], new["confidence"]) + 10)


def enrich_single(biz):
    u = biz.get("Website", "")
    cand = {}

    def add(raw, src, w):
        p = clean_phone(raw)
        if p:
            c = cand.setdefault(p, [0, set()])
            c[0] += w
            c[1].add(src)

    for raw in str(biz.get("Phone", "") or "").split(", "):
        add(raw, "Listing", 3)
    add(biz.get("_npi_phone", ""), "NPI Registry", 3)

    em = {e for e in str(biz.get("Email", "")).split(", ") if e}
    sc = {k: (biz.get(k) or "") for k in ("LinkedIn", "Facebook", "Instagram", "Other Socials")}
    others = {x for x in str(sc["Other Socials"]).split(", ") if x}
    people_map = {}
    for p in biz.get("_people") or []:
        if person_key(p):
            people_map[person_key(p)] = p
    reached, home_code, site_names = False, None, []
    dom = host_of(u) if u else ""

    if u:
        pages = [u, urljoin(u, "/about"), urljoin(u, "/team"), urljoin(u, "/contact")]
        for idx, pg in enumerate(pages):
            try:
                r = requests.get(pg, headers=HEADERS, timeout=5, allow_redirects=True)
                if idx == 0:
                    home_code = r.status_code
                if r.status_code != 200 or "text/html" not in r.headers.get("Content-Type", ""):
                    continue
                reached = True
                ht = r.text[:600000]
                sp = BeautifulSoup(ht, "html.parser")
                ld_phones, ld_names = ld_org_info(sp)
                for raw in ld_phones:
                    add(raw, "Website", 3)
                if idx == 0:
                    site_names.extend(ld_names[:5])
                    if sp.title and sp.title.string:
                        site_names.append(sp.title.string)
                    og = sp.find("meta", property="og:site_name")
                    if og and og.get("content"):
                        site_names.append(og["content"])
                for script in sp.find_all("script", type="application/ld+json"):
                    for m in re.findall(r'https?://[^"\s\\]+', script.string or ""):
                        add_social(m, sc, others)
                for a in sp.find_all("a", href=True):
                    hr = a["href"].strip()
                    lw = hr.lower()
                    if lw.startswith("mailto:"):
                        e = lw.replace("mailto:", "").split("?")[0].strip()
                        if EMAIL_RE.fullmatch(e) and not any(b in e for b in BAD_EMAIL):
                            em.add(e)
                    elif lw.startswith("tel:"):
                        add(hr, "Website", 2)
                    else:
                        add_social(hr, sc, others)
                for e in EMAIL_RE.findall(ht):
                    if not any(b in e.lower() for b in BAD_EMAIL):
                        em.add(e.lower())
                for p in text_phones(sp.get_text(" ")[:200000]):
                    add(p, "Website", 1)
                for person in extract_people(sp, pg):
                    k = person_key(person)
                    if not k:
                        continue
                    if k in people_map:
                        merge_person(people_map[k], person)
                    else:
                        people_map[k] = person
                has_social = sc["LinkedIn"] or sc["Facebook"] or sc["Instagram"] or others
                if em and has_social and people_map and cand:
                    break
            except Exception:
                continue
        if reached:
            biz["Website Status"] = "Live"
        elif home_code in BLOCK_CODES:
            biz["Website Status"] = "Blocked"
        else:
            biz["Website Status"] = "Unreachable"
    else:
        biz["Website Status"] = ""

    person_phones = {p.get("phone") for p in people_map.values() if p.get("phone")}
    for num in list(cand):
        if cand[num][1] == {"Website"} and num in person_phones:
            del cand[num]
    ranked = sorted(cand.items(), key=lambda kv: (-len(kv[1][1]), -kv[1][0]))
    biz["Phone"] = ranked[0][0] if ranked else ""
    biz["Phone Sources"] = " + ".join(sorted(ranked[0][1][1])) if ranked else ""
    biz["Alt Phone"] = ranked[1][0] if len(ranked) > 1 and ranked[1][1][0] >= 2 else ""

    emails = sorted(em, key=lambda e: (0 if dom and e.endswith(dom) else 1, e))
    good = []
    for e in emails[:4]:
        ok = has_mx(e.split("@")[-1])
        if ok is not False:
            good.append((e, ok))
    biz["Email"] = ", ".join(e for e, _ in good[:2])
    biz["Email Check"] = ("MX OK" if good[0][1] else "Unchecked") if good else ""
    biz["Name Check"] = name_check(biz.get("Business Name", ""), site_names, dom) if reached else "Unknown"

    sc["Other Socials"] = ", ".join(sorted(others)[:2])
    biz.update(sc)
    biz["Last Verified"] = datetime.utcnow().strftime("%Y-%m-%d")
    biz["_people"] = sorted(people_map.values(), key=lambda x: -x["confidence"])[:8]
    has_social = bool(sc["LinkedIn"] or sc["Facebook"] or sc["Instagram"] or sc["Other Socials"])
    if biz["Email"] and has_social:
        biz["Verified"] = "Full Verified"
    elif biz["Email"]:
        biz["Verified"] = "Email Found"
    elif has_social:
        biz["Verified"] = "Socials Found"
    else:
        biz["Verified"] = "Contact Only"
    biz["Confidence Score"] = score_business(biz)
    return biz


def safe_enrich(biz):
    try:
        return enrich_single(biz)
    except Exception:
        for k in ("Email", "LinkedIn", "Facebook", "Instagram", "Other Socials"):
            biz.setdefault(k, "")
        biz["Verified"] = "Contact Only"
        return biz


def enrich_batch(cands, cb=None, workers=60):
    out, tot = [], len(cands)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(safe_enrich, c) for c in cands]
        for i, f in enumerate(as_completed(futs), 1):
            out.append(f.result())
            if cb:
                cb(i, tot)
    return out
