"""Offline test: fake Places responses (clearly synthetic names) to check grouping, filters and scoring."""
from pathlib import Path

import yaml

from agent.discover import company_key, discover, domain_of, name_key, to_site
from agent.score import rank, score_company

CFG = yaml.safe_load((Path(__file__).parent.parent / "industries" / "repair_servicing.yaml").read_text())


def place(pid, name, web="", reviews=50, lat=28.46, lng=77.03, status="OPERATIONAL"):
    return {"id": pid, "displayName": {"text": name}, "formattedAddress": "addr", "googleMapsUri": f"https://maps.google.com/?cid={pid}",
            "websiteUri": web, "userRatingCount": reviews, "location": {"latitude": lat, "longitude": lng}, "businessStatus": status}


class FakeClient:
    calls = 0

    def search(self, text, lat, lng, radius_m, max_pages=3):
        self.calls += 1
        return [
            place("a1", "TestFix - Phone Repair - Sector 29", "https://www.testfix.in/stores/a"),
            place("a2", "TestFix | Phone Repair | MG Road", "https://testfix.in/stores/b"),
            place("b1", "Solo Mobile Clinic", "https://facebook.com/solo"),
            place("c1", "Urban Company Partner Hub"),
            place("d1", "Tiny Shop", reviews=2),
            place("e1", "Closed Place", status="CLOSED_PERMANENTLY"),
        ]


def test_helpers():
    assert domain_of("https://www.foo.co.in/x") == "foo.co.in"
    assert name_key("TestFix - Phone Repair - Sector 29") == "testfix"
    assert company_key(to_site(place("x", "A", "https://facebook.com/a"), "G", "q")).startswith("place:")


def test_discover_groups_and_filters():
    companies, stats = discover(CFG, "delhi_ncr", FakeClient(), log=lambda *_: None, max_queries=2)
    names = {c.name.value: c for c in companies}
    assert "TestFix" in names and names["TestFix"].n_sites == 2
    assert "Solo Mobile Clinic" in names
    assert not any("Urban Company" in n for n in names)
    assert stats["excluded_name"] >= 1 and stats["low_reviews"] >= 1 and stats["closed"] >= 1
    for c in companies:
        score_company(c, CFG)
    ranked = rank(companies)
    assert ranked[0].name.value == "TestFix"
    assert ranked[0].workers.method == "estimate"


def site(pid, name, web="", phone=""):
    return to_site({"id": pid, "displayName": {"text": name}, "websiteUri": web, "nationalPhoneNumber": phone, "location": {}}, "A", "q")


def test_same_shop_name_different_owners_not_merged():
    assert company_key(site("1", "Sai Mobile - Karol Bagh")) != company_key(site("2", "Sai Mobile - Noida"))


def test_same_phone_merged():
    assert company_key(site("1", "X", phone="098100 00000")) == company_key(site("2", "X 2", phone="+91 98100 00000"))


def test_hosting_platform_subdomains_not_merged():
    assert company_key(site("1", "A", "https://a.wixsite.com/x")) != company_key(site("2", "B", "https://b.wixsite.com/y"))


def test_oem_domain_split_per_operator():
    ops = {"samsung.com"}
    a = company_key(site("1", "Samsung Service X", "https://www.samsung.com/in/support/", "011 1111 1111"), ops)
    b = company_key(site("2", "Samsung Service Y", "https://www.samsung.com/in/support/", "011 2222 2222"), ops)
    assert a != b


def test_csv_formula_escaped():
    from agent.output import cell
    assert cell("=HYPERLINK(\"x\")") == "'=HYPERLINK(\"x\")"
    assert cell("Normal Name") == "Normal Name" and cell(5) == 5


# --- live-run fixes (7 Dec): shapes seen in real Places results, synthetic names ---

def test_builder_subdomains_are_separate_businesses():
    a = to_site({**place("g1", "Alpha Mobile", "https://alpha-mobile.grexa.site/"), "nationalPhoneNumber": "098100 00001"}, "Gurgaon", "q")
    b = to_site({**place("g2", "Beta Mobile", "https://beta-mobile.grexa.site/"), "nationalPhoneNumber": "098100 00002"}, "Gurgaon", "q")
    assert company_key(a) != company_key(b) and company_key(a) == "host:alpha-mobile.grexa.site"


def test_google_sites_are_generic_and_fall_back_to_phone():
    a = to_site({**place("s1", "Alpha", "https://sites.google.com/view/alpha/home"), "nationalPhoneNumber": "098100 00001"}, "Delhi", "q")
    b = to_site({**place("s2", "Beta", "https://sites.google.com/view/beta/home"), "nationalPhoneNumber": "098100 00002"}, "Delhi", "q")
    assert company_key(a) == "phone:9810000001" and company_key(a) != company_key(b)


def test_brand_locator_domain_split_per_operator():
    ops = set(CFG["operator_domains"])
    u = "https://servicecenter.samsungdigitalservicecenter.com/authorised-center-x/Home?utm_source=locator"
    a = to_site({**place("o1", "Authorised Center X", u), "nationalPhoneNumber": "098100 00001"}, "Gurgaon", "q")
    b = to_site({**place("o2", "Authorised Center Y", u.replace("-x", "-y")), "nationalPhoneNumber": "098100 00002"}, "Gurgaon", "q")
    assert company_key(a, ops) != company_key(b, ops) and company_key(a, ops).startswith("operator:samsungdigitalservicecenter.com:")


def test_same_chain_domain_still_grouped():
    a = to_site(place("c1", "Chain One", "https://www.chain.example/stores/a"), "Gurgaon", "q")
    b = to_site(place("c2", "Chain Two", "https://chain.example/stores/b"), "Delhi", "q")
    assert company_key(a) == company_key(b) == "domain:chain.example"
