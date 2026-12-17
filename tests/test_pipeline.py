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
