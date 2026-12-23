import json
import re
from .checks import clean_phone

TITLES = [
    "co-founder", "cofounder", "founder", "co-owner", "owner", "proprietor",
    "chief executive officer", "chief operating officer", "chief financial officer",
    "ceo", "coo", "cfo", "cto", "president", "vice president", "managing partner",
    "managing director", "executive director", "medical director", "clinical director",
    "director of nursing", "administrator", "general manager", "principal",
    "partner", "director", "broker", "manager",
]
TITLE_RE = re.compile(r"\b(" + "|".join(re.escape(t) for t in TITLES) + r")\b", re.I)
EMAIL_RE = re.compile(r"\b[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}\b")
NAME_TOKEN = re.compile(r"^[A-Z][A-Za-z'\u2019.\-]{1,20}$")
CRED_RE = re.compile(r",?\s+(MD|DDS|DMD|DO|RN|NP|PA-C|CPA|JD|PhD|MBA|Esq\.?|LCSW|PT|DPT)\b.*$")
PREFIX_RE = re.compile(r"^(Dr|Mr|Mrs|Ms|Miss)\.?\s+")
SINGLE = re.compile(r"^([A-Z][A-Za-z'\u2019.\-]+(?: [A-Z][A-Za-z'\u2019.\-]+){1,3})\s*[|,:\-\u2013\u2014]\s*(.{3,60})$")
BAD_PATHS = {"sharer", "share", "groups", "events", "pages", "p", "reel", "reels", "explore", "tr", "plugins", "dialog", "watch", "login", "hashtag", "profile.php"}

STOP = {
    "our", "team", "about", "contact", "us", "meet", "the", "and", "of", "services", "service",
    "home", "care", "read", "more", "learn", "view", "call", "now", "get", "started", "staff",
    "leadership", "management", "company", "welcome", "board", "directors", "medical", "dental",
    "health", "group", "solutions", "email", "phone", "address", "hours", "copyright", "privacy",
    "policy", "terms", "blog", "news", "careers", "join", "locations", "location", "schedule",
    "book", "appointment", "request", "free", "quote", "sign", "login", "menu", "search",
    "follow", "find", "with", "for", "in", "at", "on", "to", "a", "an", "by", "from", "who",
    "we", "are", "chief", "executive", "officer", "operating", "financial", "vice", "managing",
    "partner", "director", "owner", "founder", "co", "president", "ceo", "coo", "cfo", "cto",
    "administrator", "general", "manager", "principal", "broker", "proprietor", "clinical",
    "nursing", "all", "rights", "reserved", "inc", "llc", "ltd",
}


def rank(title):
    low = title.lower()
    for i, t in enumerate(TITLES):
        if t in low:
            return i
    return 99


def clean_name(s):
    s = CRED_RE.sub("", s.strip(" ,|-:\u2022"))
    return PREFIX_RE.sub("", s).strip()


def valid_name(s):
    if not s or len(s) > 40 or "@" in s or any(ch.isdigit() for ch in s):
        return False
    toks = s.split()
    if not 2 <= len(toks) <= 4:
        return False
    return all(NAME_TOKEN.match(t) and t.lower().strip(".") not in STOP for t in toks)


def is_title(line):
    return len(line) <= 70 and len(line.split()) <= 8 and not line.endswith(".") and "@" not in line and bool(TITLE_RE.search(line))


def new_person(name, title, structured, **kw):
    p = {
        "name": name, "title": title.strip(" ,|-:")[:80], "email": "", "linkedin": "",
        "facebook": "", "instagram": "", "phone": "", "phone_source": "", "structured": structured,
    }
    p.update(kw)
    return p


def pick(val, needle):
    for v in (val if isinstance(val, list) else [val]):
        if isinstance(v, str) and needle in v.lower():
            return v.split("?")[0].rstrip("/")
    return ""


def bad_social_path(low):
    path = low.split(".com/")[-1].split("?")[0].strip("/")
    return (not path) or path.split("/")[0] in BAD_PATHS


def social_slug_ok(name, url):
    parts = [re.sub(r"[^a-z]", "", t.lower()) for t in name.split() if t.strip()]
    if len(parts) < 2:
        return False
    first, last = parts[0], parts[-1]
    slug = re.sub(r"[^a-z]", "", url.lower().split(".com/")[-1])
    return len(last) >= 3 and last in slug and first[:3] in slug


def walk(obj, out, role):
    if isinstance(obj, list):
        for x in obj:
            walk(x, out, role)
    elif isinstance(obj, dict):
        t = obj.get("@type")
        if "Person" in (t if isinstance(t, list) else [t]):
            title = str(obj.get("jobTitle") or (role if role in ("Founder", "Owner") else ""))
            name = clean_name(str(obj.get("name") or ""))
            if title and valid_name(name):
                same = obj.get("sameAs")
                phone = clean_phone(obj.get("telephone") or "")
                out.append(new_person(
                    name, title[:80], True,
                    email=str(obj.get("email") or "").replace("mailto:", "").lower(),
                    linkedin=pick(same, "linkedin.com/in/"),
                    facebook=pick(same, "facebook.com/"),
                    instagram=pick(same, "instagram.com/"),
                    phone=phone,
                    phone_source="Website (structured data)" if phone else "",
                ))
        for key, r in (("founder", "Founder"), ("founders", "Founder"), ("employee", "Employee"),
                       ("employees", "Employee"), ("member", "Member"), ("owner", "Owner"), ("@graph", "")):
            if key in obj:
                walk(obj[key], out, r)


def from_jsonld(soup):
    out = []
    for sc in soup.find_all("script", type="application/ld+json"):
        try:
            walk(json.loads(sc.string or sc.get_text() or ""), out, "")
        except Exception:
            continue
    return out


def from_text(soup):
    for t in soup(["script", "style", "noscript", "svg"]):
        t.decompose()
    lines = [x.strip() for x in soup.get_text("\n", strip=True).split("\n") if x.strip()][:3000]
    emails = {e.lower() for e in EMAIL_RE.findall(" ".join(lines))}
    out, used = [], set()
    for i, line in enumerate(lines):
        m = SINGLE.match(line)
        if m and valid_name(clean_name(m.group(1))) and is_title(m.group(2)):
            out.append(new_person(clean_name(m.group(1)), m.group(2), False))
            used.add(i)
            continue
        if i in used or not is_title(line):
            continue
        if i > 0 and (i - 1) not in used and valid_name(clean_name(lines[i - 1])):
            out.append(new_person(clean_name(lines[i - 1]), line, False))
            used.update({i, i - 1})
        elif i + 1 < len(lines) and len(line.split()) <= 4 and valid_name(clean_name(lines[i + 1])):
            out.append(new_person(clean_name(lines[i + 1]), line, False))
            used.update({i, i + 1})
    return out, emails


def assign(p, href):
    low = href.lower()
    clean = href.split("?")[0].rstrip("/")
    if low.startswith("mailto:"):
        e = low[7:].split("?")[0].strip()
        if EMAIL_RE.fullmatch(e) and not p["email"]:
            p["email"] = e
    elif low.startswith("tel:"):
        ph = clean_phone(href)
        if ph and not p["phone"]:
            p["phone"], p["phone_source"] = ph, "Website team/about page"
    elif "linkedin.com/in/" in low:
        p["linkedin"] = p["linkedin"] or clean
    elif "facebook.com/" in low:
        if not p["facebook"] and not bad_social_path(low) and social_slug_ok(p["name"], low):
            p["facebook"] = clean
    elif "instagram.com/" in low:
        if not p["instagram"] and not bad_social_path(low) and social_slug_ok(p["name"], low):
            p["instagram"] = clean


def card_links(soup, people):
    if not people:
        return
    named = [(p, p["name"].lower()) for p in people]
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        low = href.lower()
        if not (low.startswith(("mailto:", "tel:")) or "linkedin.com/in/" in low or "facebook.com/" in low or "instagram.com/" in low):
            continue
        node = a
        for _ in range(4):
            node = node.parent
            if node is None or not hasattr(node, "get_text"):
                break
            txt = node.get_text(" ", strip=True).lower()
            if len(txt) > 500:
                break
            hits = [p for p, n in named if n in txt]
            if len(hits) == 1:
                assign(hits[0], href)
                break
            if len(hits) > 1:
                break


def match_email(name, emails):
    toks = [re.sub(r"[^a-z]", "", t.lower()) for t in name.split()]
    first, last = toks[0], toks[-1]
    for e in sorted(emails):
        local = re.sub(r"[^a-z]", "", e.split("@")[0])
        if (len(last) >= 3 and last in local) or (len(first) >= 3 and local == first):
            return e
    return ""


def match_li(name, links):
    toks = [re.sub(r"[^a-z]", "", t.lower()) for t in name.split()]
    first, last = toks[0], toks[-1]
    for h in links:
        slug = re.sub(r"[^a-z]", "", h.lower().split("/in/")[-1])
        if len(last) >= 3 and last in slug and first[:3] in slug:
            return h
    return ""


def match_social(name, links, needle):
    for h in links:
        low = h.lower()
        if needle in low and not bad_social_path(low) and social_slug_ok(name, low):
            return h
    return ""


def extract_people(soup, page_url):
    people = from_jsonld(soup)
    emails, li_links, soc_links = set(), [], []
    for a in soup.find_all("a", href=True):
        h = a["href"].strip()
        low = h.lower()
        clean = h.split("?")[0].rstrip("/")
        if low.startswith("mailto:"):
            emails.add(low[7:].split("?")[0].strip())
        elif "linkedin.com/in/" in low:
            li_links.append(clean)
        elif "facebook.com/" in low or "instagram.com/" in low:
            soc_links.append(clean)
    text_people, text_emails = from_text(soup)
    emails |= text_emails

    uniq, seen = [], set()
    for p in people + text_people:
        k = re.sub(r"[^a-z]", "", p["name"].lower())
        if k and k not in seen:
            seen.add(k)
            uniq.append(p)
    card_links(soup, uniq)

    out = []
    for p in uniq:
        em = p["email"] or match_email(p["name"], emails)
        li = p["linkedin"] or match_li(p["name"], li_links)
        fb = p["facebook"] or match_social(p["name"], soc_links, "facebook.com/")
        ig = p["instagram"] or match_social(p["name"], soc_links, "instagram.com/")
        conf = (80 if p["structured"] else 55) + (15 if em else 0) + (10 if li else 0) + (5 if p["phone"] else 0) + (5 if (fb or ig) else 0)
        out.append({
            "name": p["name"],
            "title": p["title"],
            "email": em,
            "linkedin": li,
            "facebook": fb,
            "instagram": ig,
            "phone": p["phone"],
            "phone_source": p["phone_source"],
            "source": "Website (structured data)" if p["structured"] else "Website team/about page",
            "source_url": page_url,
            "confidence": min(conf, 100),
        })
    out.sort(key=lambda x: (rank(x["title"]), -x["confidence"]))
    return out[:8]
