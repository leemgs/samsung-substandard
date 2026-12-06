import { $, esc, initLayout, getRepoConfig, loadKeywords, loadCatalog, saveKeywordsFile, verifySaved } from "./common.js";

initLayout("categories");

let catalog = { groups: [] };
let base = {};          // keywords.json 의 나머지 필드(keywords, notify_email …)는 그대로 보존
let watch = new Set();
let original = "";
let query = "";
let saving = false;

const EMAIL_RE = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
const snap = () => JSON.stringify({ w: [...watch].sort(), n: $("notify").value.trim() });
const isDirty = () => snap() !== original;
const known = () => new Set(catalog.groups.flatMap((g) => g.subs.map((s) => s.name)));

function setMsg(text, kind, link, tail) {
  const el = $("msg");
  el.className = "msg" + (kind ? " " + kind : "");
  el.textContent = text;
  if (link) { const a = document.createElement("a"); a.href = link.href; a.target = "_blank"; a.rel = "noopener"; a.textContent = link.text; el.append(a); }
  if (tail) el.append(tail);
}

function render() {
  const q = query.trim().toLowerCase();
  const html = catalog.groups.map((g) => {
    const subs = g.subs.filter((s) => !q || s.name.toLowerCase().includes(q));
    if (!subs.length) return "";
    const on = g.subs.filter((s) => watch.has(s.name)).length;
    const all = subs.every((s) => watch.has(s.name));
    return `<details class="catgroup" open>
      <summary><b>${esc(g.name)}</b> <span class="tag">${on}/${g.subs.length}</span>
        <button type="button" class="ghost" data-group="${esc(g.name)}">${all ? "전체 해제" : "전체 선택"}</button></summary>
      <div class="chips">${subs.map((s) => `<label class="chip check">
        <input type="checkbox" data-name="${esc(s.name)}"${watch.has(s.name) ? " checked" : ""}> ${esc(s.name)}
        ${s.url ? "" : '<span class="tag" style="background:#667085" title="사이트 메뉴에서 아직 주소를 찾지 못했습니다. 다음 실행 때 자동으로 찾습니다.">URL 확인 중</span>'}</label>`).join("")}</div>
    </details>`;
  }).join("");
  const stale = [...watch].filter((n) => !known().has(n));
  $("groups").innerHTML = (html || '<p class="hint">검색 결과가 없습니다.</p>') + (stale.length
    ? `<details class="catgroup" open><summary><b>목록에 없는 선택</b> <span class="tag">${stale.length}</span></summary>
       <p class="hint">사이트 메뉴에서 사라졌을 수 있습니다. 필요 없으면 체크를 해제하세요.</p>
       <div class="chips">${stale.map((n) => `<label class="chip check"><input type="checkbox" data-name="${esc(n)}" checked> ${esc(n)}</label>`).join("")}</div></details>` : "");
  $("summary").textContent = `선택 ${watch.size}개 / 전체 ${known().size}개`;
  $("updated").textContent = catalog.updated_at ? `목록 갱신: ${catalog.updated_at}` : "기본 목록 (다음 실행 때 사이트 메뉴로 갱신)";
  const dirty = isDirty();
  $("dirty").hidden = !dirty;
  $("reset").disabled = !dirty;
}

$("q").oninput = (e) => { query = e.target.value; render(); };
$("groups").onchange = (e) => {
  const n = e.target.dataset.name;
  if (n === undefined) return;
  e.target.checked ? watch.add(n) : watch.delete(n);
  render();
};
$("groups").onclick = (e) => {
  const g = e.target.dataset.group;
  if (g === undefined) return;
  e.preventDefault();
  const q = query.trim().toLowerCase();
  const subs = catalog.groups.find((x) => x.name === g).subs.filter((s) => !q || s.name.toLowerCase().includes(q));
  const all = subs.every((s) => watch.has(s.name));
  subs.forEach((s) => (all ? watch.delete(s.name) : watch.add(s.name)));
  render();
};
$("notify").oninput = render;
$("reset").onclick = () => { const o = JSON.parse(original); watch = new Set(o.w); $("notify").value = o.n; setMsg("변경을 취소했습니다.", ""); render(); };

$("save").onclick = async () => {
  if (saving) return;
  const { repo, token } = getRepoConfig();
  if (!repo || !token) return setMsg("먼저 설정 페이지에서 저장소와 토큰을 등록하세요.", "err");
  const email = $("notify").value.trim();
  if (email && !EMAIL_RE.test(email)) return setMsg("수신 이메일 형식이 올바르지 않습니다.", "err");
  saving = true; $("save").disabled = true;
  try {
    setMsg("저장 중…", "");
    const mine = [...watch].sort();
    // 저장 직전에 최신 파일을 다시 읽어, 다른 화면에서 바꾼 키워드를 덮어쓰지 않도록 함
    const { data: latest } = await loadKeywords();
    const next = { ...latest, watch_categories: mine, updated_at: new Date().toISOString() };
    if (email) next.notify_email = email; else delete next.notify_email;
    const body = JSON.stringify(next, null, 2) + "\n";
    const res = await saveKeywordsFile(repo, token, body, `chore: update watch categories (${mine.slice(0, 5).join(", ")}${mine.length > 5 ? " 외" : ""})`);
    const verified = await verifySaved(repo, token, res.commit.sha, mine, "watch_categories");
    base = { ...next }; original = snap();
    setMsg(`${verified ? "✅ 저장 완료 · GitHub 반영 확인됨" : "⚠️ 저장은 됐지만 반영 내용을 확인하지 못했습니다"} (카테고리 ${mine.length}개) · 커밋 `,
      verified ? "ok" : "err", { href: res.commit.html_url, text: res.commit.sha.slice(0, 7) }, " — 다음 자동 확인부터 적용됩니다.");
  } catch (err) {
    setMsg("저장 실패: " + err.message, "err");
  } finally { saving = false; $("save").disabled = false; render(); }
};

window.addEventListener("beforeunload", (e) => { if (isDirty()) { e.preventDefault(); e.returnValue = ""; } });

(async () => {
  const { repo, token } = getRepoConfig();
  $("need-token").hidden = !!(repo && token);
  $("save").disabled = !(repo && token);
  const [{ data }, cat] = await Promise.all([loadKeywords(), loadCatalog()]);
  base = data;
  catalog = cat && Array.isArray(cat.groups) ? cat : { groups: [] };
  watch = new Set(Array.isArray(data.watch_categories) ? data.watch_categories : []);
  $("notify").value = data.notify_email || "";
  original = snap();
  render();
})();
