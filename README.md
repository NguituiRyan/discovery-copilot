# Discovery Copilot

**From customer interview notes to evidence-backed founder decisions, on free models only.**

**Try it:** https://discovery-copilot-bnv9.onrender.com (free, no sign-up; press **Load sample interviews**. Free hosting sleeps when idle, so the first load can take about a minute.)

**Demo video (2:45):** https://youtu.be/VmVl_pa1bXA

Founders are told to "talk to customers", then spend hours rereading messy notes, hunting for quotes and arguing with themselves about what it all means. Discovery Copilot does the slow reading and sorting. Every decision stays with the founder.

![Architecture](docs/architecture.svg)

## What it does

1. **Extract**: for each interview, pulls out pains, current workarounds and money already spent, each backed by a word-for-word quote.
2. **Verify (code, not AI)**: checks quotes against interviewee lines only, removing unverifiable or interviewer-only quotes. Moves answers immediately following flagged leading questions into weak evidence, and uses documented phrase patterns to move compliments and hypothetical purchase intent there too. Only remaining evidence feeds themes and assumption verdicts. Interviewer lines are recognised by labels such as `Q:`, `Q1:`, `Interviewer:`, `Interviewer 1:`, `Int:`, `Researcher:`, `Me:`, `Founder:` or `I asked`; in notes labelled by name (`Ryan: ...`, `Wanjiru: ...`), the speaker who mostly asks questions is treated as the interviewer. For best results, start your own lines with `Q:`.
3. **Synthesize**: groups evidence into themes, with evidence against each theme and another way to read it. Theme strength (strong / moderate / weak) is computed by code from how many interviews support it.
4. **Checkpoint 1 (founder)**: accept or reject each theme. Rejecting, or accepting a theme that rests on one interview, requires a written reason.
5. **Test assumptions**: checks the founder's assumptions against the accepted themes only. Code forces "untested" when no evidence is cited.
6. **Checkpoint 2 (founder)**: keep, revise, drop or test next, for each assumption, with a written reason.
7. **Next round + memo**: unbiased questions for the next interviews (leading ones removed by code), and a Markdown memo assembled by code from the founder's decisions.

## Run it locally (free)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # then put your free key in .env
export $(grep -v '^#' .env | xargs)
uvicorn app.main:app --reload
```

On Windows, in PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:LLM_PROVIDER="groq"
$env:LLM_API_KEY="..."
uvicorn app.main:app --reload
```

Open http://localhost:8000 and press **Load sample interviews** to try it with five synthetic interviews.

### Free model options

| Provider | Model (default) | Key |
|---|---|---|
| `groq` (default) | Llama 3.3 70B, open weights | free key from console.groq.com |
| `gemini` | Gemini 2.5 Flash | free key from Google AI Studio |
| `openrouter` | `nvidia/nemotron-3-ultra-550b-a55b:free` (open weights, reasoning switched off for speed) | free OpenRouter key |
| `ollama` | `llama3.1:8b` on your own computer | none |

Set `LLM_PROVIDER`, `LLM_API_KEY` and optionally `LLM_MODEL`. No paid plan is needed or supported.

## Deploy (free)

Render: create a Web Service from this repository (or use `render.yaml`), choose the free plan, and add `LLM_API_KEY` in the dashboard. Never commit a key.

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

The tests run the whole workflow against a deterministic mock that deliberately misbehaves (invents a quote, cites evidence that doesn't exist, claims support with no evidence, writes a leading question) and check that the code catches each one. The mock is for tests only.

## Privacy

The server is stateless and stores nothing. Notes are sent to the chosen model provider to be read. Use Ollama if notes must not leave your computer.

## Licence

MIT
