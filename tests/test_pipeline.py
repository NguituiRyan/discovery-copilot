"""End-to-end tests with a deterministic mock model (no network, no key).

The mock deliberately misbehaves (invents a quote, cites an id that does not
exist, claims 'supported' with no evidence, writes a leading question) so the
tests prove that the code-side safeguards catch it.
"""
import json
import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

os.environ["LLM_PROVIDER"] = "mock"

from app import main, pipeline  # noqa: E402

SAMPLE = json.loads((Path(__file__).parent.parent / "samples" / "greenhouse-interviews.json").read_text())


def mock_model(task: str, user: str) -> dict:
    data = json.loads(user.split(pipeline.INPUT_MARKER, 1)[1])
    if task == "extract":
        answers = [l[2:].strip() for l in data["notes"].splitlines() if l.startswith("A:")]
        facts = [a for a in answers if re.search(r"\d", a)]
        return {
            "segment": "greenhouse farmer",
            "summary": answers[0][:120] if answers else "",
            "pains": [{"pain": f"pain {i}", "quote": q, "intensity": "high"} for i, q in enumerate(facts[:3])]
                     + [{"pain": "invented", "quote": "I would happily pay 10,000 shillings a month for sensors", "intensity": "high"}],
            "workarounds": [{"what": "manual checks", "quote": answers[-1]}] if answers else [],
            "money_signals": [],
            "compliments_or_hypotheticals": [{"quote": "Yes, that would be very nice", "note": "compliment"}],
        }
    if task == "synthesize":
        ids = [e["id"] for e in data["evidence"]]
        return {"themes": [
            {"title": "Disease losses are large", "description": "d", "evidence_ids": ids[:6] + ["E999"],
             "counter_evidence_ids": ids[6:7], "alternative_explanation": "alt", "question_for_founder": "q"},
            {"title": "Only one voice", "description": "d", "evidence_ids": ids[-1:]},
            {"title": "Ghost theme", "description": "no real evidence", "evidence_ids": ["E404"]},
        ]}
    if task == "assumptions":
        first = data["themes"][0]["evidence"][0]["id"]
        return {"results": [
            {"assumption_index": 0, "verdict": "supported", "supporting_ids": [first], "reasoning": "r"},
            {"assumption_index": 1, "verdict": "supported", "supporting_ids": [], "reasoning": "claims support with nothing"},
            {"assumption_index": 2, "verdict": "contradicted", "supporting_ids": [first], "contradicting_ids": [first + "x"]},
        ]}
    if task == "next_round":
        return {"questions": [
            {"assumption_index": 2, "question": "Would you pay 500 shillings a month for alerts?", "listen_for": "x"},
            {"assumption_index": 2, "question": "What did you spend on fungicide last month?", "listen_for": "real spend"},
        ]}
    raise AssertionError(task)


@pytest.fixture()
def client():
    main._mock_factory = lambda: mock_model
    yield TestClient(main.app)
    main._mock_factory = None


def interviews():
    return [{"id": f"I{i+1}", "label": iv["label"], "text": iv["text"]} for i, iv in enumerate(SAMPLE["interviews"])]


def test_verify_quote():
    src = "I lost almost 40 crates, that's about 60,000 shillings."
    assert pipeline.verify_quote("I lost almost 40 crates, that's about 60,000 shillings", src)
    assert pipeline.verify_quote("i lost almost 40 crates thats about 60,000 shillings", src)
    assert not pipeline.verify_quote("I lost 400 crates and my farm", src)
    assert not pipeline.verify_quote("short", src)


def test_leading_questions():
    found = pipeline.find_leading_questions(SAMPLE["interviews"][0]["text"])
    assert any("Wouldn't it be great" in f["question"] for f in found)
    assert pipeline.is_leading("How much would you pay for our app monthly?")
    assert not pipeline.is_leading("What did you spend on fungicide last month?")


def test_evidence_integrity_and_memo():
    notes = ("  - Founder: Did you lose 80 crates last season?\nA: No, I lost a few.\n"
             "Q: Wouldn't it be great to get an alert?\nA: Yes, that would be very nice.\n"
             "Q: What else?\nA: Sounds great.\nA: I would definitely buy that.\n"
             "A: We spent 40,000 shillings on a sensor last year.")
    quotes = ["Did you lose 80 crates last season?", "Yes, that would be very nice.",
              "Sounds great.", "I would definitely buy that", "We spent 40,000 shillings on a sensor last year"]

    class Model:
        def chat_json(self, *args, **kwargs):
            return {"pains": [{"pain": "claim", "quote": q} for q in quotes]}

    ex = pipeline.extract_interview(Model(), {"id": "I1", "text": notes})
    assert ex["rejected_quotes"][0]["reason"] == "quote is from the interviewer, not the customer"
    assert {w["quote"]: w["note"] for w in ex["weak_evidence"]} == {
        quotes[1]: "answer to a leading question", quotes[2]: "compliment", quotes[3]: "hypothetical"}
    assert [e["quote"] for e in ex["evidence"]] == [quotes[4]]
    evidence = pipeline.number_evidence([ex])
    memo = pipeline.build_memo({"evidence": evidence, "total_interviews": 1,
        "themes": [{"title": "Spend", "strength": "weak", "interviews": ["I1"],
                    "decision": "accept", "evidence_ids": ["E1"]}]})
    assert quotes[4] in memo
    assert all(q not in memo for q in quotes[:4])


@pytest.mark.parametrize("prefix", ["Q:", "q.", "Q1:", "Interviewer:", "Interviewer 1:", "Int:", "Researcher:", "Me:", "Founder:", "I asked"])
def test_interviewer_prefixes(prefix):
    customer, leading, interviewer = pipeline.interviewee_passages(
        f"  * {prefix} Would you buy a sensor?\nA: Yes, certainly.\nMore detail.\nQ: What happened?\nA: We spent money.")
    assert len(interviewer) == 2
    assert len(customer) == 2
    assert leading == ["A: Yes, certainly.\nMore detail."]


def test_full_flow(client):
    r = client.post("/api/analyze", json={"product": SAMPLE["product"], "interviews": interviews()})
    assert r.status_code == 200, r.text
    data = r.json()
    # invented quote removed from evidence in every interview
    for ex in data["extractions"]:
        assert all("10,000 shillings a month" not in e["quote"] for e in ex["evidence"])
        assert any("10,000 shillings a month" in e["quote"] for e in ex["rejected_quotes"])
    # leading questions flagged
    assert sum(len(x["leading_questions"]) for x in data["extractions"]) >= 3
    # bad ids dropped, ghost theme dropped, strength computed by code
    themes = data["themes"]
    assert [t["title"] for t in themes] == ["Disease losses are large", "Only one voice"]
    assert "E999" not in themes[0]["evidence_ids"]
    assert themes[1]["strength"] == "weak"

    # checkpoint 1 is enforced: nothing accepted -> refused
    r = client.post("/api/assumptions", json={"assumptions": SAMPLE["assumptions"], "themes": themes, "evidence": data["evidence"]})
    assert r.status_code == 400

    themes[0]["decision"] = "accept"
    themes[1]["decision"] = "reject"
    r = client.post("/api/assumptions", json={"assumptions": SAMPLE["assumptions"], "themes": themes, "evidence": data["evidence"]})
    assert r.status_code == 200, r.text
    res = r.json()["assumptions"]
    assert len(res) == 4
    assert res[0]["verdict"] == "supported"
    assert res[1]["verdict"] == "untested"   # claimed support with no evidence
    assert res[2]["verdict"] == "supported"  # 'contradicted' but only a supporting id was valid
    assert res[3]["verdict"] == "untested"   # model said nothing

    for a, d in zip(res, ["keep", "test_next", "test_next", "drop"]):
        a["decision"], a["reason"] = d, "because"
    r = client.post("/api/next", json={"assumptions": [{"assumption_index": 2, "assumption": res[2]["assumption"]}]})
    qs = r.json()["questions"]
    assert [q["leading"] for q in qs] == [True, False]

    state = {"product": SAMPLE["product"], "total_interviews": 5, "evidence": data["evidence"],
             "themes": themes, "assumptions": res, "questions": qs, "extractions": data["extractions"]}
    memo = client.post("/api/memo", json={"state": state}).text
    assert "Disease losses are large" in memo
    assert "Only one voice" in memo and "rejected" in memo
    assert "Would you pay 500" not in memo
    assert "What did you spend on fungicide last month?" in memo
    assert "founder decided to drop" in memo


def test_missing_key_gives_clear_error(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    c = TestClient(main.app)
    r = c.post("/api/analyze", json={"interviews": interviews()[:1]})
    assert r.status_code == 502 and "LLM_API_KEY" in r.json()["detail"]


def test_parse_json_tolerates_fences():
    from app.llm import parse_json
    assert parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json('Here you go: {"a": 2} hope it helps') == {"a": 2}


def test_same_quote_counted_once_across_kinds():
    from app.pipeline import canonical_ids, dedupe_ids
    ev = [
        {"eid": "E1", "interview_id": "I1", "quote": "I lost almost 40 crates, that's about 60,000 shillings."},
        {"eid": "E2", "interview_id": "I1", "quote": "I spent around 4,500 on chemicals that week alone."},
        {"eid": "E3", "interview_id": "I1", "quote": "I lost almost 40 crates, thats about 60,000 shillings"},
        {"eid": "E4", "interview_id": "I2", "quote": "I lost almost 40 crates, that's about 60,000 shillings."},
    ]
    canon = canonical_ids(ev)
    assert dedupe_ids(["E1", "E3", "E2", "E4", "E9"], canon) == ["E1", "E2", "E4"]


def test_named_interviewer_is_found_by_their_questions():
    notes = ("Ryan: Wouldn't it be great to get an alert on your phone?\n"
             "Wanjiru: Yes, that would be amazing, I am always in town at the shop during the day.\n"
             "Ryan: When did you last lose a crop?\n"
             "Wanjiru: In March. I lost 40 crates to blight.\n"
             "Ryan (founder): What did that cost you?\n"
             "Wanjiru: About 60,000 shillings, plus the fungicide I bought afterwards.")
    customer, leading, interviewer = pipeline.interviewee_passages(notes)
    assert len(interviewer) == 3 and all(line.startswith("Ryan") for line in interviewer)
    assert all(not p.startswith("Ryan") for p in customer)
    assert leading == ["Wanjiru: Yes, that would be amazing, I am always in town at the shop during the day."]
    # the founder's own words can no longer be verified as customer evidence
    assert not pipeline.verify_quote("Wouldn't it be great to get an alert on your phone?", "\n".join(customer))


def test_unclear_speakers_change_nothing():
    notes = "Mary: We lost the crop.\nJohn: It was bad.\nMary: The officer never came.\nJohn: We paid 3,000."
    customer, _, interviewer = pipeline.interviewee_passages(notes)
    assert interviewer == [] and len(customer) == 1


def test_app_client_uses_configured_backups(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("LLM_FALLBACKS", "openrouter:z-ai/glm-5.3:free,openrouter:google/gemma-4-31b-it:free")
    client = main.make_client()
    assert [f.model for f in client.fallbacks] == ["z-ai/glm-5.3:free", "google/gemma-4-31b-it:free"]


def test_named_interviewer_found_in_mixed_labels():
    notes = ("Q: Tell me about last season.\n"
             "Wanjiru: It was hard, blight came again in April and took most of the crop.\n"
             "Ryan: Wouldn't it be great to get an alert?\n"
             "Wanjiru: Maybe, if it is cheap and works without internet in the greenhouse.\n"
             "Ryan: What did you spend on fungicide?\n"
             "Wanjiru: About 4,500 shillings on Ridomil that week, and more the week after.")
    customer, leading, interviewer = pipeline.interviewee_passages(notes)
    assert len(interviewer) == 3 and not any(p.startswith("Ryan") for p in customer)
    assert leading == ["Wanjiru: Maybe, if it is cheap and works without internet in the greenhouse."]


def test_questioning_customer_is_not_taken_for_the_interviewer():
    notes = ("Ryan: Tell me about the last time you lost a crop?\n"
             "Wanjiru: In March. Why do these things always happen in the rain?\n"
             "Notes: she looked tired.\n"
             "Wanjiru: I lost 40 crates. Can you believe it?\n"
             "Notes: shows the receipt.\n"
             "Wanjiru: My worker told me on a Monday.\n"
             "Wanjiru: That cost about 60,000 shillings.")
    customer, _, interviewer = pipeline.interviewee_passages(notes)
    assert interviewer == []
    assert pipeline.verify_quote("I lost 40 crates.", "\n".join(customer))


def test_customer_who_replies_to_q_lines_keeps_their_evidence():
    notes = ("Q: What happened last season?\n"
             "Wanjiru: Blight again. Why does it always come in the rain?\n"
             "Notes: she showed the receipt.\n"
             "Q: What did you do?\n"
             "Wanjiru: I sprayed. What else can you do?\n"
             "Notes: agrovet bill on the table.\n"
             "Q: What did it cost?\n"
             "Wanjiru: I spent around 4,500 on chemicals that week alone.")
    customer, _, interviewer = pipeline.interviewee_passages(notes)
    assert len(interviewer) == 3
    assert pipeline.verify_quote("I spent around 4,500 on chemicals that week alone.", "\n".join(customer))


def test_rhetorical_customer_with_few_interviewer_questions_keeps_evidence():
    notes = ("Ryan: Tell me about last season.\n"
             "Wanjiru: Blight again. Why does it always come when I am away?\n"
             "Ryan: Go on.\n"
             "Wanjiru: I lost 40 crates. Who can afford that?\n"
             "Wanjiru: My worker only noticed on Monday.")
    customer, _, interviewer = pipeline.interviewee_passages(notes)
    assert interviewer == []
    assert pipeline.verify_quote("I lost 40 crates.", "\n".join(customer))


def test_speaker_labels_from_transcription_tools():
    notes = ("Speaker 1: How often do you visit the greenhouse?\n"
             "Speaker 2: Two or three times a week, because I also run a shop in town and it is far.\n"
             "Speaker 1: What happened the last time you lost a crop?\n"
             "Speaker 2: Late blight in March, I lost almost 40 crates, about 60,000 shillings.")
    customer, _, interviewer = pipeline.interviewee_passages(notes)
    assert len(interviewer) == 2 and all(line.startswith("Speaker 1") for line in interviewer)


def test_local_runs_never_fall_back_to_the_cloud(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("LLM_FALLBACKS", "openrouter:z-ai/glm-5.3:free,ollama:qwen3:8b")
    assert [f.provider for f in main.make_client().fallbacks] == ["ollama"]


def test_interviewer_guess_is_shown_not_silent():
    from app.llm import LLMClient, LLMConfig
    notes = ("Speaker 1: How often do you visit the greenhouse?\n"
             "Speaker 2: Two or three times a week, because I also run a shop in town and it is far.\n"
             "Speaker 1: What happened the last time you lost a crop?\n"
             "Speaker 2: Late blight in March, I lost almost 40 crates, about 60,000 shillings.")
    llm = LLMClient(LLMConfig(provider="mock", base_url="", model="mock", api_key=""),
                    mock=lambda task, user: {"pains": [], "workarounds": [], "money_signals": []})
    result = pipeline.extract_interview(llm, {"id": "I1", "text": notes})
    assert result["interviewer_guess"] == "Speaker 1"
    plain = pipeline.extract_interview(llm, {"id": "I2", "text": "Q: Why?\nA: Because it rains a lot here."})
    assert plain["interviewer_guess"] is None


def test_rate_limit_moves_to_the_next_model_without_waiting(monkeypatch):
    import httpx, time as _time
    from app.llm import LLMClient, LLMConfig
    primary = LLMConfig(provider="openrouter", base_url="https://x", model="busy:free", api_key="k")
    backup = LLMConfig(provider="openrouter", base_url="https://x", model="spare:free", api_key="k")
    calls = []

    def fake_post(self, cfg, messages, temperature):
        calls.append(cfg.model)
        if cfg.model == "busy:free":
            request = httpx.Request("POST", "https://x")
            raise httpx.HTTPStatusError("429", request=request, response=httpx.Response(429, request=request))
        return {"choices": [{"message": {"content": '{"ok": true}'}}], "usage": {"total_tokens": 5}}

    monkeypatch.setattr(LLMClient, "_post", fake_post)
    monkeypatch.setattr(_time, "sleep", lambda s: (_ for _ in ()).throw(AssertionError("should not wait")))
    client = LLMClient(primary, fallbacks=[backup])
    assert client.chat_json("s", "u") == {"ok": True}
    assert calls == ["busy:free", "spare:free"]
