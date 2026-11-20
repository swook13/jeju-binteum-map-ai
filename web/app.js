"use strict";
// 화면 스크립트: 서버가 준 문자열은 textContent로만 넣는다(innerHTML 사용 안 함).
const $ = (sel) => document.querySelector(sel);
const NUM = /^[+\-−]?\d[\d,]*(\.\d+)?%?$/;
const KIND = { answer: ["답변", "k-answer"], check: ["점검", "k-check"], guard: ["안내", "k-guard"], help: ["도움말", "k-help"] };
const MAX_CARDS = 6;
let status = null;

function el(tag, props, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (k === "class") n.className = v;
    else if (k === "text") n.textContent = v;
    else n.setAttribute(k, v);
  }
  for (const kid of kids.flat()) if (kid != null) n.append(kid);
  return n;
}

async function api(path, body) {
  const res = await fetch(path, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error("서버 응답 " + res.status);
  return res.json();
}

function renderTable(t) {
  // 열 전체가 숫자일 때만 머리글과 값을 함께 오른쪽 정렬한다
  const numeric = t.head.map((_, i) => i > 0 && t.rows.length > 0 && t.rows.every((r) => NUM.test(String(r[i]))));
  const head = el("thead", {}, el("tr", {}, t.head.map((h, i) => el("th", { scope: "col", class: numeric[i] ? "num" : "", text: String(h) }))));
  const body = el("tbody", {}, t.rows.map((r) => el("tr", {}, r.map((c, i) => {
    const s = String(c);
    if (i === 0) return el("th", { scope: "row", text: s });
    return el("td", { class: numeric[i] ? "num" : "", text: s });
  }))));
  return el("div", { class: "tablewrap", tabindex: "0", role: "region", "aria-label": "표" }, el("table", {}, head, body));
}

const fmtNum = (v) => Number(v).toLocaleString("ko-KR");

function renderChart(c) {
  const max = c.max || Math.max(...c.values, 1);
  return el("div", { class: "chart", role: "group", "aria-label": c.title },
    el("h3", { text: c.title }),
    c.labels.map((label, i) => el("div", { class: "bar" },
      el("span", { class: "bl", title: label, text: label }),
      el("progress", { max: String(max), value: String(c.values[i]), "aria-label": label + " " + fmtNum(c.values[i]) + (c.unit || "") }),
      el("span", { class: "bv", text: fmtNum(c.values[i]) + (c.unit || "") }))));
}

function section(title, cls, items) {
  if (!items || !items.length) return null;
  return el("div", { class: "sec " + cls }, el("h3", { text: title }), el("ul", {}, items.map((x) => el("li", { text: x }))));
}

function cardText(card, question) {
  const out = [];
  if (question) out.push("질문: " + question);
  out.push("■ " + card.title); if (card.honest_notice) out.push(card.honest_notice); if (card.easy_lead) out.push(card.easy_lead); out.push(card.summary);
  if (card.summary_easy) out.push("", "쉬운 설명(AI, 숫자 검증 통과): " + card.summary_easy);
  if (card.table) { out.push("", card.table.head.join(" | ")); card.table.rows.forEach((r) => out.push(r.join(" | "))); }
  if (card.cautions.length) out.push("", "믿기 전에 확인할 점", ...card.cautions.map((c) => "- " + c));
  if (card.coverage.length) out.push("", "수집 범위", ...card.coverage.map((c) => "- " + c));
  if (card.sources.length) out.push("", "출처", ...card.sources.map((c) => "- " + c));
  return out.join("\n");
}

function renderCard(card, question) {
  const [label, cls] = KIND[card.kind] || KIND.help;
  const heading = el("h2", { tabindex: "-1", text: card.title });
  const copy = el("button", { type: "button", text: "답변 복사 (출처·한계 포함)" });
  copy.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(cardText(card, question)); copy.textContent = "복사했습니다"; }
    catch (_) { copy.textContent = "복사하지 못했습니다"; }
    setTimeout(() => { copy.textContent = "답변 복사 (출처·한계 포함)"; }, 1800);
  });
  const route = card.route ? "처리: " + card.route.mode + (card.route.tool ? " · " + card.route.tool : "") : "";
  const ms = card.elapsed_ms != null ? " · " + card.elapsed_ms + "ms" : "";
  const art = el("article", { class: "card " + cls },
    el("header", { class: "card-head" }, el("span", { class: "badge", text: label }), heading),
    el("div", { class: "card-body" },
      question ? el("p", { class: "ask-q", text: "질문: " + question }) : null,
      card.honest_notice ? el("div", { class: "t7-notice", text: card.honest_notice }) : null,
      card.easy_lead ? el("p", { class: "lead2", text: card.easy_lead }) : null,
      el("div", { class: "detail-box" },
        el("span", { class: "detail-lbl", text: "상세 수치 근거 (코드 100% 계산 · 권장 상한 기준)" }),
        el("p", { class: "summary", text: card.summary })),
      card.summary_easy ? el("p", { class: "easy" }, el("b", { text: "쉬운 말로 다시 설명 (AI · 숫자 검증 통과)" }), card.summary_easy) : null,
      card.chart ? renderChart(card.chart) : null,
      card.table ? renderTable(card.table) : null,
      section("믿기 전에 확인할 점", "caution", card.cautions),
      section("수집 범위", "cov", card.coverage),
      section("출처", "src", card.sources),
      card.steps.length ? el("details", {}, el("summary", { text: "어떻게 계산했나요 (도구 호출 기록)" }), el("ul", {}, card.steps.map((s) => el("li", { text: s })))) : null,
      el("div", { class: "tools" }, card.kind === "answer" || card.kind === "check" ? copy : null, el("span", { class: "route", text: route + ms }))));
  art.heading = heading;
  return art;
}

function showCard(card, question) {
  $("#empty")?.remove();
  const box = $("#results");
  const art = renderCard(card, question);
  box.prepend(art);
  while (box.querySelectorAll(".card").length > MAX_CARDS) box.querySelector(".card:last-of-type").remove();
  art.heading.focus({ preventScroll: true });
  art.scrollIntoView({ block: "nearest", behavior: "smooth" });
}

function renderStatus(s) {
  status = s;
  const ai = s.ai || {};
  const mode = $("#mode");
  mode.textContent = ai.available ? "AI 모드 사용 가능 · " + ai.model : "규칙 모드 (AI 꺼짐)";
  mode.className = "mode" + (ai.available ? " on" : "");
  const useAi = $("#useAi");
  useAi.disabled = !ai.available;
  $("#aiNote").textContent = ai.available ? "호출 " + ai.calls + "/" + ai.max_calls + "회" : ai.reason || "";
  $("#chips").replaceChildren(...(s.examples || []).map((q) => {
    const b = el("button", { type: "button", class: "chip", text: q });
    b.addEventListener("click", () => { $("#q").value = q; $("#askForm").requestSubmit(); });
    return b;
  }));
  $("#dataTable").replaceChildren(renderTable({ head: ["자료", "수집 규모", "비고", "받은 날"], rows: s.data }));
}

async function refreshStatus() {
  try { renderStatus(await api("/api/status")); }
  catch (_) { $("#mode").textContent = "서버에 연결하지 못했습니다"; }
}

$("#askForm").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const q = $("#q").value.trim();
  if (!q) return;
  const go = $("#go");
  go.disabled = true; go.textContent = "분석 중…";
  try {
    const card = await api("/api/ask", { question: q, use_ai: $("#useAi").checked });
    showCard(card, q);
    if ($("#useAi").checked) refreshStatus();
  } catch (e) {
    showCard({ kind: "help", title: "처리하지 못했습니다", summary: "서버가 응답하지 않거나 오류가 났습니다. 잠시 뒤 다시 시도하세요.",
               table: null, cautions: [], sources: [], coverage: [], steps: [], route: null }, q);
  } finally {
    go.disabled = false; go.textContent = "물어보기";
  }
});

const _initParams = new URLSearchParams(location.search);
if (_initParams.get("theme") === "light") document.documentElement.dataset.theme = "light";

refreshStatus().then(() => {
  const q = _initParams.get("q");
  if (q) {
    $("#q").value = q;
    $("#askForm").requestSubmit();
    setTimeout(() => window.scrollTo(0, 0), 250);
  }
});
