"""Offline Phase 01 tests. All names and URLs are synthetic."""
from pathlib import Path

import yaml

from agent import enrich
from agent.fetch import is_public_url
from agent.llm import parse_json
from agent.schema import Company, Site, Sourced
from agent.verify import check_person, emails_on_pages, name_in, pick_email

CFG = yaml.safe_load((Path(__file__).parent.parent / "industries" / "repair_servicing.yaml").read_text())


def company():
    s = Site("p1", "TestFix Phone Repair", "Sector 29, Gurgaon", "Gurgaon", "https://maps.google.com/?cid=1",
             phone="098100 00000", website="https://testfix.example/", reviews=300, lat=28.46, lng=77.03)
    return Company(key="domain:testfix.example", name=Sourced("TestFix", s.maps_url, "places_api"),
                   sub_type="mobile and electronics repair", city="Delhi NCR", sites=[s],
                   website=Sourced("https://testfix.example/", s.maps_url, "places_api"))


def test_name_matching():
    assert name_in("Mr. Arjun Testwala", "Founder Arjun Testwala, TestFix")
    assert not name_in("Arjun", "Arjun runs TestFix")            # single name cannot be verified
    assert not name_in("Arjun Testwala", "Arjun Test wala")      # whole words only


def test_two_independent_sources_needed():
    ev = [{"url": "https://testfix.example/about", "text": "Founded by Arjun Testwala"},
          {"url": "https://testfix.example/team", "text": "Arjun Testwala, founder"}]
    assert not check_person("Arjun Testwala", ev, "TestFix", "testfix.example")["verified"]  # same domain twice
    ev.append({"url": "https://www.linkedin.com/in/arjun-testwala", "text": "Arjun Testwala - Founder - TestFix | LinkedIn"})
    assert check_person("Arjun Testwala", ev, "TestFix", "testfix.example")["verified"]


def test_same_name_other_company_does_not_count():
    ev = [{"url": "https://testfix.example/about", "text": "Founded by Arjun Testwala"},
          {"url": "https://www.linkedin.com/in/someone", "text": "Arjun Testwala - Sales Manager - OtherCorp"}]
    assert not check_person("Arjun Testwala", ev, "TestFix", "testfix.example")["verified"]


def test_emails_filtered_and_picked():
    pages = [{"url": "https://testfix.example/contact", "emails": ["arjun@testfix.example", "info@testfix.example", "hi@webagency.example", "logo@2x.png"]}]
    found = emails_on_pages(pages, "testfix.example")
    assert {e["email"] for e in found} == {"arjun@testfix.example", "info@testfix.example"}
    assert pick_email(found, "Arjun Testwala")["kind"] == "personal"
    assert pick_email(found, "")["email"] == "info@testfix.example"


def test_parse_json_and_url_guard():
    assert parse_json('text\n```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json("no json") == {}
    assert not is_public_url("http://127.0.0.1/admin")
    assert not is_public_url("file:///etc/passwd")


def test_apply_verified_and_unverified(tmp_path):
    good = {"facts": {"ownership": "owner_operated", "people": [{"name": "Arjun Testwala", "title": "Founder",
                      "linkedin_url": "https://www.linkedin.com/in/arjun-testwala", "source_urls": []}]},
            "evidence": [{"url": "https://testfix.example/about", "text": "Founded by Arjun Testwala", "kind": "fetched_page"},
                         {"url": "https://www.linkedin.com/in/arjun-testwala", "text": "Arjun Testwala - Founder - TestFix", "kind": "search_result"}],
            "pages": [{"url": "https://testfix.example/contact", "emails": ["info@testfix.example"]}]}
    c = company()
    enrich.apply(c, good, CFG)
    assert c.status == "verified" and c.contact.value["name"] == "Arjun Testwala"
    assert c.first_channel == "LinkedIn" and c.score_parts["ownership"] == "owner_operated"

    invented = {"facts": {"people": [{"name": "Made Upname", "title": "Owner", "linkedin_url": "https://www.linkedin.com/in/fake", "source_urls": []}]},
                "evidence": [], "pages": []}
    c2 = company()
    enrich.apply(c2, invented, CFG)
    assert c2.status != "verified"
    assert c2.contact.value["name"] == ""                 # unchecked name never reaches the sheet
    assert "Made Upname" in c2.status_reason
    assert c2.contact.value["linkedin"] == ""             # LinkedIn URL not returned by search is dropped


class FakeLLM:
    answer = '{"ownership": "franchise", "people": [], "still_operating": true}'
    prompts = []

    def __init__(self, *a, **k):
        self.model, self.base_url = "fake-model", "http://fake"
        self.usage = {"input_tokens": 10, "output_tokens": 5, "calls": 0}

    def complete(self, system, prompt):
        self.usage["calls"] += 1
        FakeLLM.prompts.append(prompt)
        return self.answer


class FakeSearcher:
    results = []

    def __init__(self, *a, **k):
        self.provider, self.calls, self.errors = "fake", 0, 0

    def search(self, query, n=8):
        self.calls += 1
        return list(self.results)


def run_offline(tmp_path, monkeypatch, answer, results=()):
    monkeypatch.setattr(enrich, "LLM", type("L", (FakeLLM,), {"answer": answer}))
    monkeypatch.setattr(enrich, "Searcher", type("S", (FakeSearcher,), {"results": list(results)}))
    monkeypatch.setattr(enrich, "fetch_site", lambda url: [])
    monkeypatch.setattr(enrich, "fetch", lambda url: None)
    FakeLLM.prompts = []
    return enrich.enrich_all([company()], CFG, tmp_path, log=lambda *_: None)


def test_enrich_all_offline(tmp_path, monkeypatch):
    done, stats = run_offline(tmp_path, monkeypatch, FakeLLM.answer)
    assert done[0].status == "company verified, contact unverified"
    assert stats["errors"] == 0 and stats["web_search_requests"] == 3 and stats["llm_cost_usd"] == 0
    assert "<website_text>" in FakeLLM.prompts[0] and "<search_results>" in FakeLLM.prompts[0]
    assert (tmp_path / "cache").exists()


def test_search_results_are_evidence_for_verification(tmp_path, monkeypatch):
    results = [
        {"url": "https://www.linkedin.com/in/arjun-testwala", "title": "Arjun Testwala - Founder - TestFix | LinkedIn", "snippet": ""},
        {"url": "https://news.example/testfix", "title": "TestFix expands", "snippet": "TestFix founder Arjun Testwala said..."},
    ]
    answer = ('{"ownership": "owner_operated", "people": [{"name": "Arjun Testwala", "title": "Founder", '
              '"linkedin_url": "https://www.linkedin.com/in/arjun-testwala", "source_urls": []}], "still_operating": true}')
    done, _ = run_offline(tmp_path, monkeypatch, answer, results)
    assert done[0].status == "verified"
    assert done[0].contact.value["linkedin"] == "https://www.linkedin.com/in/arjun-testwala"
    assert "https://news.example/testfix" in FakeLLM.prompts[0]


def test_name_only_from_model_is_not_verified(tmp_path, monkeypatch):
    results = [{"url": "https://news.example/x", "title": "TestFix opens new store", "snippet": "no names here"}]
    answer = '{"people": [{"name": "Made Upname", "title": "Owner", "source_urls": ["https://news.example/x"]}]}'
    done, _ = run_offline(tmp_path, monkeypatch, answer, results)
    assert done[0].status != "verified" and done[0].contact.value["name"] == ""


def test_bad_model_output_does_not_crash(tmp_path, monkeypatch):
    done, stats = run_offline(tmp_path, monkeypatch, '{"people": ["just a string", {"name": null}], "ownership": "weird"}')
    assert stats["errors"] == 0 and done[0].score_parts["ownership"] == "unknown"


def test_llm_request_shape_and_429_retry(monkeypatch):
    import agent.llm as lm

    calls = []

    class R:
        def __init__(self, code, body=None, headers=None):
            self.status_code, self._body, self.headers, self.text = code, body or {}, headers or {}, ""

        def json(self):
            return self._body

    replies = [R(429, headers={"retry-after": "0"}),
               R(200, {"choices": [{"message": {"content": '{"ok": 1}'}}], "usage": {"prompt_tokens": 7, "completion_tokens": 3}})]

    def post(url, json, headers, timeout):
        calls.append((url, json, headers))
        return replies.pop(0)

    monkeypatch.setattr(lm.requests, "post", post)
    monkeypatch.setattr(lm.time, "sleep", lambda s: None)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    llm = lm.LLM("llama-3.3-70b-versatile", "https://api.groq.com/openai/v1", api_key="k")
    assert llm.complete("sys", "hi") == '{"ok": 1}'
    url, body, headers = calls[-1]
    assert url == "https://api.groq.com/openai/v1/chat/completions" and len(calls) == 2
    assert headers["Authorization"] == "Bearer k" and body["response_format"] == {"type": "json_object"}
    assert llm.usage == {"input_tokens": 7, "output_tokens": 3, "calls": 1}


def test_llm_needs_key_unless_local(monkeypatch):
    import pytest
    import agent.llm as lm

    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    with pytest.raises(SystemExit):
        lm.LLM("m", "https://api.groq.com/openai/v1")
    assert lm.LLM("m", "http://localhost:11434/v1").api_key == ""


def test_search_query_templates():
    qs = enrich.search_queries(company(), CFG)
    assert qs[0] == '"TestFix" Delhi NCR owner OR founder OR director' and len(qs) == CFG["llm"]["max_searches"]


def test_redirect_to_private_blocked(monkeypatch):
    import agent.fetch as fm

    class R:
        is_redirect = True
        headers = {"location": "http://127.0.0.1/secret"}
        def close(self): pass

    monkeypatch.setattr(fm, "is_public_url", lambda u: not u.startswith("http://127."))
    monkeypatch.setattr(fm.requests, "get", lambda *a, **k: R())
    assert fm.fetch("https://public.example/") is None
