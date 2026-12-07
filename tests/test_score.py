"""Ranking rules: per-sub-type quota, brand-named listings, Instagram-only sites, wording."""
from pathlib import Path

import yaml

from agent.enrich import why_line
from agent.score import BRAND_NOTE, add_brand_note, rank, score_company
from agent.schema import Company, Site, Sourced

CFG = yaml.safe_load((Path(__file__).parent.parent / "industries" / "repair_servicing.yaml").read_text())
SUBS = [st["name"] for st in CFG["sub_types"]]


def co(key, name, sub, score=50.0, web="", reviews=50):
    s = Site(place_id=key, name=name, address="", area="Gurgaon", maps_url=f"maps/{key}", website=web,
             reviews=reviews, lat=28.46, lng=77.03)
    c = Company(key=key, name=Sourced(name), sub_type=sub, city="Delhi NCR", sites=[s],
                website=Sourced(web) if web else Sourced())
    c.score = score
    return c


def test_quota_keeps_top_n_of_each_sub_type_then_fills_by_score():
    mobile = [co(f"m{i}", f"Mobile {i}", SUBS[0], 90 - i * 0.1) for i in range(40)]
    others = [co(f"{st[:3]}{i}", f"{st} {i}", st, 40 - i) for st in SUBS[1:] for i in range(3)]
    ranked = rank(mobile + others, keep=20, quota=2, sub_types=SUBS)
    counts = {st: sum(c.sub_type == st for c in ranked) for st in SUBS}
    assert all(counts[st] == 2 for st in SUBS[1:])          # every sub-type gets its quota
    assert counts[SUBS[0]] == 20 - 2 * (len(SUBS) - 1)       # rest filled by score (mobile is highest)
    assert [c.score for c in ranked] == sorted((c.score for c in ranked), reverse=True)
    # without a quota, the old behaviour: pure score order
    assert {c.sub_type for c in rank(mobile + others, keep=20)} == {SUBS[0]}


def test_brand_named_listing_ranks_below_independent_and_is_marked():
    fake = co("b", "Oppo Service Center - Sector 29", SUBS[0], web="https://oppo-repair-gurgaon.in")
    indie = co("i", "Sai Mobile Clinic", SUBS[0])
    real = co("r", "Samsung Service Centre Cyber Hub", SUBS[0], web="https://www.samsung.com/in/support/")
    for c in (fake, indie, real):
        score_company(c, CFG)
        add_brand_note(c)
    fake.score = 99  # even with a higher score
    assert fake.score_parts["brand_named_unverified"] and BRAND_NOTE in fake.status_reason
    assert not real.score_parts["brand_named_unverified"]   # authorised operator domain
    assert not indie.score_parts["brand_named_unverified"]
    assert rank([fake, indie, real])[-1] is fake
    add_brand_note(fake)
    assert fake.status_reason.count(BRAND_NOTE) == 1


def test_brand_word_without_service_centre_is_not_flagged():
    c = co("x", "Apple Leaf Laundry", SUBS[4])
    score_company(c, CFG)
    assert not c.score_parts["brand_named_unverified"]


def test_instagram_only_site_scores_lower():
    a = co("a", "Shop A", SUBS[0], web="https://www.instagram.com/shopa/")
    b = co("b", "Shop B", SUBS[0], web="https://shopb.in")
    score_company(a, CFG); score_company(b, CFG)
    assert a.score_parts["instagram_only"] and not b.score_parts["instagram_only"]
    assert a.score < b.score


def test_new_exclude_names_present():
    for w in ("training", "institute", "academy", "doorstep", "online service", "cyber cafe", "shoppe"):
        assert w in CFG["exclude_names"]


def test_branch_wording_singular_and_plural():
    c = co("w", "Shop", SUBS[0])
    score_company(c, CFG)
    c.score_parts["branches_stated"] = 1
    assert "1 branch stated" in why_line(c)
    c.score_parts["branches_stated"] = 3
    assert "3 branches stated" in why_line(c)
    c.score_parts.pop("branches_stated")
    assert "1 site on Maps" in why_line(c)


def test_worker_estimate_wording_singular():
    c = co("e", "Shop", SUBS[0])
    score_company(c, CFG)
    assert "x 1 site found" in c.workers.evidence and "site(s)" not in c.workers.evidence
