"""Discovery Copilot web app (FastAPI).

Stateless by design: the browser keeps the session, the server keeps nothing.
Interview notes are sent to the configured free model and never stored.
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import pipeline
from .llm import LLMClient, LLMConfig, LLMError

STATIC = Path(__file__).parent / "static"
MAX_INTERVIEWS = 12
MAX_CHARS = 20000

app = FastAPI(title="Discovery Copilot")
_mock_factory = None  # tests install a deterministic mock here


def make_client() -> LLMClient:
    cfg = LLMConfig.from_env()
    # Pass the backups explicitly: given an explicit config, LLMClient would otherwise use none.
    fallbacks = LLMConfig.fallbacks_from_env()
    if cfg.provider == "ollama":
        # Founders run locally to keep notes private: never fall back to a cloud model.
        fallbacks = [f for f in fallbacks if f.provider == "ollama"]
    return LLMClient(cfg, mock=_mock_factory() if _mock_factory else None, fallbacks=fallbacks)


class Interview(BaseModel):
    id: str = Field(max_length=20)
    label: str = Field(default="", max_length=80)
    text: str = Field(min_length=40, max_length=MAX_CHARS)


class AnalyzeIn(BaseModel):
    product: str = Field(default="", max_length=300)
    interviews: list[Interview] = Field(min_length=1, max_length=MAX_INTERVIEWS)


class AssumptionsIn(BaseModel):
    assumptions: list[str] = Field(min_length=1, max_length=10)
    themes: list[dict]
    evidence: list[dict]


class NextIn(BaseModel):
    assumptions: list[dict] = Field(max_length=10)


class MemoIn(BaseModel):
    state: dict


def _model_error(exc: LLMError) -> HTTPException:
    """Turn a model failure into a message a founder (or a judge) can act on."""
    text = str(exc)
    if "429" in text or "rate" in text.lower():
        return HTTPException(status_code=503, detail=(
            "The free model is busy or today's free limit is used up. Your work on this page is safe: "
            "wait a minute and press the button again, or run Discovery Copilot locally with your own "
            "free key (see the README)."))
    return HTTPException(status_code=502, detail=f"The model could not answer properly ({text[:200]}). Please try again.")


def _meter(llm: LLMClient, started: float) -> dict:
    used = llm.models_used()
    return {"model": used[0], "models": used, "calls": llm.calls, "tokens": llm.tokens,
            "seconds": round(time.time() - started, 1)}


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
def health():
    client = make_client()
    return {"ok": True, **client.config.public_info(),
            "backups": [f.public_info() for f in client.fallbacks]}  # names only, never keys


@app.post("/api/analyze")
def analyze(body: AnalyzeIn):
    """Steps 1-3: extract + verify each interview, then propose themes."""
    started = time.time()
    llm = make_client()
    try:
        # Interviews are independent, so read them in parallel (order is kept).
        with ThreadPoolExecutor(max_workers=min(5, len(body.interviews))) as pool:
            extractions = list(pool.map(lambda iv: pipeline.extract_interview(llm, iv.model_dump()),
                                        body.interviews))
        synthesis = pipeline.synthesize(llm, extractions)
    except LLMError as exc:
        raise _model_error(exc)
    return {"extractions": extractions, **synthesis, "meter": _meter(llm, started)}


@app.post("/api/assumptions")
def assumptions(body: AssumptionsIn):
    """Step 4: runs only on the themes the founder accepted at checkpoint 1."""
    accepted = [t for t in body.themes if t.get("decision") == "accept"]
    if not accepted:
        raise HTTPException(status_code=400, detail="Accept at least one theme first.")
    started = time.time()
    llm = make_client()
    try:
        results = pipeline.test_assumptions(llm, body.assumptions, accepted, body.evidence)
    except LLMError as exc:
        raise _model_error(exc)
    return {"assumptions": results, "meter": _meter(llm, started)}


@app.post("/api/next")
def next_questions(body: NextIn):
    """Step 5: questions for the assumptions the founder chose to test next."""
    started = time.time()
    llm = make_client()
    try:
        qs = pipeline.next_round(llm, body.assumptions)
    except LLMError as exc:
        raise _model_error(exc)
    return {"questions": qs, "meter": _meter(llm, started)}


@app.post("/api/memo", response_class=PlainTextResponse)
def memo(body: MemoIn):
    """Step 6: no model call. The memo is built from the founder's decisions."""
    return pipeline.build_memo(body.state)


app.mount("/static", StaticFiles(directory=STATIC), name="static")
