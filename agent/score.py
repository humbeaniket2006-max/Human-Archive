"""Ranking. Each part is 0..1 and recorded on the row so the rank can be explained."""
from __future__ import annotations

import math
import re

from .discover import domain_of, haversine_km
from .schema import Company, Sourced

# Filled in Phase 01 from enrichment (company website, listings). Unknown until then.
OWNERSHIP_SPEED = {
    "owner_operated": 1.0,   # one owner on site decides
    "franchise": 0.9,        # franchise owner decides for their outlet
    "dealer": 0.85,          # OEM dealer principal
    "regional_chain": 0.6,   # regional head, a few approvals
    "corporate": 0.3,        # head office, slow
    "unknown": 0.5,
}


def estimate_workers(c: Company, cfg: dict) -> Sourced:
    if not c.workers.empty() and c.workers.method != "estimate":
        return c.workers  # keep a sourced number from enrichment
    per_site = cfg.get("workers_per_site_default", {}).get(c.sub_type, 4)
    n = per_site * max(c.n_sites, 1)
    return Sourced(n, "config: workers_per_site_default", "estimate",
                   f"{per_site} per site x {c.n_sites} {'site' if c.n_sites == 1 else 'sites'} found on Google Maps")


BRAND_NOTE = "brand-named, authorisation unverified"
INSTAGRAM_ONLY_FACTOR = 0.85


def websites(c: Company) -> set[str]:
    return {domain_of(u) for u in [c.website.value or ""] + [s.website for s in c.sites] if u}


def brand_words(cfg: dict) -> str:
    brands = cfg.get("brand_service_names", [])
    return r"\b(?:" + "|".join(re.escape(b) for b in brands) + r")\b" if brands else r"(?!x)x"


def brand_named_unverified(c: Company, cfg: dict) -> bool:
    """Name imitates a brand's own service ("Oppo Service Center", "Apple Repairing Centre", "Self Apple Care")
    and no site is on an authorised operator domain."""
    if not cfg.get("brand_service_names"):
        return False
    pat = brand_words(cfg) + r".{0,40}?\b(?:service|repair(?:ing)?\s+cent(?:re|er)|care)\b"
    names = [c.name.value or ""] + [s.name for s in c.sites]
    if not any(re.search(pat, n, re.I) for n in names):
        return False
    operators = {d.lower() for d in cfg.get("operator_domains", [])}
    return not any(d in operators or any(d.endswith("." + o) for o in operators) for d in websites(c))


def instagram_only(c: Company) -> bool:
    w = websites(c)
    return bool(w) and w <= {"instagram.com"}


def add_brand_note(c: Company) -> None:
    if c.score_parts.get("brand_named_unverified") and BRAND_NOTE not in (c.status_reason or ""):
        c.status_reason = f"{BRAND_NOTE}; {c.status_reason}" if c.status_reason else BRAND_NOTE


def score_company(c: Company, cfg: dict, ownership: str = "unknown") -> None:
    w = cfg["weights"]
    base = cfg["ops_base"]
    c.workers = estimate_workers(c, cfg)

    scale = min(1.0, math.log1p(int(c.workers.value or 0)) / math.log1p(80))
    skill = cfg.get("skill_by_sub_type", {}).get(c.sub_type, 0.5)
    speed = OWNERSHIP_SPEED.get(ownership, 0.5)
    dists = [haversine_km(s.lat, s.lng, base["lat"], base["lng"]) for s in c.sites if s.lat is not None]
    density = max(0.0, 1 - (min(dists) / 40.0)) if dists else 0.0
    reviews = sum(s.reviews for s in c.sites)
    evidence = min(1.0, math.log1p(reviews) / math.log1p(2000))

    parts = {"scale": scale, "skill": skill, "decision_speed": speed, "density": density, "evidence": evidence}
    total_w = sum(w.values())
    score = 100 * sum(parts[k] * w[k] for k in w) / total_w
    insta = instagram_only(c)
    if insta:  # no real website: weaker evidence the business is established
        score *= INSTAGRAM_ONLY_FACTOR
    c.score = round(score, 1)
    c.score_parts = {k: round(v, 2) for k, v in parts.items()} | {
        "ownership": ownership, "nearest_km": round(min(dists), 1) if dists else None,
        "instagram_only": insta, "brand_named_unverified": brand_named_unverified(c, cfg)}


def rank_key(c: Company, bonus: float = 0.0):
    """Brand-named listings without a verified authorisation never rank above independent shops."""
    return (not c.score_parts.get("brand_named_unverified", False), c.score + bonus)


def rank(companies: list[Company], keep: int | None = None, quota: int = 0, sub_types: list[str] | None = None) -> list[Company]:
    """Sort by rank_key. With keep and quota: first the top `quota` of each sub-type, then fill by score."""
    ordered = sorted(companies, key=rank_key, reverse=True)
    if keep is not None and quota:
        picked, seen = [], set()
        for st in sub_types or sorted({c.sub_type for c in companies}):
            for c in [c for c in ordered if c.sub_type == st][:quota]:
                picked.append(c); seen.add(id(c))
        picked += [c for c in ordered if id(c) not in seen][: max(0, keep - len(picked))]
        ranked = sorted(picked[:keep], key=rank_key, reverse=True)
    else:
        ranked = ordered[:keep]
    n = len(ranked)
    for i, c in enumerate(ranked):
        c.priority = "High" if i < n * 0.3 else "Medium" if i < n * 0.7 else "Low"
    return ranked
