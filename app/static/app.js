// Discovery Copilot front end. All session state lives here, in the browser.
const S = { product: "", assumptionsText: [], extractions: [], themes: [], evidence: [],
  total_interviews: 0, assumptions: [], questions: [], meters: [], startedAt: null };
const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
let ivCount = 0;

function addInterview(label = "", text = "") {
  ivCount += 1;
  const div = document.createElement("div");
  div.className = "iv";
  div.innerHTML = `<div class="ivhead"><input class="ivlabel" placeholder="Who (e.g. Wanjiru, tomato grower, Naivasha)" value="${esc(label)}">
    <button class="ghost rm" title="Remove">✕</button></div>
    <textarea class="ivtext" rows="6" placeholder="Paste the notes or transcript of interview ${ivCount}">${esc(text)}</textarea>`;
  div.querySelector(".rm").onclick = () => div.remove();
  $("interviews").appendChild(div);
}

function show(step) {
  for (let i = 1; i <= 5; i++) $("s" + i).classList.toggle("hidden", i !== step);
  document.querySelectorAll("#stepper li").forEach((li) => {
    const n = +li.dataset.step;
    li.classList.toggle("active", n === step);
    li.classList.toggle("done", n < step);
  });
  window.scrollTo({ top: 0, behavior: "smooth" });
}

async function call(path, body, text = "Working...") {
  $("error").classList.add("hidden");
  $("busyText").textContent = text;
  $("busy").classList.remove("hidden");
  try {
    const res = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const isJson = (res.headers.get("content-type") || "").includes("json");
    const data = isJson ? await res.json() : await res.text();
    if (!res.ok) throw new Error((data && data.detail && (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail))) || res.statusText);
    if (data && data.meter) S.meters.push(data.meter);
    return data;
  } catch (e) {
    $("error").textContent = "Something went wrong: " + e.message + " Your work on this page is kept, so you can try again.";
    $("error").classList.remove("hidden");
    throw e;
  } finally {
    $("busy").classList.add("hidden");
  }
}

const evById = () => Object.fromEntries(S.evidence.map((e) => [e.eid, e]));
function quoteHtml(eid, map) {
  const e = map[eid];
  if (!e) return "";
  return `<div class="quote">“${esc(e.quote)}” <small>${esc(e.interview_label)} · ${esc(eid)}</small></div>`;
}

// ---------- Step 1 -> 2
async function analyze() {
  const interviews = [...document.querySelectorAll(".iv")].map((d, i) => ({
    id: "I" + (i + 1), label: d.querySelector(".ivlabel").value.trim() || "Interview " + (i + 1),
    text: d.querySelector(".ivtext").value.trim() })).filter((x) => x.text.length >= 40);
  S.product = $("product").value.trim();
  S.assumptionsText = $("assumptions").value.split("\n").map((s) => s.trim()).filter(Boolean);
  if (!interviews.length) { alert("Paste at least one interview (40 characters or more)."); return; }
  if (!S.assumptionsText.length) { alert("Write at least one assumption you want to test."); return; }
  S.startedAt = S.startedAt || Date.now();
  const data = await call("/api/analyze", { product: S.product, interviews }, `Reading ${interviews.length} interview(s) and checking every quote...`);
  Object.assign(S, { extractions: data.extractions, themes: data.themes, evidence: data.evidence, total_interviews: data.total_interviews });
  renderExtractions();
  show(2);
}

function renderExtractions() {
  $("extractions").innerHTML = S.extractions.map((x) => {
    const ev = x.evidence.map((e) => `<div class="quote"><b>${esc(e.kind)}:</b> ${esc(e.label)}${e.intensity ? ` <span class="badge ${e.intensity === "high" ? "weak" : "moderate"}">${esc(e.intensity)}</span>` : ""}<br>“${esc(e.quote)}”</div>`).join("") || `<p class="muted">No verified evidence in this interview.</p>`;
    const lead = x.leading_questions.length ? `<div class="flag"><b>${x.leading_questions.length} leading question(s) in your notes.</b> Answers to these are weak evidence.<ul>${x.leading_questions.map((q) => `<li>“${esc(q.question)}”: ${esc(q.why)}</li>`).join("")}</ul></div>` : "";
    const weak = x.weak_evidence.length ? `<details><summary>${x.weak_evidence.length} weak item(s) not counted as evidence: compliments, hypotheticals, answers to leading questions</summary>${x.weak_evidence.map((w) => `<div class="quote">“${esc(w.quote)}” <small>${esc(w.note)}</small></div>`).join("")}</details>` : "";
    const rej = x.rejected_quotes.length ? `<details><summary>${x.rejected_quotes.length} item(s) removed because the quote could not be verified as customer evidence</summary>${x.rejected_quotes.map((r) => `<div class="quote">${esc(r.label)}: “${esc(r.quote)}” ${r.reason ? `<small>${esc(r.reason)}</small>` : ""}</div>`).join("")}</details>` : "";
    const guess = x.interviewer_guess ? `<div class="flag">We treated <b>${esc(x.interviewer_guess)}</b>'s lines as your questions, because they are mostly short questions, so they don't count as customer evidence. If that's wrong, start your own lines with <b>Q:</b> and run again.</div>` : "";
    return `<div class="card"><h4>${esc(x.label)}</h4><div class="muted">${esc(x.segment)}</div><p>${esc(x.summary)}</p>${guess}${ev}${lead}${weak}${rej}</div>`;
  }).join("");
}

// ---------- Step 3: checkpoint 1
function renderThemes() {
  const map = evById();
  $("themes").innerHTML = S.themes.map((t, i) => `
    <div class="card" id="theme-${i}">
      <h4>${esc(t.title)} <span class="badge ${t.strength}">${t.strength}: ${t.interviews.length} of ${S.total_interviews} interviews</span></h4>
      <p>${esc(t.description)}</p>
      ${t.evidence_ids.map((x) => quoteHtml(x, map)).join("")}
      ${t.counter_evidence_ids.length ? `<div class="counter"><b>Evidence against:</b>${t.counter_evidence_ids.map((x) => quoteHtml(x, map)).join("")}</div>` : ""}
      ${t.alternative_explanation ? `<div class="think"><b>Another way to read this:</b> ${esc(t.alternative_explanation)}</div>` : ""}
      ${t.question_for_founder ? `<div class="think"><b>Ask yourself:</b> ${esc(t.question_for_founder)}</div>` : ""}
      <div class="choices">
        <button data-i="${i}" data-d="accept" class="dec ${t.decision === "accept" ? "sel" : ""}">Accept</button>
        <button data-i="${i}" data-d="reject" class="dec ${t.decision === "reject" ? "sel" : ""}">Reject</button>
      </div>
      <label>Your note ${t.strength === "weak" ? "(required to accept a weak theme)" : "(optional; required to reject)"}
        <input data-i="${i}" class="tnote" value="${esc(t.founder_note || "")}" placeholder="Why you accept or reject this, or how you'd reword it">
      </label>
    </div>`).join("") || `<p class="muted">No themes could be backed by verified quotes. Add more detailed notes and try again.</p>`;
  document.querySelectorAll(".dec").forEach((b) => b.onclick = () => { S.themes[b.dataset.i].decision = b.dataset.d; renderThemes(); });
  document.querySelectorAll(".tnote").forEach((inp) => inp.oninput = () => { S.themes[inp.dataset.i].founder_note = inp.value; checkThemes(); });
  checkThemes();
}

function checkThemes() {
  const missing = S.themes.filter((t) => !t.decision).length;
  const needNote = S.themes.filter((t) => !(t.founder_note || "").trim() &&
    ((t.decision === "accept" && t.strength === "weak") || t.decision === "reject")).length;
  const accepted = S.themes.filter((t) => t.decision === "accept").length;
  let msg = "";
  if (missing) msg = `${missing} theme(s) still need your decision.`;
  else if (needNote) msg = `${needNote} decision(s) need a short reason.`;
  else if (!accepted) msg = "Accept at least one theme to continue.";
  $("themeStatus").textContent = msg;
  $("testAssumptions").disabled = !!msg;
}

// ---------- Step 4: checkpoint 2
async function runAssumptions() {
  const data = await call("/api/assumptions", { assumptions: S.assumptionsText, themes: S.themes, evidence: S.evidence }, "Testing your assumptions against the themes you accepted...");
  S.assumptions = data.assumptions;
  renderAssumptions();
  show(4);
}

const DECISIONS = [["keep", "Keep"], ["revise", "Revise"], ["drop", "Drop"], ["test_next", "Test next round"]];
function renderAssumptions() {
  const map = evById();
  $("assumptionResults").innerHTML = S.assumptions.map((a, i) => `
    <div class="card">
      <h4>${esc(a.assumption)} <span class="badge ${a.verdict}">${a.verdict}</span></h4>
      <p>${esc(a.reasoning)}</p>
      ${a.supporting_ids.length ? `<details open><summary>For (${a.supporting_ids.length})</summary>${a.supporting_ids.map((x) => quoteHtml(x, map)).join("")}</details>` : ""}
      ${a.contradicting_ids.length ? `<details open><summary>Against (${a.contradicting_ids.length})</summary>${a.contradicting_ids.map((x) => quoteHtml(x, map)).join("")}</details>` : ""}
      ${a.what_would_change_my_mind ? `<div class="think"><b>What would change this verdict:</b> ${esc(a.what_would_change_my_mind)}</div>` : ""}
      <div class="choices">${DECISIONS.map(([v, l]) => `<button data-i="${i}" data-d="${v}" class="adec ${a.decision === v ? "sel" : ""}">${l}</button>`).join("")}</div>
      <label>Your reason, in your words (required)
        <input data-i="${i}" class="areason" value="${esc(a.reason || "")}" placeholder="What you'll do and why">
      </label>
    </div>`).join("");
  document.querySelectorAll(".adec").forEach((b) => b.onclick = () => { S.assumptions[b.dataset.i].decision = b.dataset.d; renderAssumptions(); });
  document.querySelectorAll(".areason").forEach((inp) => inp.oninput = () => { S.assumptions[inp.dataset.i].reason = inp.value; checkDecisions(); });
  checkDecisions();
}

function checkDecisions() {
  const open = S.assumptions.filter((a) => !a.decision || !(a.reason || "").trim()).length;
  $("decisionStatus").textContent = open ? `${open} assumption(s) need a decision and a reason.` : "";
  $("makeMemo").disabled = !!open;
}

// ---------- Step 5
async function makeMemo() {
  const toTest = S.assumptions.filter((a) => ["test_next", "revise"].includes(a.decision))
    .map((a) => ({ assumption_index: a.index, assumption: a.assumption, verdict: a.verdict, decision: a.decision, reason: a.reason }));
  S.questions = toTest.length ? (await call("/api/next", { assumptions: toTest }, "Writing unbiased questions for your next interviews...")).questions : [];
  const memo = await call("/api/memo", { state: S }, "Writing your memo...");
  $("memo").textContent = memo;
  const flagged = S.questions.filter((q) => q.leading);
  $("questions").innerHTML = flagged.length ? `<div class="flag">${flagged.length} suggested question(s) were removed because they were leading.</div>` : "";
  const minutes = S.startedAt ? Math.max(1, Math.round((Date.now() - S.startedAt) / 60000)) : 0;
  const calls = S.meters.reduce((n, m) => n + m.calls, 0);
  const tokens = S.meters.reduce((n, m) => n + m.tokens, 0);
  const seen = new Map();
  S.meters.forEach((m) => (m.models || [m.model]).forEach((x) => seen.set(`${x.model} via ${x.provider}`, 1)));
  const model = [...seen.keys()].join(", ");
  $("runStats").textContent = `This round took you ${minutes} minute(s) for ${S.total_interviews} interview(s). Model: ${model}. ${calls} model calls, about ${tokens} tokens.`;
  show(5);
}

function download() {
  const blob = new Blob([$("memo").textContent], { type: "text/markdown" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "discovery-memo.md";
  a.click();
}

async function loadSample() {
  const res = await fetch("/static/sample.json");
  const s = await res.json();
  $("product").value = s.product;
  $("assumptions").value = s.assumptions.join("\n");
  $("interviews").innerHTML = ""; ivCount = 0;
  s.interviews.forEach((iv) => addInterview(iv.label, iv.text));
}

async function init() {
  addInterview(); addInterview();
  $("addInterview").onclick = () => addInterview();
  $("loadSample").onclick = loadSample;
  $("analyze").onclick = analyze;
  $("toReview").onclick = () => { renderThemes(); show(3); };
  $("testAssumptions").onclick = runAssumptions;
  $("makeMemo").onclick = makeMemo;
  $("copyMemo").onclick = () => navigator.clipboard.writeText($("memo").textContent);
  $("downloadMemo").onclick = download;
  $("restart").onclick = () => location.reload();
  try {
    const h = await (await fetch("/api/health")).json();
    $("modelInfo").textContent = `Model: ${h.model} (${h.provider}, free tier)`;
  } catch (_) { /* health is informational only */ }
}
init();
