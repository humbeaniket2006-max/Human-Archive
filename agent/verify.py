"""Verification gate. Plain code, no model: a person counts as verified only when their full
name appears in evidence from at least two independent sources (different registrable domains)
that the agent actually retrieved. The model's own claims are never evidence."""
from __future__ import annotations

import re
import unicodedata

from .discover import domain_of

HONORIFICS = {"mr", "mrs", "ms", "dr", "shri", "smt", "sri", "er", "prof", "ca"}
# Sites that copy each other or the business's own submission; they still count as one source each.
SAME_SOURCE_GROUPS = [{"justdial.com", "jsdl.in"}, {"linkedin.com", "lnkd.in"}]


def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9 ]+", " ", s.lower())


def name_tokens(name: str) -> list[str]:
    return [t for t in norm(name).split() if t not in HONORIFICS and len(t) > 1]


def name_in(name: str, text: str) -> bool:
    """All name tokens appear as whole words. Needs at least first and last name."""
    toks = name_tokens(name)
    if len(toks) < 2:
        return False
    words = set(norm(text).split())
    return all(t in words for t in toks)


def source_id(url: str) -> str:
    d = domain_of(url)
    for group in SAME_SOURCE_GROUPS:
        if d in group:
            return sorted(group)[0]
    return d


COMPANY_STOP = {
    "pvt", "ltd", "private", "limited", "india", "the", "and", "services", "service", "repair", "centre", "center",
    "authorised", "authorized", "official", "store", "shop", "care",
    # address words in Maps names ("... - Sector 29") are not part of a company's identity
    "sector", "road", "nagar", "market", "phase", "block", "near", "opp", "main", "plaza", "mall",
    "delhi", "new", "gurgaon", "gurugram", "noida", "faridabad", "ghaziabad", "ncr",
}


def brand_word_spans(words: list[str], brand_domain: str) -> set[int]:
    """Indexes of words that spell the brand: one word or a run of words joined, e.g. "Hero MotoCorp" for
    heromotocorp.com, "Blue Star" for bluestarindia.com. Exact runs only, so "Sam" is not "samsung"."""
    label = norm(brand_domain.split(".")[0]).replace(" ", "")
    if not label:
        return set()
    targets = {label, label.removesuffix("india")} - {""}
    out: set[int] = set()
    for i in range(len(words)):
        joined = ""
        for j in range(i, len(words)):
            joined += words[j]
            if joined in targets:
                out.update(range(i, j + 1))
            if len(joined) >= len(label):
                break
    return out


def company_tokens(company_name: str, ignore: str = "") -> list[str]:
    """Distinctive words of a company name. `ignore` is a brand domain (e.g. samsung.com for an authorised
    centre): the brand's words are dropped, so a brand executive named next to the brand does not count."""
    words = norm(company_name).split()
    drop = brand_word_spans(words, ignore) if ignore else set()
    return [t for i, t in enumerate(words) if i not in drop and t not in COMPANY_STOP and len(t) > 2]


def check_person(name: str, evidence: list[dict], company_name: str = "", company_domain: str = "", ignore: str = "") -> dict:
    """evidence: [{"url","text","kind"}] gathered by the agent (fetched pages, search results, citations).

    On the company's own site the name alone is enough. Anywhere else the same text must also
    mention the company, so a different person with the same name (common in India) does not count.
    """
    ctoks = company_tokens(company_name, ignore)

    def counts(e: dict) -> bool:
        text = e.get("text", "")
        if not e.get("url") or not name_in(name, text):
            return False
        if company_domain and source_id(e["url"]) == source_id("https://" + company_domain):
            return True
        words = set(norm(text).split())
        return bool(ctoks) and any(t in words for t in ctoks)

    hits = [e for e in evidence if counts(e)]
    sources = sorted({source_id(e["url"]) for e in hits})
    return {
        "name": name,
        "verified": len(sources) >= 2,
        "sources": sources,
        "urls": sorted({e["url"] for e in hits})[:5],
        "reason": ("found on " + ", ".join(sources)) if sources else ("name too short to verify" if len(name_tokens(name)) < 2 else "name not found in any retrieved source"),
    }


def emails_on_pages(pages: list[dict], company_domain: str) -> list[dict]:
    """Emails printed on fetched pages. Company-domain and personal webmail kept; others (e.g. web agency) dropped."""
    webmail = {"gmail.com", "yahoo.com", "yahoo.co.in", "outlook.com", "hotmail.com", "rediffmail.com", "icloud.com"}
    out, seen = [], set()
    for p in pages:
        for e in p.get("emails", []):
            d = e.split("@")[-1]
            if e in seen or not (d == company_domain or d.endswith("." + company_domain) or d in webmail):
                continue
            seen.add(e)
            out.append({"email": e, "url": p["url"]})
    return out


def pick_email(emails: list[dict], person_name: str) -> dict | None:
    """Prefer an address that contains the person's first or last name, then generic business inboxes."""
    toks = name_tokens(person_name or "")
    for e in emails:
        local = e["email"].split("@")[0]
        if toks and any(t in local for t in toks):
            return e | {"kind": "personal"}
    for pref in ("owner", "director", "founder", "ceo", "franchise", "business", "info", "contact", "support", "care", "hello"):
        for e in emails:
            if e["email"].split("@")[0].startswith(pref):
                return e | {"kind": "business inbox"}
    return (emails[0] | {"kind": "business inbox"}) if emails else None
