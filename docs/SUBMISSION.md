# Devpost submission text: Discovery Copilot

Copy each section into the matching Devpost field. Lines in [square brackets] are for you to fill in after your own test run.

---

## Tagline
Turn customer interview notes into evidence-backed decisions. The AI finds the evidence; the founder makes the calls.

## Inspiration
Every founder is told to "go talk to customers". The talking is the easy part. Afterwards you have five pages of messy notes, a hunch about what they mean, and a strong temptation to hear what you wanted to hear. [Check this sentence is true for you, or rewrite it:] We have run customer interviews with greenhouse farmers for our own hardware startup and lost whole evenings rereading notes, hunting for the quote we half-remembered, and arguing about whether one excited farmer meant anything.

## What it does
Discovery Copilot automates one concrete founder step: **synthesising customer discovery interviews into decisions.**

1. The founder pastes their idea, the assumptions they want to test, and their raw interview notes.
2. A free open-weight model extracts pains, current workarounds and money already spent, each with a word-for-word quote.
3. Plain code then checks every quote against the notes and removes anything the model could not back up. It also flags leading questions in the founder's own notes ("Wouldn't it be great if...", "How much would you pay...") and keeps compliments and hypotheticals out of the evidence.
4. The model groups the evidence into themes and, for each one, lists evidence against it, another way to read it, and a question the founder should answer before trusting it. Code computes how strong each theme is from how many interviews back it.
5. **Human checkpoint 1:** the founder accepts or rejects every theme. Rejecting one, or accepting a theme that rests on a single interview, requires a written reason.
6. The model tests the founder's assumptions against the accepted themes only. If no evidence is cited, code marks the assumption "untested", whatever the model claimed.
7. **Human checkpoint 2:** for each assumption the founder decides keep, revise, drop or test next, and writes why.
8. The app writes Mom Test-style questions for the next round of interviews (code removes any leading ones) and assembles a memo from the founder's own decisions, with verified quotes.

## Human Judgment section
**What the agent does:** reads, quotes, groups, cross-checks and drafts questions.
**What the human decides:** which themes are real, which are noise, and what to do about each assumption (keep, revise, drop, test next), each with a reason in their own words.
**Why:** the risk in customer discovery is not slowness, it's self-deception. A tool that simply summarised interviews would make that worse by giving a confident story. Discovery Copilot is built to slow the founder down at the two moments that matter:
- It shows evidence *against* each theme and another explanation, next to the evidence for it.
- It labels one-interview themes as weak and makes the founder justify accepting them.
- It refuses to test assumptions until the founder has reviewed the themes, and only uses themes they accepted.
- It treats compliments and "I would buy it" as weak evidence, and points out the founder's own leading questions.
- The memo is written by code from the founder's decisions, not by the model, so the record shows what the human decided and why.

## How we built it
- Python FastAPI backend, stateless; plain HTML/CSS/JS front end that keeps the session in the browser.
- Model access through any free OpenAI-compatible endpoint. Default: Llama 3.3 70B (open weights) on Groq's free tier. Also works on Google AI Studio's free Gemini tier, OpenRouter free models, or Ollama on a laptop.
- Reliability: JSON-mode prompts with schema descriptions; JSON repair and re-asking on bad output; back-off on free-tier rate limits; every evidence id the model cites is checked and unknown ones discarded; verdicts are corrected by code when they are not backed by cited evidence.
- Automated tests run the whole flow against a mock model that deliberately misbehaves, to prove each safeguard works.

## Architecture diagram
See `docs/architecture.svg` in the repository (upload it as an image on Devpost).

## AI Disclosure Statement
| Model / tool | Provider | Role | Plan |
|---|---|---|---|
| Llama 3.3 70B Versatile (open weights) | Groq | Runtime model: extract, synthesize, test assumptions, write questions | Free tier |
| Gemini 2.0 Flash / OpenRouter free models / Llama 3.1 8B on Ollama | Google AI Studio / OpenRouter / local | Optional alternative runtime models | Free tier / open weights |
| Claude (Anthropic) | Anthropic | Helped write the code, tests and documentation during the build | Not used at runtime |

Calls per run: (number of interviews) + 3. For the 5 sample interviews that is 8 calls. [Fill in the token count the app shows at the end of your run; we estimate roughly 15,000 to 25,000 tokens.]
No paid credits, paid API plans or premium subscriptions are used at runtime.

## Time-Saved Report
Task: turn 5 customer interviews into themes, assumption decisions and a plan for the next round.

| | Before (manual) | With Discovery Copilot |
|---|---|---|
| Reread notes and pull out quotes | about 50 min (10 min per interview) | about 1 min of model time |
| Group quotes into themes and count support | about 45 min | about 1 min of model time |
| Check assumptions against the evidence | about 30 min | reviewing proposals: [your time] |
| Write memo and next interview questions | about 30 min | under 1 min, then your edits |
| **Total** | **about 2.5 hours** | **[your measured time, shown at the end of the run]** |

The manual times are our estimate from our own interview rounds. The app shows the real time taken at the end of each run.

## Responsible AI section
- **Data used:** only the notes the founder pastes in. Nothing is stored on the server; the browser holds the session. Notes are sent to the chosen model provider to be read, so founders with sensitive notes can run it with Ollama locally.
- **Privacy:** we advise removing interviewees' full names and contact details before pasting. The sample data is synthetic.
- **Known limitations:** small free models can miss evidence or group it oddly; the founder review exists for this reason. Quote checking catches invented quotes but not a real quote used out of context. Theme strength counts interviews, so five interviews from the same kind of customer can look stronger than they are.
- **Bias:** interview evidence reflects whoever the founder chose to talk to. The app points out leading questions and weak evidence, but cannot fix an unrepresentative sample; the memo states how many interviews were reviewed.
- **Failure cases:** if the model is rate-limited or returns broken output, the app retries and then shows a clear error without losing the founder's work on the page. If no quote can be verified, no theme is shown rather than an invented one.

## Challenges we ran into
Keeping a free model honest. Early versions produced fluent themes with made-up quotes. Moving quote checking, theme strength and verdict rules into plain code fixed that and made the output reproducible.

## What's next
Audio transcription with an open-weight speech model, and tracking assumptions across several rounds of interviews.

## Built with
python, fastapi, javascript, llama-3.3, groq, ollama, openai-compatible-api

## Team
[Ryan Nguitui, Strathmore University] · [Gitahi Githinji, Strathmore University]
