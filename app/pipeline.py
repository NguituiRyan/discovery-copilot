"""The Discovery Copilot workflow.

Founders talk to customers, then lose hours turning messy interview notes
into decisions. This pipeline does the slow parts (pulling out evidence,
grouping it, matching it to the founder's assumptions) and leaves every
judgment to the founder.

Steps (the model is used in 1, 3, 4 and 5; everything else is plain code):
  1. extract      per interview: pains, workarounds, money signals, each with a verbatim quote
  2. verify       code checks that every quote really appears in the notes (drops invented quotes)
                  and flags leading interview questions (Mom Test rules)
  3. synthesize   groups evidence into themes, with counter-evidence and another explanation
     -- HUMAN CHECKPOINT 1: the founder accepts, edits or rejects each theme --
  4. assumptions  tests the founder's assumptions against the accepted themes only
     -- HUMAN CHECKPOINT 2: the founder decides keep / revise / drop / test next, with a reason --
  5. next_round   writes non-leading questions for the next interviews
  6. memo         assembled by code from the founder's own decisions (no model call)
"""
from __future__ import annotations

import difflib
import json
import re
from typing import Any

from .llm import LLMClient

INPUT_MARKER = "INPUT_JSON:\n"


def _payload(instructions: str, data: Any) -> str:
    return f"{instructions}\n\n{INPUT_MARKER}{json.dumps(data, ensure_ascii=False)}"


# ---------------------------------------------------------------------------
# Deterministic checks
# ---------------------------------------------------------------------------

def _norm(text: str) -> str:
    text = text.lower().replace("\u2019", "'").replace("\u201c", '"').replace("\u201d", '"')
    text = re.sub(r"[^\w\s']", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def verify_quote(quote: str, source: str, threshold: float = 0.9) -> bool:
    """True if the quote appears in the source, allowing small punctuation/case differences."""
    q, s = _norm(quote), _norm(source)
    if not q or len(q) < 8:
        return False
    if q in s:
        return True
    # Fuzzy match over windows of the same length (handles a dropped word or typo).
    words_q, words_s = q.split(), s.split()
    n = len(words_q)
    best = 0.0
    for i in range(0, max(1, len(words_s) - n + 1)):
        window = " ".join(words_s[i:i + n])
        best = max(best, difflib.SequenceMatcher(None, q, window).ratio())
        if best >= threshold:
            return True
    return False


# Patterns from Rob Fitzpatrick's "The Mom Test": questions that invite
# compliments, hypotheticals or a yes, instead of facts about past behaviour.
LEADING_PATTERNS = [
    (r"\bwould you (ever )?(use|buy|pay|try|like|want)\b", "Asks about a hypothetical future, which people overpromise on."),
    (r"\bhow much would you pay\b", "Price hypotheticals are unreliable; ask what they pay today."),
    (r"\b(don't|do not|wouldn't|isn't|aren't) you (think|agree|find)\b", "Suggests the answer you want."),
    (r"\bdo you (like|love) (the|our|my|this)\b", "Fishes for a compliment about your idea."),
    (r"\b(wouldn't|would|won't|will) (it|this|that) be (useful|helpful|great|good|nice|cool)\b", "Fishes for a compliment about your idea."),
    (r"\b(is|isn't) (it|this|that) (useful|helpful|great|good|nice|cool)\b", "Fishes for a compliment about your idea."),
    (r"\bwhat do you think (of|about) (my|our|the) (idea|app|product|solution)\b", "Asks for an opinion on your idea, not about their life."),
    (r"\bif (we|i) (built|made|offered)\b", "Pitches the solution inside the question."),
]


def find_leading_questions(text: str) -> list[dict]:
    """Return interviewer questions that break Mom Test rules."""
    found = []
    for raw in re.split(r"(?<=[?])\s+|\n", text):
        line = raw.strip()
        if "?" not in line:
            continue
        lower = line.lower()
        for pattern, why in LEADING_PATTERNS:
            if re.search(pattern, lower):
                found.append({"question": line[:240], "why": why})
                break
    return found


def is_leading(question: str) -> bool:
    return bool(find_leading_questions(question if question.endswith("?") else question + "?"))


# Explicit interviewer prefixes, with optional note-taking bullets.
INTERVIEWER_LINE = re.compile(
    r"^\s*(?:[-*•‣▪]+\s*)?(?:q\s*\d*\s*[:.]|i\s+asked\b|"
    r"(?:interviewer|int|researcher|moderator|host|founder|me|us|we)\s*\d*\s*:)", re.I)
# "Ryan: ...", "Wanjiru (farmer): ...": a speaker label of up to three words before a colon.
SPEAKER_LINE = re.compile(r"^\s*(?:[-*•‣▪]+\s*)?([A-Za-z][\w'’.]*(?:[ ][A-Za-z0-9][\w'’.]*){0,2})\s*(?:\([^)]{0,40}\))?\s*:\s*\S")


def questioning_speaker(lines: list[str]) -> str | None:
    """In notes labelled by speaker name, return the label of the one who clearly asks the questions.

    Founders and transcription tools often write "Ryan: ..." or "Speaker 1: ..." instead of "Q: ...".
    Lines with an interviewer label are left out of the count, and whoever replies straight after one
    is a customer and can never be picked. A speaker is only picked on clear evidence: at least two
    lines ending in a question mark, half or more of their lines ending in one, a higher share than
    every other speaker, and shorter lines on average than everyone else (customers give the long
    answers). Otherwise nothing changes, and the notes box asks founders to label their lines Q:.
    """
    stats: dict[str, list[int]] = {}  # label -> [lines, lines ending in "?", characters]
    answerers: set[str] = set()
    after_question = False
    for line in lines:
        if not line.strip():
            continue
        if INTERVIEWER_LINE.match(line):
            after_question = True
            continue
        match = SPEAKER_LINE.match(line)
        if match:
            label = match.group(1).lower()
            if after_question:
                answerers.add(label)
            counts = stats.setdefault(label, [0, 0, 0])
            counts[0] += 1
            counts[1] += line.rstrip().endswith("?")
            counts[2] += len(line[match.end(1):].strip(" :()"))
        after_question = False
    if len(stats) < 2:
        return None
    ranked = sorted(((q / n, label) for label, (n, q, _) in stats.items()), reverse=True)
    candidates = [label for _, label in ranked if label not in answerers]
    if not candidates:
        return None
    label = candidates[0]
    n, questions, chars = stats[label]
    share = questions / n
    others = [v for k, v in stats.items() if k != label]
    other_share = max(q / k_n for k_n, q, _ in others)
    other_avg = sum(c for _, _, c in others) / sum(k_n for k_n, _, _ in others)
    if questions >= 2 and share >= 0.5 and share > other_share and chars / n < other_avg:
        return label
    return None


def is_interviewer_line(line: str, asker: str | None) -> bool:
    if INTERVIEWER_LINE.match(line):
        return True
    match = SPEAKER_LINE.match(line) if asker else None
    return bool(match and match.group(1).lower() == asker)


def interviewee_passages(text: str) -> tuple[list[str], list[str], list[str]]:
    """Split customer turns, leading-question answers, and interviewer lines."""
    customer, leading_answers, interviewer = [], [], []
    answer: list[str] = []
    leading = False

    def finish() -> None:
        if answer:
            passage = "\n".join(answer)
            customer.append(passage)
            if leading:
                leading_answers.append(passage)
            answer.clear()

    lines = text.splitlines()
    asker = questioning_speaker(lines)
    for line in lines:
        if is_interviewer_line(line, asker):
            finish()
            interviewer.append(line)
            leading = bool(find_leading_questions(line))
        elif line.strip():
            answer.append(line)
    finish()
    return customer, leading_answers, interviewer


# Deliberately explicit phrase patterns for praise and future purchase intent;
# statements of past spending or behaviour alone do not match these patterns.
WEAK_QUOTE_PATTERNS = (
    ("hypothetical", re.compile(r"\b(?:i\s+would\s+(?:definitely\s+)?(?:buy|pay)|i'd\s+(?:definitely\s+)?(?:buy|pay)|would\s+definitely\s+(?:use|buy)|if\s+it\s+existed\s*,?\s*i(?:'d|\s+would))\b", re.I)),
    ("compliment", re.compile(r"\b(?:that\s+would\s+be\s+(?:very\s+)?(?:nice|great|cool|helpful)|love\s+it|sounds\s+great|i\s+like\s+it)\b", re.I)),
)


def weak_quote_reason(quote: str) -> str | None:
    quote = quote.replace("\u2019", "'")
    return next((reason for reason, pattern in WEAK_QUOTE_PATTERNS if pattern.search(quote)), None)


def strength_label(n_interviews: int, total: int) -> str:
    if total == 0:
        return "weak"
    if n_interviews >= 3 and n_interviews / total >= 0.5:
        return "strong"
    if n_interviews >= 2:
        return "moderate"
    return "weak"


# ---------------------------------------------------------------------------
# Step 1 + 2: extract and verify
# ---------------------------------------------------------------------------

EXTRACT_SYSTEM = (
    "You help a startup founder read customer interview notes. You extract FACTS about the "
    "interviewee's past and present behaviour, never opinions about the founder's idea. "
    "Every item MUST include a quote copied word for word from the notes. If you cannot find "
    "a word-for-word quote, leave the item out. Do not invent anything."
)

EXTRACT_INSTRUCTIONS = """Read the interview notes in INPUT_JSON and return JSON with this shape:
{
  "segment": "who this person is, in under 12 words",
  "summary": "two sentences on what they told us about their situation",
  "pains": [{"pain": "short label", "quote": "verbatim quote", "intensity": "low|medium|high"}],
  "workarounds": [{"what": "what they do today instead", "quote": "verbatim quote"}],
  "money_signals": [{"signal": "money or time they already spend on this problem", "quote": "verbatim quote"}],
  "compliments_or_hypotheticals": [{"quote": "verbatim quote", "note": "why this is weak evidence"}]
}
Rules: at most 6 pains, 4 workarounds, 4 money signals. Intensity is high only if they described cost, lost money, lost time or repeated effort. Put praise for the idea and 'I would buy it' statements in compliments_or_hypotheticals, NOT in pains or money_signals."""


def extract_interview(llm: LLMClient, interview: dict) -> dict:
    text = interview["text"]
    raw = llm.chat_json(
        EXTRACT_SYSTEM,
        _payload(EXTRACT_INSTRUCTIONS, {"interview_id": interview["id"], "notes": text}),
        task="extract",
    )
    result = {
        "id": interview["id"],
        "label": interview.get("label") or interview["id"],
        "segment": str(raw.get("segment", ""))[:120],
        "summary": str(raw.get("summary", ""))[:600],
        "evidence": [],
        "rejected_quotes": [],
        "weak_evidence": [],
        "leading_questions": find_leading_questions(text),
        "interviewer_guess": None,
    }
    lines = text.splitlines()
    asker = questioning_speaker(lines)
    if asker:  # say so on screen, so a wrong guess never silently drops a customer's words
        result["interviewer_guess"] = next(
            m.group(1) for m in map(SPEAKER_LINE.match, lines) if m and m.group(1).lower() == asker)
    customer, leading_answers, interviewer = interviewee_passages(text)
    def matches(quote: str, passages: list[str]) -> bool:
        return any(verify_quote(quote, passage) for passage in passages)

    kinds = (("pains", "pain", "pain"), ("workarounds", "workaround", "what"), ("money_signals", "money", "signal"))
    for key, kind, label_field in kinds:
        for item in raw.get(key) or []:
            if not isinstance(item, dict):
                continue
            quote = str(item.get("quote", "")).strip().strip('"')
            label = str(item.get(label_field, "")).strip()
            if not label:
                continue
            entry = {"kind": kind, "label": label[:120], "quote": quote[:400],
                     "intensity": item.get("intensity", "medium") if kind == "pain" else None}
            if not matches(quote, customer):
                if matches(quote, interviewer):
                    entry["reason"] = "quote is from the interviewer, not the customer"
                result["rejected_quotes"].append(entry)
            else:
                reason = ("answer to a leading question" if matches(quote, leading_answers)
                          else weak_quote_reason(quote))
                if reason:
                    result["weak_evidence"].append({"quote": entry["quote"], "note": reason})
                else:
                    result["evidence"].append(entry)
    for item in raw.get("compliments_or_hypotheticals") or []:
        if not isinstance(item, dict):
            continue
        quote = str(item.get("quote", "")).strip().strip('"')
        if matches(quote, customer):
            note = ("answer to a leading question" if matches(quote, leading_answers)
                    else weak_quote_reason(quote) or str(item.get("note", ""))[:200])
            result["weak_evidence"].append({"quote": quote[:400], "note": note})
        else:
            entry = {"label": "Weak evidence", "quote": quote[:400]}
            if matches(quote, interviewer):
                entry["reason"] = "quote is from the interviewer, not the customer"
            result["rejected_quotes"].append(entry)
    return result


def number_evidence(extractions: list[dict]) -> list[dict]:
    """Give every verified evidence item a stable id like E3 and record its interview."""
    items, n = [], 0
    for ex in extractions:
        for ev in ex["evidence"]:
            n += 1
            ev["eid"] = f"E{n}"
            ev["interview_id"] = ex["id"]
            ev["interview_label"] = ex["label"]
            items.append(ev)
    return items


# ---------------------------------------------------------------------------
# Step 3: synthesize themes
# ---------------------------------------------------------------------------

SYNTH_SYSTEM = (
    "You group customer-interview evidence into themes for a founder. You are careful and "
    "sceptical: you cite evidence ids, you look for evidence that cuts against each theme, and "
    "you offer another explanation the founder should consider. Never cite an id that is not in the input."
)

SYNTH_INSTRUCTIONS = """INPUT_JSON has "evidence": a list of items with ids (E1, E2, ...) from different interviews.
Return JSON:
{
  "themes": [
    {"title": "short theme name",
     "description": "one sentence, in plain words",
     "evidence_ids": ["E1", "E4"],
     "counter_evidence_ids": ["E7"],
     "alternative_explanation": "one sentence: another way to read this evidence",
     "question_for_founder": "one sharp question the founder should answer before trusting this theme"}
  ]
}
Make 3 to 7 themes. A theme may rest on a single item, it will be marked weak. Do not merge unrelated pains."""


def canonical_ids(evidence: list[dict]) -> dict:
    """Map every evidence id to the first id with the same quote from the same interview.

    One sentence can be both a pain and a money signal; it is still one piece of
    evidence, so themes, verdicts and the memo must never list it twice.
    """
    first: dict = {}
    return {e["eid"]: first.setdefault((e.get("interview_id"), _norm(e.get("quote", "")).replace("'", "")), e["eid"])
            for e in evidence}


def dedupe_ids(ids, canon: dict) -> list:
    return list(dict.fromkeys(canon[x] for x in (ids or []) if x in canon))


def synthesize(llm: LLMClient, extractions: list[dict]) -> dict:
    evidence = number_evidence(extractions)
    total = len(extractions)
    if not evidence:
        return {"themes": [], "evidence": [], "total_interviews": total}
    compact = [{"id": e["eid"], "interview": e["interview_id"], "kind": e["kind"],
                "label": e["label"], "quote": e["quote"]} for e in evidence]
    raw = llm.chat_json(SYNTH_SYSTEM, _payload(SYNTH_INSTRUCTIONS, {"evidence": compact}), task="synthesize")
    by_id = {e["eid"]: e for e in evidence}
    canon = canonical_ids(evidence)
    themes = []
    for i, t in enumerate(raw.get("themes") or [], start=1):
        if not isinstance(t, dict) or not t.get("title"):
            continue
        ids = dedupe_ids(t.get("evidence_ids"), canon)
        counter = [x for x in dedupe_ids(t.get("counter_evidence_ids"), canon) if x not in ids]
        if not ids:
            continue  # a theme with no real evidence is dropped, not shown
        interviews = sorted({by_id[x]["interview_id"] for x in ids})
        themes.append({
            "tid": f"T{i}",
            "title": str(t["title"])[:100],
            "description": str(t.get("description", ""))[:300],
            "evidence_ids": ids,
            "counter_evidence_ids": counter,
            "interviews": interviews,
            "strength": strength_label(len(interviews), total),  # computed by code, not the model
            "alternative_explanation": str(t.get("alternative_explanation", ""))[:300],
            "question_for_founder": str(t.get("question_for_founder", ""))[:300],
        })
    return {"themes": themes, "evidence": evidence, "total_interviews": total}


# ---------------------------------------------------------------------------
# Step 4: test the founder's assumptions against ACCEPTED themes only
# ---------------------------------------------------------------------------

ASSUME_SYSTEM = (
    "You test a founder's assumptions against customer evidence. You only use the evidence given. "
    "If the evidence does not speak to an assumption, say it is untested. Be direct when the "
    "evidence contradicts the founder."
)

ASSUME_INSTRUCTIONS = """INPUT_JSON has "assumptions" (the founder's beliefs) and "themes" the founder accepted, each with evidence.
Return JSON:
{
  "results": [
    {"assumption_index": 0,
     "verdict": "supported|contradicted|mixed|untested",
     "supporting_ids": ["E2"],
     "contradicting_ids": ["E5"],
     "reasoning": "two sentences max, citing ids",
     "what_would_change_my_mind": "the one fact that would flip this verdict"}
  ]
}
One result per assumption, in order."""


def test_assumptions(llm: LLMClient, assumptions: list[str], accepted_themes: list[dict],
                     evidence: list[dict]) -> list[dict]:
    by_id = {e["eid"]: e for e in evidence}
    canon = canonical_ids(evidence)
    theme_payload = [{
        "title": t["title"], "description": t.get("description", ""),
        "evidence": [{"id": x, "quote": by_id[x]["quote"], "interview": by_id[x]["interview_id"]}
                     for x in dedupe_ids(t.get("evidence_ids", []) + t.get("counter_evidence_ids", []), canon)],
    } for t in accepted_themes]
    raw = llm.chat_json(ASSUME_SYSTEM,
                        _payload(ASSUME_INSTRUCTIONS, {"assumptions": assumptions, "themes": theme_payload}),
                        task="assumptions")
    allowed = {e["id"] for t in theme_payload for e in t["evidence"]}
    results = []
    raw_by_idx = {}
    for r in raw.get("results") or []:
        if isinstance(r, dict) and isinstance(r.get("assumption_index"), int):
            raw_by_idx.setdefault(r["assumption_index"], r)
    for i, text in enumerate(assumptions):
        r = raw_by_idx.get(i, {})
        sup = [x for x in dedupe_ids(r.get("supporting_ids"), canon) if x in allowed]
        con = [x for x in dedupe_ids(r.get("contradicting_ids"), canon) if x in allowed and x not in sup]
        verdict = r.get("verdict", "untested")
        if verdict not in {"supported", "contradicted", "mixed", "untested"}:
            verdict = "untested"
        # Code enforces honesty: no cited evidence means the assumption is untested.
        if not sup and not con:
            verdict = "untested"
        elif sup and con and verdict in {"supported", "contradicted"}:
            verdict = "mixed"
        elif verdict == "supported" and not sup:
            verdict = "contradicted" if con else "untested"
        elif verdict == "contradicted" and not con:
            verdict = "supported" if sup else "untested"
        results.append({
            "index": i, "assumption": text, "verdict": verdict,
            "supporting_ids": sup, "contradicting_ids": con,
            "supporting_interviews": sorted({by_id[x]["interview_id"] for x in sup if x in by_id}),
            "reasoning": str(r.get("reasoning", ""))[:400] if (sup or con) else "No accepted evidence speaks to this assumption yet.",
            "what_would_change_my_mind": str(r.get("what_would_change_my_mind", ""))[:300],
        })
    return results


# ---------------------------------------------------------------------------
# Step 5: next-round questions (filtered by the Mom Test checker)
# ---------------------------------------------------------------------------

NEXT_SYSTEM = (
    "You write customer interview questions that follow The Mom Test: ask about specific past "
    "behaviour, current workarounds and what they already spend. Never pitch the idea, never ask "
    "hypotheticals like 'would you buy' or 'would you use', never ask for opinions on the idea."
)

NEXT_INSTRUCTIONS = """INPUT_JSON has assumptions the founder wants to test next, with the founder's decision and reason.
Return JSON:
{"questions": [{"assumption_index": 0, "question": "...", "listen_for": "what answer would support or kill the assumption"}]}
Two or three questions per assumption."""


def next_round(llm: LLMClient, to_test: list[dict]) -> list[dict]:
    if not to_test:
        return []
    raw = llm.chat_json(NEXT_SYSTEM, _payload(NEXT_INSTRUCTIONS, {"assumptions": to_test}), task="next_round")
    out = []
    for q in raw.get("questions") or []:
        if not isinstance(q, dict) or not q.get("question"):
            continue
        question = str(q["question"]).strip()[:300]
        out.append({
            "assumption_index": q.get("assumption_index"),
            "question": question,
            "listen_for": str(q.get("listen_for", ""))[:300],
            "leading": is_leading(question),  # flagged by code; the UI hides these by default
        })
    return out


# ---------------------------------------------------------------------------
# Step 6: memo, written by code from the founder's decisions
# ---------------------------------------------------------------------------

def build_memo(state: dict) -> str:
    """Turn the founder's own decisions into a shareable Markdown memo."""
    lines = [f"# Customer discovery memo: {state.get('product') or 'Untitled idea'}", ""]
    n = state.get("total_interviews", 0)
    lines += [f"Interviews reviewed: {n}. Every quote below appears word for word in the notes.", ""]
    ev = {e["eid"]: e for e in state.get("evidence", [])}

    lines += ["## Themes the founder accepted", ""]
    for t in state.get("themes", []):
        if t.get("decision") != "accept":
            continue
        lines.append(f"### {t['title']} ({t['strength']}, {len(t['interviews'])} of {n} interviews)")
        if t.get("founder_note"):
            lines.append(f"Founder's note: {t['founder_note']}")
        for x in t.get("evidence_ids", [])[:4]:
            if x in ev:
                lines.append(f"- \"{ev[x]['quote']}\" ({ev[x]['interview_label']})")
        lines.append("")

    rejected = [t for t in state.get("themes", []) if t.get("decision") == "reject"]
    if rejected:
        lines += ["## Themes the founder rejected", ""]
        for t in rejected:
            lines.append(f"- {t['title']}: {t.get('founder_note') or 'no reason given'}")
        lines.append("")

    lines += ["## Assumptions and the founder's decisions", ""]
    for a in state.get("assumptions", []):
        decision = a.get("decision", "undecided").replace("_", " ")
        lines.append(f"- **{a['assumption']}**: evidence says {a['verdict']}; founder decided to {decision}."
                     + (f" Reason: {a['reason']}" if a.get("reason") else ""))
    lines.append("")

    qs = [q for q in state.get("questions", []) if not q.get("leading")]
    if qs:
        lines += ["## Questions for the next round", ""]
        for q in qs:
            lines.append(f"- {q['question']}" + (f" (listen for: {q['listen_for']})" if q.get("listen_for") else ""))
        lines.append("")

    leading = sum(len(x.get("leading_questions", [])) for x in state.get("extractions", []))
    if leading:
        lines += [f"Note: {leading} interview question(s) in the notes were leading, so answers to them were treated with care.", ""]
    lines += ["_Drafted with Discovery Copilot. Themes and quotes were proposed by an AI model; every decision above was made by the founder._"]
    return "\n".join(lines)
