"""Ranking. Each part is 0..1 and recorded on the row so the rank can be explained."""
from __future__ import annotations

import math

from .discover import haversine_km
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
                   f"{per_site} per site x {c.n_sites} site(s) found on Google Maps")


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
    c.score = round(100 * sum(parts[k] * w[k] for k in w) / total_w, 1)
    c.score_parts = {k: round(v, 2) for k, v in parts.items()} | {"ownership": ownership, "nearest_km": round(min(dists), 1) if dists else None}


def rank(companies: list[Company], keep: int | None = None) -> list[Company]:
    ranked = sorted(companies, key=lambda c: c.score, reverse=True)[:keep]
    n = len(ranked)
    for i, c in enumerate(ranked):
        c.priority = "High" if i < n * 0.3 else "Medium" if i < n * 0.7 else "Low"
    return ranked
