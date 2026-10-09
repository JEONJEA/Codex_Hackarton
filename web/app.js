const $ = id => document.getElementById(id);
let threadId = null, busy = false, ready = false, optionVersion = 0, historyVersion = 0, canReply = false;
const drafts = new Map();
let historyItems = [], historyOffset = 0, historyLoading = false;
const statusLabels = { new: "새 상담", processing: "처리 중", question: "답변 대기", done: "결과 안내", error: "처리 실패" };
$("api-base").value = location.protocol.startsWith("http") ? location.origin :"http://54.116.144.177:8000";
const apiBase = () => $("api-base").value.replace(/\/+$/, "");
const date = value => new Intl.DateTimeFormat("ko-KR", { month: "long", day: "numeric", hour: "2-digit", minute: "2-digit" }).format(new Date(value));
function options(select, placeholder, entries) { select.replaceChildren(new Option(placeholder, ""), ...entries.map(e => new Option(e.label, e.value))); }
function showError(message) { $("error").textContent = message; $("error").hidden = !message; }
function buttons() {
  for (const id of ["reply", "reload", "api-base", "new-conversation", "followup", "symptom"]) $(id).disabled = busy;
  $("reply").disabled = $("followup").disabled = busy || !canReply;
  $("diagnose").disabled = busy || !ready;
  $("brand").disabled = $("category").disabled = busy || !ready;
  $("error-code").disabled = busy || !ready || $("error-code").options.length < 2;
  $("refresh-history").disabled = $("load-more").disabled = busy || historyLoading;
  document.querySelectorAll(".history-item, .attachment button").forEach(button => button.disabled = busy);
}
function setSelection(id) {
  if (threadId !== id) {
    if (threadId) drafts.set(threadId, $("followup").value);
    $("followup").value = drafts.get(id) ?? "";
    canReply = false;
  }
  threadId = id;
  const url = new URL(location.href);
  if (id) url.searchParams.set("conversation", id); else url.searchParams.delete("conversation");
  history.replaceState(null, "", url);
  renderHistory();
}
function newConversation() {
  if (busy) return;
  ++optionVersion; // 이전 제품의 옵션 응답이 새 폼에 반영되지 않게 한다.
  setSelection(null);
  $("new-view").hidden = false; $("conversation-view").hidden = true;
  $("followup").value = ""; canReply = false;
  $("status").textContent = ""; showError("");
  $("diagnosis-form").reset();
  options($("error-code"), "브랜드와 제품 분류를 먼저 선택하세요", []);
  $("code-help").textContent = "선택한 브랜드와 제품 분류에 해당하는 코드만 표시됩니다.";
  loadOptions(true);
}
function redacted(value) {
  if (Array.isArray(value)) return value.map(redacted);
  if (value && typeof value === "object") return Object.fromEntries(Object.entries(value).map(([key, v]) => [key, key === "base64" ? `(${v.length}자 생략)` : redacted(v)]));
  return value;
}
async function request(path, body) {
  const response = await fetch(apiBase() + path, { method: body === undefined ? "GET" : "POST", headers: { "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) });
  let data;
  try { data = await response.json(); } catch { throw new Error(`서버 응답을 읽지 못했습니다. HTTP ${response.status}`); }
  const log = document.createElement("pre");
  log.textContent = `${body === undefined ? "GET" : "POST"} ${path}\n요청: ${JSON.stringify(body ?? null)}\n응답: ${JSON.stringify(redacted(data), null, 2)}`;
  $("log").prepend(log);
  while ($("log").children.length > 20) $("log").lastChild.remove();
  if (!response.ok) {
    const detail = data.detail;
    const error = new Error(Array.isArray(detail) ? detail.map(d => d.msg).join("\n") : detail || `HTTP ${response.status}`);
    error.threadId = data.thread_id; throw error;
  }
  return data;
}
function renderHistory() {
  $("history-list").replaceChildren(...historyItems.map(item => {
    const button = document.createElement("button"); button.type = "button"; button.className = "history-item";
    button.setAttribute("aria-pressed", String(item.thread_id === threadId));
    const title = document.createElement("span"); title.className = "history-title"; title.textContent = item.title;
    const meta = document.createElement("span"); meta.className = "history-meta"; meta.textContent = `${date(item.updated_at)} · ${statusLabels[item.status] ?? item.status}`;
    button.append(title, meta); button.onclick = () => openConversation(item.thread_id); return button;
  }));
  buttons();
}
async function loadHistory(append = false) {
  const version = ++historyVersion;
  const offset = append ? historyOffset : 0;
  historyLoading = true; buttons(); $("history-note").textContent = "상담 목록을 불러오는 중…";
  try {
    const data = await request(`/conversations?offset=${offset}&limit=30`);
    if (version !== historyVersion) return;
    historyOffset = offset + data.conversations.length;
    historyItems = append ? [...historyItems, ...data.conversations.filter(c => !historyItems.some(old => old.thread_id === c.thread_id))] : data.conversations;
    $("load-more").hidden = !data.has_more;
    $("history-note").textContent = historyItems.length ? "" : "저장된 상담이 없습니다. 새 상담을 시작해 보세요.";
    renderHistory();
  } catch { if (version === historyVersion) $("history-note").textContent = "상담 목록을 불러오지 못했습니다. 새로고침을 눌러주세요."; }
  finally { if (version === historyVersion) { historyLoading = false; buttons(); } }
}
async function loadOptions(initial = false) {
  const version = ++optionVersion; ready = false; buttons();
  options($("error-code"), "브랜드와 제품 분류를 먼저 선택하세요", []);
  $("code-help").textContent = "선택한 브랜드와 제품 분류에 해당하는 코드만 표시됩니다.";
  try {
    const brand = $("brand").value, category = $("category").value;
    const query = !initial && brand && category ? "?" + new URLSearchParams({ brand, category }) : "";
    const data = await request("/options" + query);
    if (version !== optionVersion) return;
    if (initial) {
      options($("brand"), "브랜드를 선택하세요", data.brands.filter(v => v === "LG").map(v => ({ value: v, label: v })));
      options($("category"), "제품 분류를 선택하세요", data.categories.map(v => ({ value: v, label: v })));
    } else if (brand && category) {
      const entries = data.error_codes.map(c => ({ value: c.code, label: `${c.code} — ${c.label}` }));
      options($("error-code"), entries.length ? "미선택" : "등록된 에러코드 없음", entries);
      $("code-help").textContent = brand === "모름" ? "브랜드를 모르면 증상을 입력해주세요." : entries.length ? "표시된 코드가 없으면 미선택으로 두고 증상을 입력해주세요." : "이 조합의 코드 목록은 아직 등록되지 않았습니다. 증상으로 진행할 수 있습니다.";
    }
    ready = true;
  } catch (e) { if (version === optionVersion) showError("옵션을 불러오지 못했습니다. 연결 설정에서 서버 주소를 확인해주세요.\n" + e.message); }
  finally { if (version === optionVersion) buttons(); }
}
function appendInline(parent, text) {
  // HTML 삽입 없이 텍스트로 표시하고 링크는 http(s)만 허용한다.
  for (const part of text.split(/(\*\*[^*\n]+\*\*|https?:\/\/[^\s<>]+)/g)) {
    if (part.startsWith("**") && part.endsWith("**")) {
      const strong = document.createElement("strong"); strong.textContent = part.slice(2, -2); parent.append(strong);
    } else if (/^https?:\/\//.test(part)) {
      const url = part.replace(/[.,;!?，。)）]+$/, "");
      const link = document.createElement("a"); link.href = url; link.textContent = url;
      link.target = "_blank"; link.rel = "noopener noreferrer"; parent.append(link, part.slice(url.length));
    } else parent.append(document.createTextNode(part));
  }
}
function renderMessage(text, role) {
  const content = document.createElement("div"); content.className = "message-content";
  if (role === "user") { content.textContent = text; return content; }
  content.classList.add("formatted-message");
  let list = null;
  for (const line of text.split("\n")) {
    if (!line.trim()) { list = null; continue; }
    const heading = line.match(/^\*\*(.+)\*\*$/);
    const numbered = line.match(/^(\d+)\.\s+(.*)$/);
    if (heading) {
      list = null; const title = document.createElement("h3"); title.textContent = heading[1]; content.append(title);
    } else if (numbered) {
      if (!list) { list = document.createElement("ol"); list.start = Number(numbered[1]); content.append(list); }
      const item = document.createElement("li"); appendInline(item, numbered[2]); list.append(item);
    } else if (/^\s{2,}/.test(line) && list?.lastChild) {
      const detail = document.createElement("p"); detail.className = "step-detail"; appendInline(detail, line.trim()); list.lastChild.append(detail);
    } else {
      list = null; const paragraph = document.createElement("p"); appendInline(paragraph, line); content.append(paragraph);
    }
  }
  return content;
}
function renderConversation(data) {
  setSelection(data.thread_id);
  $("new-view").hidden = true; $("conversation-view").hidden = false;
  $("conversation-title").textContent = data.title; $("conversation-date").textContent = date(data.created_at);
  $("conversation-status").textContent = statusLabels[data.status] ?? data.status;
  $("product-info").replaceChildren(...[data.input?.brand, data.input?.category, data.input?.error_code].filter(Boolean).map(value => { const tag = document.createElement("span"); tag.textContent = value; return tag; }));
  $("messages").replaceChildren(...data.messages.map(message => {
    const article = document.createElement("article"); article.className = `message ${message.role === "user" ? "user" : "assistant"}`;
    const label = document.createElement("div"); label.className = "message-label"; label.textContent = `${message.role === "user" ? "나" : "가전 상담"} · ${date(message.created_at)}`;
    const bubble = document.createElement("div"); bubble.className = "bubble";
    bubble.append(renderMessage(message.content, message.role));
    for (const file of message.attachments ?? []) {
      const attachment = document.createElement("div"); attachment.className = "attachment";
      const name = document.createElement("div"); name.className = "attachment-name"; name.textContent = file.filename;
      const kind = document.createElement("small"); kind.textContent = "Word 진단 결과서"; name.append(kind);
      const button = document.createElement("button"); button.type = "button"; button.className = "secondary"; button.textContent = "다운로드";
      button.onclick = () => download(file); attachment.append(name, button); bubble.append(attachment);
    }
    article.append(label, bubble); return article;
  }));
  canReply = data.can_reply;
  $("followup-form").hidden = false;
  $("followup").placeholder = data.status === "question" ? "위 질문에 답하거나 추가 증상을 알려주세요." : "추가 증상이나 궁금한 점을 입력하세요.";
  $("readonly-note").hidden = data.can_reply;
  $("readonly-note").textContent = "현재 이 상담의 진행 상태를 이어갈 수 없어 기록만 볼 수 있습니다. 새 상담을 시작해주세요.";
  buttons();
}
async function openConversation(id) {
  if (busy) return;
  busy = true; buttons(); showError(""); $("status").textContent = "상담 기록을 불러오는 중…";
  try { renderConversation(await request(`/conversations/${encodeURIComponent(id)}`)); }
  catch (e) { showError(e.message); }
  finally { busy = false; buttons(); $("status").textContent = ""; }
}
async function download(file) {
  if (busy) return;
  busy = true; buttons(); showError("");
  try {
    const response = await fetch(apiBase() + file.url);
    if (!response.ok) { const data = await response.json(); throw new Error(data.detail || "결과서를 내려받지 못했습니다."); }
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a"); link.href = url; link.download = file.filename; document.body.append(link); link.click(); link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (e) { showError(e.message); }
  finally { busy = false; buttons(); }
}
async function submit(path, body) {
  if (busy) return;
  busy = true; buttons(); showError(""); $("status").textContent = "확인 중…";
  try {
    const data = await request(path, body);
    if (path === "/chat") { drafts.delete(threadId); $("followup").value = ""; }
    renderConversation(data.conversation);
    $("messages").lastElementChild?.scrollIntoView({ behavior: "smooth", block: "start" });
  }
  catch (e) {
    showError(e.message);
    if (e.threadId) { try { renderConversation(await request(`/conversations/${encodeURIComponent(e.threadId)}`)); } catch {} }
  } finally {
    await loadHistory(); busy = false; buttons(); $("status").textContent = "";
    if (canReply) $("followup").focus();
  }
}
$("new-conversation").onclick = newConversation;
$("refresh-history").onclick = () => loadHistory();
$("load-more").onclick = () => loadHistory(true);
for (const id of ["brand", "category"]) $(id).addEventListener("change", () => { showError(""); loadOptions(); });
async function reconnect() {
  if (busy) return;
  newConversation(); historyItems = []; historyOffset = 0; renderHistory();
  await loadHistory();
}
$("reload").onclick = reconnect; $("api-base").addEventListener("change", reconnect);
$("diagnosis-form").addEventListener("submit", event => {
  event.preventDefault(); if (!ready || busy) return;
  submit("/diagnose", { brand: $("brand").value, category: $("category").value, error_code: $("error-code").value || null, symptom: $("symptom").value.trim() || null });
});
$("followup-form").addEventListener("submit", event => { event.preventDefault(); const message = $("followup").value.trim(); if (canReply && message && threadId) submit("/chat", { thread_id: threadId, message }); });
async function initialize() {
  const selected = new URL(location.href).searchParams.get("conversation");
  await Promise.all([loadOptions(true), loadHistory()]);
  if (selected) await openConversation(selected);
}
initialize();
