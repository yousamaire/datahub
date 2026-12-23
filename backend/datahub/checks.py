import re
from functools import lru_cache
import dns.resolver
import phonenumbers
from phonenumbers import PhoneNumberFormat as PNF

GENERIC = {
    "care", "home", "health", "services", "service", "medical", "center", "centre", "inc", "llc",
    "the", "and", "group", "clinic", "agency", "senior", "living", "company", "dental", "dentistry",
    "family", "associates", "solutions", "practice", "office", "offices", "pllc", "corp",
}


def find_phones(text):
    out, seen = [], set()
    for m in phonenumbers.PhoneNumberMatcher(str(text or ""), "US"):
        n = m.number
        if n.country_code != 1 or not phonenumbers.is_valid_number(n):
            continue
        nat = str(n.national_number)
        if nat[3:6] == "555" or len(set(nat)) <= 2:
            continue
        e164 = phonenumbers.format_number(n, PNF.E164)
        if e164 not in seen:
            seen.add(e164)
            out.append((phonenumbers.format_number(n, PNF.NATIONAL), e164))
    return out


def clean_phone(raw):
    found = find_phones(raw)
    return found[0][0] if found else ""


def to_dial(raw):
    found = find_phones(raw)
    return found[0][1] if found else ""


def digits10(p):
    return re.sub(r"\D", "", str(p))[-10:]


@lru_cache(maxsize=5000)
def has_mx(domain):
    try:
        dns.resolver.resolve(domain, "MX", lifetime=3)
        return True
    except (dns.resolver.NXDOMAIN, dns.resolver.NoNameservers):
        return False
    except dns.resolver.NoAnswer:
        try:
            dns.resolver.resolve(domain, "A", lifetime=3)
            return True
        except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer, dns.resolver.NoNameservers):
            return False
        except Exception:
            return None
    except Exception:
        return None


def name_tokens(s):
    return {t for t in re.split(r"[^a-z]+", str(s).lower()) if len(t) >= 3 and t not in GENERIC}


def name_check(listing, site_texts, domain):
    lt = name_tokens(listing)
    if not lt or not site_texts:
        return "Unknown"
    st = name_tokens(" ".join(site_texts))
    dom = re.sub(r"[^a-z]", "", domain.lower())
    if lt & st or any(len(t) >= 4 and t in dom for t in lt):
        return "Match"
    return "Mismatch"


def score_business(r):
    s = 0
    if r.get("Website Status") == "Live":
        s += 30
    srcs = [x for x in str(r.get("Phone Sources", "")).split(" + ") if x]
    s += 25 if len(srcs) >= 2 else (10 if srcs else 0)
    if r.get("Name Check") == "Match":
        s += 15
    if r.get("Email Check") == "MX OK":
        s += 10
    if any(r.get(k) for k in ("LinkedIn", "Facebook", "Instagram", "Other Socials")):
        s += 5
    if r.get("_people"):
        s += 15
    return min(s, 100)


def prep_unscanned(r):
    for k in ("Email", "LinkedIn", "Facebook", "Instagram", "Other Socials", "Alt Phone", "Email Check", "Name Check", "Website Status", "Last Verified"):
        r.setdefault(k, "")
    r["Verified"] = "Not Scanned" if r.get("Website") else "Phone Only"
    r["Phone Sources"] = ("NPI Registry" if r.get("_people") else "Listing") if r.get("Phone") else ""
    r["Confidence Score"] = score_business(r)
