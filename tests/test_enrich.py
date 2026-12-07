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
    good = {"facts": {"ownership": "owner_operated", "ownership_source": "https://testfix.example/about", "people": [{"name": "Arjun Testwala", "title": "Founder",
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


# --- review fixes (7 Dec) ---

def test_llm_base_url_env_overrides_config(monkeypatch):
    import agent.llm as lm

    monkeypatch.setenv("LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("LLM_MODEL", "llama3.1")
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    llm = lm.LLM(CFG["llm"]["model"], CFG["llm"]["base_url"])  # what enrich_all passes from the YAML
    assert llm.base_url == "http://localhost:11434/v1" and llm.model == "llama3.1"


def test_llm_no_sleep_after_last_attempt_and_backoff_capped(monkeypatch):
    import pytest
    import agent.llm as lm

    class R:
        status_code, headers, text = 429, {}, "rate limited"

    sleeps = []
    monkeypatch.setattr(lm.requests, "post", lambda *a, **k: R())
    monkeypatch.setattr(lm.time, "sleep", sleeps.append)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    with pytest.raises(RuntimeError):
        lm.LLM("m", "https://api.groq.com/openai/v1", api_key="k").complete("s", "p")
    assert len(sleeps) == 5 and max(sleeps) <= lm.MAX_BACKOFF_S
    assert lm.retry_wait("7", 0) == 7 and lm.retry_wait("9999", 0) == 60 and lm.retry_wait("soon", 1) == 8


class FailingSearcher(FakeSearcher):
    fail = "all"

    def search(self, query, n=8):
        from agent.search import SearchFailed
        self.calls += 1
        if self.fail == "all" or (self.fail == "first" and self.calls == 1):
            raise SearchFailed("rate limited")
        return []


def test_failed_search_is_not_cached(tmp_path, monkeypatch):
    for fail in ("all", "first"):
        monkeypatch.setattr(enrich, "LLM", FakeLLM)
        monkeypatch.setattr(enrich, "Searcher", type("S", (FailingSearcher,), {"fail": fail}))
        monkeypatch.setattr(enrich, "fetch_site", lambda url: [])
        done, stats = enrich.enrich_all([company()], CFG, tmp_path / fail, log=lambda *_: None)
        assert not list((tmp_path / fail / "cache").glob("*.json")), fail
    assert done[0].status != "excluded"


def test_empty_model_answer_is_not_cached(tmp_path, monkeypatch):
    run_offline(tmp_path, monkeypatch, "sorry, I cannot help")
    assert not list((tmp_path / "cache").glob("*.json"))
    run_offline(tmp_path, monkeypatch, FakeLLM.answer)
    assert len(list((tmp_path / "cache").glob("*.json"))) == 1


def test_search_config_error_stops_the_run(tmp_path, monkeypatch):
    from agent.search import SearchConfigError

    class BadKey(FakeSearcher):
        def search(self, query, n=8):
            raise SearchConfigError("Tavily 401")

    monkeypatch.setattr(enrich, "LLM", FakeLLM)
    monkeypatch.setattr(enrich, "Searcher", BadKey)
    monkeypatch.setattr(enrich, "fetch_site", lambda url: [])
    done, stats = enrich.enrich_all([company(), company()], CFG, tmp_path, log=lambda *_: None)
    assert "Tavily 401" in stats["stopped"]                      # returned, not raised: finished work is kept
    assert all(c.status == "unverified" for c in done)
    assert any(c.status_reason.startswith("not researched: run stopped") for c in done)


def test_ownership_needs_a_retrieved_source():
    ev = [{"url": "https://testfix.example/about", "text": "TestFix is a franchise", "kind": "fetched_page"}]
    c = company()
    enrich.apply(c, {"facts": {"ownership": "franchise", "ownership_source": "https://made-up.example/about"},
                     "evidence": ev, "pages": []}, CFG)
    assert c.score_parts["ownership"] == "unknown" and c.score_parts["ownership_source"] is None
    c2 = company()
    enrich.apply(c2, {"facts": {"ownership": "franchise", "ownership_source": "https://testfix.example/about"},
                      "evidence": ev, "pages": []}, CFG)
    assert c2.score_parts["ownership"] == "franchise"


def test_malformed_fields_skip_the_field_not_the_company():
    ev = [{"url": "https://testfix.example/about", "text": "Founded by Arjun Testwala", "kind": "fetched_page"},
          {"url": "https://news.example/a", "text": "TestFix founder Arjun Testwala", "kind": "search_result"}]
    facts = {"ownership": {"type": "franchise"}, "ownership_source": ["x"],
             "people": [{"name": ["Bad", "Name"], "title": 5},
                        {"name": "Arjun Testwala", "title": {"t": 1}, "linkedin_url": 7}]}
    c = company()
    enrich.apply(c, {"facts": facts, "evidence": ev, "pages": []}, CFG)
    assert c.status == "verified" and c.contact.value["name"] == "Arjun Testwala"
    assert c.contact.value["title"] == "" and c.score_parts["ownership"] == "unknown"


def test_brand_executive_is_not_an_authorised_centres_contact():
    s = Site("p9", "Samsung Service Centre - Sector 29", "Sector 29, Gurgaon", "Gurgaon", "https://maps.google.com/?cid=9",
             phone="098100 11111", website="https://www.samsung.com/in/support/", reviews=200, lat=28.46, lng=77.03)
    c = Company(key="operator:samsung.com:9810011111", name=Sourced(s.name, s.maps_url, "places_api"),
                sub_type="mobile and electronics repair", city="Delhi NCR", sites=[s],
                website=Sourced(s.website, s.maps_url, "places_api"))
    ev = [{"url": "https://www.samsung.com/in/about-us/leadership/", "text": "Ravi Brandexec, President, Samsung India", "kind": "search_result"},
          {"url": "https://news.example/samsung", "text": "Samsung India head Ravi Brandexec said in Sector 29", "kind": "search_result"}]
    enrich.apply(c, {"facts": {"people": [{"name": "Ravi Brandexec", "title": "President"}]}, "evidence": ev,
                     "pages": [{"url": "https://www.samsung.com/in/contact/", "emails": ["support@samsung.com"]}]}, CFG)
    assert c.status != "verified" and c.contact.value["name"] == ""
    assert c.contact.value["email"] == ""                       # brand inbox is not the outlet's


def test_operator_site_not_fetched(tmp_path, monkeypatch):
    s = Site("p9", "Samsung Service Centre - Sector 29", "addr", "Gurgaon", "https://maps.google.com/?cid=9",
             website="https://www.samsung.com/in/support/", reviews=200, lat=28.46, lng=77.03)
    c = Company(key="operator:samsung.com:x", name=Sourced(s.name, s.maps_url, "places_api"),
                sub_type="mobile and electronics repair", city="Delhi NCR", sites=[s],
                website=Sourced(s.website, s.maps_url, "places_api"))
    fetched = []
    monkeypatch.setattr(enrich, "LLM", FakeLLM)
    monkeypatch.setattr(enrich, "Searcher", FakeSearcher)
    monkeypatch.setattr(enrich, "fetch_site", lambda url: fetched.append(url) or [])
    enrich.enrich_all([c], CFG, tmp_path, log=lambda *_: None)
    assert fetched == []


def test_json_true_is_not_a_count():
    ev = [{"url": "https://testfix.example/about", "text": "x", "kind": "fetched_page"}]
    c = company()
    enrich.apply(c, {"facts": {"hands_on_staff": True, "staff_source": "https://testfix.example/about",
                               "branches_in_city": True, "branches_source": "https://testfix.example/about"},
                     "evidence": ev, "pages": []}, CFG)
    assert c.workers.method != "llm_search" and "branches_stated" not in c.score_parts
    assert enrich.as_count(12) == 12 and enrich.as_count(0) is None and enrich.as_count("12") is None


# --- second review round (7 Dec) ---

def test_ownership_source_matches_after_normalising():
    ev = [{"url": "https://testfix.example/", "text": "family-owned since 1998", "kind": "fetched_page"}]
    for cited in ("https://testfix.example", "http://www.testfix.example/", "testfix.example"):
        c = company()
        enrich.apply(c, {"facts": {"ownership": "owner_operated", "ownership_source": cited}, "evidence": ev, "pages": []}, CFG)
        assert c.score_parts["ownership"] == "owner_operated", cited
    assert enrich.norm_url("https://WWW.TestFix.example/about/?utm=1#x") == "testfix.example/about"
    assert enrich.norm_url(None) == "" and enrich.norm_url(["x"]) == ""


def test_page_urls_are_in_website_text(tmp_path, monkeypatch):
    monkeypatch.setattr(enrich, "LLM", FakeLLM)
    monkeypatch.setattr(enrich, "Searcher", FakeSearcher)
    monkeypatch.setattr(enrich, "fetch_site", lambda url: [{"url": "https://testfix.example/about", "text": "About us", "emails": []}])
    FakeLLM.prompts = []
    enrich.enrich_all([company()], CFG, tmp_path, log=lambda *_: None)
    assert "[page] https://testfix.example/about\nAbout us" in FakeLLM.prompts[0]


def test_stopped_run_exits_nonzero_after_saving(tmp_path, monkeypatch):
    import pytest
    from agent import output, run

    run_dir = tmp_path / "run"
    run_dir.mkdir()
    output.save_json([company()], run_dir / "discovered.json")
    monkeypatch.setattr("agent.enrich.enrich_all", lambda cs, cfg, rd: (cs, {"stopped": "SearchConfigError: Tavily 432"}))
    monkeypatch.delenv("SHEET_ID", raising=False)
    args = type("A", (), {"industry": str(Path(__file__).parent.parent / "industries" / "repair_servicing.yaml"),
                          "run": str(run_dir), "top": None, "sheet_id": None})()
    with pytest.raises(SystemExit, match="stopped early"):
        run.cmd_enrich(args)
    assert (run_dir / "final.csv").exists()


def test_operator_domains_compared_in_lowercase():
    cfg = dict(CFG, operator_domains=["Samsung.com"])
    c = company()
    c.website = Sourced("https://www.samsung.com/in/support/", "", "places_api")
    assert enrich.is_operator_site(c, cfg)


def test_brand_words_dropped_only_as_exact_runs():
    from agent.verify import company_tokens

    assert company_tokens("Sam Electronics Samsung Service Centre", "samsung.com") == ["sam", "electronics"]
    assert company_tokens("App Care Solutions", "apple.com") == ["app", "solutions"]
    assert company_tokens("Hero MotoCorp Bhatia Motors", "heromotocorp.com") == ["bhatia", "motors"]
    assert company_tokens("Blue Star Gupta Cooling", "bluestarindia.com") == ["gupta", "cooling"]
    assert company_tokens("TestFix Phone Repair") == ["testfix", "phone"]


def test_retry_after_nan_falls_back_to_backoff():
    import agent.llm as lm

    assert lm.retry_wait("nan", 1) == 8 and lm.retry_wait("inf", 0) == 4


def test_tavily_400_fails_only_that_query(monkeypatch):
    import pytest
    import agent.search as sm

    class R:
        status_code, text = 400, "query too long"

        def raise_for_status(self):
            raise RuntimeError("HTTP 400")

    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test")
    monkeypatch.setattr(sm.requests, "post", lambda *a, **k: R())
    s = sm.Searcher(sleep=lambda x: None)
    with pytest.raises(sm.SearchFailed):
        s.search("q")
    assert sm.Searcher(retries=0, sleep=lambda x: None).retries == 1


# --- live-run fix (7 Dec): blended search snippets ---

def test_blended_snippet_is_not_credited_to_its_url(tmp_path, monkeypatch):
    blended = ("Arjun Testwala - Founder @ TestFix | LinkedIn" "TestFix - Company Profile, Team & Competitors - Tracxn"
               " ... The founders of TestFix are Arjun Testwala and Meera Otherperson.")
    results = [
        {"url": "https://www.linkedin.com/in/arjun-testwala", "title": "Arjun Testwala - Founder @ TestFix | LinkedIn", "snippet": blended},
        {"url": "https://tracxn.example/testfix", "title": "TestFix - Company Profile, Team & Competitors - Tracxn",
         "snippet": "The founders of TestFix are Arjun Testwala and Meera Otherperson."},
    ]
    cleaned = enrich.clean_results(results)
    assert cleaned[0]["snippet"] == "" and cleaned[1]["snippet"]          # own snippet kept, blended dropped
    assert enrich.clean_results([{"url": "u", "title": "t", "snippet": "x" * 700}])[0]["snippet"] == ""
    answer = '{"people": [{"name": "Meera Otherperson", "title": "Co-Founder"}], "still_operating": true}'
    done, _ = run_offline(tmp_path, monkeypatch, answer, results)
    # Meera appears only on tracxn once the blended LinkedIn snippet is dropped: one source, not verified
    assert done[0].status != "verified" and "linkedin" not in done[0].status_reason


def test_blended_title_is_cut_back_to_its_own_part():
    results = [
        {"url": "https://www.linkedin.com/in/arjun-testwala",
         "title": "Arjun Testwala - Founder @ TestFix | LinkedInTestFix - Company Profile & Team - TracxnMeera Otherperson - Cofounder",
         "snippet": ""},
        {"url": "https://tracxn.example/testfix", "title": "TestFix - Company Profile & Team - Tracxn", "snippet": "ok"},
    ]
    cleaned = enrich.clean_results(results)
    assert cleaned[0]["title"] == "Arjun Testwala - Founder @ TestFix | LinkedIn"
    assert cleaned[1]["title"] == "TestFix - Company Profile & Team - Tracxn" and cleaned[1]["snippet"] == "ok"
