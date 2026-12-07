"""Cleaning rules for a discovered list: exclusions, brand imitation, stuffing, Instagram-only, duplicates."""
import csv
from pathlib import Path

import yaml

from agent.clean import clean, removal_reason, write_removed
from agent.schema import Company, Site, Sourced

CFG = yaml.safe_load((Path(__file__).parent.parent / "industries" / "repair_servicing.yaml").read_text())
MOBILE = "mobile and electronics repair"


def co(key, name, web="", phone="", score=50.0):
    s = Site(place_id=key, name=name, address="", area="Gurgaon", maps_url=f"maps/{key}", website=web, phone=phone,
             reviews=40, lat=28.46, lng=77.03)
    c = Company(key=key, name=Sourced(name), sub_type=MOBILE, city="Delhi NCR", sites=[s],
                website=Sourced(web) if web else Sourced())
    c.score = score
    return c


def test_each_rule_names_its_reason():
    cases = {
        "1Ustaad Mobile Repair & Training Center": "excluded word: training",
        "Mobile Repair Institute (MRI)": "excluded word: institute",
        "Mobile Fixed instant Doorstep Service in Gurugram": "excluded word: doorstep",
        "MiniStep Mobile Repair Online Service": "excluded word: online service",
        "The Mobile Shoppe": "excluded word: shoppe",
        "GURUGRAM MOBILE REPAIRING CENTRE AND CYBER CAFE": "excluded word: cyber cafe",
        "Motorola Service Centre Gurugram": "brand-named",
        "HUAV Pixel Service Center": "brand-named",
        "One Plus OPPO Service Centre Gurgaon": "brand-named",
        "Self Apple Care Service Centre - UCO Computer": "brand-named",
        "Apple Repairing Centre - Special iPhone Repair": "brand-named",
        "Apple service iGenius Apple Store": "brand-named",
        "Mobi Nothing Service Centre": "brand-named",
        "Mobile Clinic Google pixel service center": "brand-named",
    }
    for name, want in cases.items():
        assert removal_reason(co("k", name, web="https://indie-shop.in"), CFG).startswith(want), name
    stuffed = co("s", "MOBILE SERVICE CENTER (PAID SERVICE) repairs", phone="9999552613")
    assert removal_reason(stuffed, CFG) == "keyword-stuffed name"
    insta = co("i", "Rahul Mobiles", web="https://www.instagram.com/rahulmobiles/")
    assert removal_reason(insta, CFG) == "only website is instagram.com"


def test_authorised_and_ordinary_shops_are_kept():
    assert removal_reason(co("a", "Samsung Service Centre Cyber Hub", web="https://www.samsung.com/in/support/"), CFG) == ""
    assert removal_reason(co("b", "Sai Mobile Clinic", phone="9811111111"), CFG) == ""
    assert removal_reason(co("c", "iPhone Repair Hub", web="https://iphonerepairhub.in"), CFG) == ""
    assert removal_reason(co("d", "Manish Mobile Care", web="https://manishmobilecare.com"), CFG) == ""


def test_duplicates_merge_on_shared_phone_or_website_only(tmp_path):
    a = co("a", "N. K Mobile Repairing", phone="098739 28995", score=70)
    b = co("b", "NK Mobile Repairing", phone="+91 98739 28995", score=60)       # same phone: duplicate
    c = co("c", "NK mobile repairing & accessories", phone="092123 45550")      # different phone: kept
    d = co("d", "Mobile world", web="https://mobileworldggn.com/", phone="1111111111", score=55)
    e = co("e", "Mobile World Sector 14", web="https://www.mobileworldggn.com/contact", phone="2222222222")
    f = co("f", "Mobile Care", web="https://www.instagram.com/x", phone="3333333333")
    g = co("g", "Mobile Care", web="https://www.instagram.com/y", phone="4444444444")  # instagram is not a shared site
    kept, removed = clean([a, b, c, d, e], CFG)
    names = {k.name.value for k in kept}
    assert names == {"N. K Mobile Repairing", "NK mobile repairing & accessories", "Mobile world"}
    nk = next(k for k in kept if k.key == "a")
    assert len(nk.sites) == 2                                             # absorbed the duplicate's listing
    reasons = dict((r.name.value, why) for r, why in removed)
    assert reasons["NK Mobile Repairing"].startswith("duplicate of N. K Mobile Repairing (shares phone")
    assert reasons["Mobile World Sector 14"].startswith("duplicate of Mobile world (shares web")
    kept2, removed2 = clean([f, g], {**CFG, "exclude_names": []})
    assert all(why == "only website is instagram.com" for _, why in removed2)
    write_removed(removed, tmp_path / "removed_rows.csv")
    rows = list(csv.DictReader((tmp_path / "removed_rows.csv").open()))
    assert len(rows) == 2 and all(r["Reason"] for r in rows)
