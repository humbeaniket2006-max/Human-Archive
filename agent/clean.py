"""Clean a discovered list with the rules in the industry config, and log every removed row with its reason.

  python -m agent.run clean --industry industries/repair_servicing.yaml --run data/runs/<run>

Rules, in order:
  1. exclude_names: a word from the config in the name or website host (training institutes, doorstep-only,
     online-only, retail "shoppe", cyber cafes, gig platforms)
  2. brand-imitating name ("Oppo Service Center", "Apple Repairing Centre") with no site on an operator domain
  3. keyword-stuffed name ("(paid service)", or four or more brand names in one name)
  4. only website is instagram.com
  5. true duplicates: companies sharing a phone number or a website are merged; the best-scored one is kept
"""
from __future__ import annotations

import csv
import re
from pathlib import Path

from .discover import GENERIC_DOMAINS, HOSTING_PLATFORMS, domain_of, host_of, phone_key
from .schema import Company
from .score import brand_named_unverified, brand_words, instagram_only

STUFFED_PHRASES = ("paid service",)
STUFFED_MIN_BRANDS = 4


def all_names(c: Company) -> list[str]:
    return [c.name.value or ""] + [s.name for s in c.sites]


def keyword_stuffed(c: Company, cfg: dict) -> bool:
    for n in all_names(c):
        low = n.lower()
        if any(p in low for p in STUFFED_PHRASES):
            return True
        brands = {m.lower().replace(" ", "") for m in re.findall(brand_words(cfg), n, re.I)}
        if len(brands) >= STUFFED_MIN_BRANDS:
            return True
    return False


def excluded_word(c: Company, cfg: dict) -> str:
    words = [w.lower() for w in cfg.get("exclude_names", [])]
    hosts = [host_of(u) for u in [c.website.value or ""] + [s.website for s in c.sites] if u]
    for w in words:
        if any(w in n.lower() for n in all_names(c)) or any(w.replace(" ", "") in h for h in hosts):
            return w
    return ""


def removal_reason(c: Company, cfg: dict) -> str:
    w = excluded_word(c, cfg)
    if w:
        return f"excluded word: {w}"
    if brand_named_unverified(c, cfg):
        return "brand-named service centre, authorisation unverified (not on an operator domain)"
    if keyword_stuffed(c, cfg):
        return "keyword-stuffed name"
    if instagram_only(c):
        return "only website is instagram.com"
    return ""


def website_id(url: str, operator_domains: set[str]) -> str:
    """The shop's own website, as discover groups it. '' for social, directory and brand-operator sites."""
    d, host = domain_of(url), host_of(url)
    if not d or any(x == g or x.endswith("." + g) for g in GENERIC_DOMAINS for x in (d, host)) or d in operator_domains:
        return ""
    return host if (d in HOSTING_PLATFORMS or host != d) else d


def _ids(c: Company, operator_domains: set[str] = frozenset()) -> set[str]:
    """Phone numbers and own websites of every site."""
    out = {f"phone:{phone_key(s.phone)}" for s in c.sites if phone_key(s.phone)}
    for u in [c.website.value or ""] + [s.website for s in c.sites]:
        w = website_id(u, operator_domains) if u else ""
        if w:
            out.add(f"web:{w}")
    return out


def merge_duplicates(companies: list[Company], operator_domains: set[str] = frozenset()) -> tuple[list[Company], list[tuple[Company, str]]]:
    """Union companies that share a phone or website. Keeps the highest score; its sites absorb the others'."""
    parent = list(range(len(companies)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    owner: dict[str, int] = {}
    ids = [_ids(c, operator_domains) for c in companies]
    for i, c in enumerate(companies):
        for k in ids[i]:
            if k in owner:
                parent[find(i)] = find(owner[k])
            else:
                owner[k] = i
    groups: dict[int, list[int]] = {}
    for i in range(len(companies)):
        groups.setdefault(find(i), []).append(i)
    kept, removed = [], []
    for members in groups.values():
        best = max(members, key=lambda i: companies[i].score)
        keep = companies[best]
        for i in members:
            if i == best:
                continue
            dup = companies[i]
            shared = sorted(ids[i] & ids[best]) or sorted(ids[i])
            known = {s.place_id for s in keep.sites}
            keep.sites += [s for s in dup.sites if s.place_id not in known]
            removed.append((dup, f"duplicate of {keep.name.value} (shares {shared[0].split(':', 1)[0]} {shared[0].split(':', 1)[1]})"))
        kept.append(keep)
    return kept, removed


def clean(companies: list[Company], cfg: dict) -> tuple[list[Company], list[tuple[Company, str]]]:
    kept, removed = [], []
    for c in companies:
        r = removal_reason(c, cfg)
        (removed.append((c, r)) if r else kept.append(c))
    kept, dups = merge_duplicates(kept, {d.lower() for d in cfg.get("operator_domains", [])})
    return kept, removed + dups


REMOVED_COLUMNS = ["Company name", "Type of business", "Phone", "Website", "Maps link", "Score", "Reason"]


def write_removed(removed: list[tuple[Company, str]], path: Path) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(REMOVED_COLUMNS)
        for c, reason in removed:
            phones = "; ".join(sorted({s.phone for s in c.sites if s.phone}))
            webs = "; ".join(sorted({u for u in [c.website.value or ""] + [s.website for s in c.sites] if u}))
            w.writerow([c.name.value, c.sub_type, phones, webs, c.sites[0].maps_url if c.sites else "", c.score, reason])
