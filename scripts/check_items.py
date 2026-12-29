#!/usr/bin/env python3
"""등외급 사내판매 사이트에 로그인해 키워드와 일치하는 신규 물품을 Gmail SMTP로 알린다.

환경변수:
  FAMILYNET_ID / FAMILYNET_PW  사이트 계정 (GitHub Secrets)
  GMAIL_APP_PASSWORD           Gmail 앱 비밀번호 (GitHub Secrets)
  FAMILYNET_URL                (선택) config/site.json 의 base_url 덮어쓰기
옵션:
  --dry-run      메일을 보내지 않고 결과만 출력 (state 도 갱신하지 않음)
  --test-email   SMTP 설정 점검용 테스트 메일만 발송
"""
import argparse
import hashlib
import html
import json
import os
import re
import smtplib
import sys
import time
from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from urllib.parse import quote, urljoin

ROOT = Path(__file__).resolve().parent.parent
SITE_CFG = ROOT / "config" / "site.json"
MAIL_CFG = ROOT / "config" / "email.json"
KEYWORDS = ROOT / "docs" / "data" / "keywords.json"
LATEST = ROOT / "docs" / "data" / "latest.json"
CAT_SEED = ROOT / "config" / "categories.json"
CATALOG = ROOT / "docs" / "data" / "categories.json"
SEEN = ROOT / "state" / "seen.json"
DEBUG_DIR = ROOT / "debug"
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
KST = timezone(timedelta(hours=9))


def load_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def norm(text):
    return re.sub(r"\s+", " ", text or "").strip()


def matches_keyword(text, keyword):
    """공백으로 나눈 모든 토큰이 (대소문자 무시) 포함되어야 일치."""
    low = text.lower()
    tokens = [t for t in keyword.lower().split() if t]
    return bool(tokens) and all(t in low for t in tokens)


# ---------------------------------------------------------------- 스크래핑
ALERT_SEL = ".layer-pop.active, #commonAlert.active, [role=alertdialog]"


def visible_alert_text(page):
    """화면을 덮고 있는 알림/안내 팝업의 문구를 반환 (없으면 None)."""
    from playwright.sync_api import Error as PlaywrightError

    try:
        loc = page.locator(ALERT_SEL).first
        if loc.count() > 0 and loc.is_visible():
            return norm(loc.inner_text(timeout=2000))[:300] or "(문구 없음)"
    except PlaywrightError:
        pass
    return None


def close_alert(page):
    """팝업의 확인/닫기 버튼을 눌러 닫는다. 닫았으면 True."""
    from playwright.sync_api import Error as PlaywrightError

    try:
        btn = page.locator(ALERT_SEL).first.locator("button, a.btn, [class*=close]").first
        if btn.count() > 0:
            btn.click(timeout=3000)
            page.wait_for_timeout(500)
            return visible_alert_text(page) is None
    except PlaywrightError:
        pass
    return False


def save_debug(page, user, pw):
    """실패 순간의 화면/HTML 을 남긴다. 보조 기능이므로 여기서 나는 오류는 원인 예외를 가리지 않도록 삼킨다.

    사이트가 응답하지 않는 상황(로딩 timeout)에서는 스크린샷도 함께 timeout 이 나는데,
    이 함수가 예외를 밖으로 던지면 정작 원인(예: '모든 카테고리 조회에 실패했습니다')이 로그에서 가려진다.
    (2026-12-17 Familynet Alert #85 재실행: Page.goto timeout → 스크린샷 timeout 만 보임)
    """
    from playwright.sync_api import Error as PlaywrightError

    try:
        DEBUG_DIR.mkdir(exist_ok=True)
        # URL 은 브라우저에 묻지 않고 바로 알 수 있으므로 먼저 남긴다(탭이 멈춰도 원인 추적 가능).
        print("실패 당시 URL:", redact(page.url, user, pw))
        page.screenshot(path=str(DEBUG_DIR / "error.png"), full_page=True, timeout=15000)
        (DEBUG_DIR / "error.html").write_text(redact(page.content(), user, pw), encoding="utf-8")
        alert = visible_alert_text(page)
        if alert:
            print("실패 당시 팝업 문구:", redact(alert, user, pw))
    except Exception as e:  # noqa: BLE001 — 디버그 저장 실패가 원인 예외를 대체하지 않도록
        print(f"디버그 자료 저장 실패(무시): {str(e).splitlines()[0][:200]}")


REG_BLOCK_RE = re.compile(r"등재\s*(기간|시간)")


def registration_block_error(alert):
    return RuntimeError(
        "등외급몰이 상품 등재 시간(화·목 00:00~12:00 KST)에는 로그인을 막고 있습니다. "
        f"사이트 안내: {alert} → 등재 시간이 끝난 뒤(12:00 이후) 다시 실행하세요.")


def wait_registration_block(page, tries=5):
    """로그인 화면에 '등재 기간' 차단 팝업이 뜨는지 잠시 기다리며 확인 (뜨면 문구 반환)."""
    for _ in range(tries):
        alert = visible_alert_text(page)
        if alert and REG_BLOCK_RE.search(alert):
            return alert
        page.wait_for_timeout(400)
    return None


def login(page, cfg, user, pw):
    from playwright.sync_api import TimeoutError as PlaywrightTimeout

    base = os.environ.get("FAMILYNET_URL") or cfg["base_url"]
    timeout = cfg.get("timeout_ms", 30000)
    page.goto(cfg.get("login_url") or base, timeout=timeout, wait_until="domcontentloaded")
    settle(page)

    pw_sel = cfg.get("password_selector") or "input[type=password]"
    pw_field = page.locator(pw_sel).first
    if pw_field.count() == 0:
        print("로그인 폼이 보이지 않습니다(이미 로그인된 상태일 수 있음).")
        return
    user_sel = cfg.get("user_selector")
    if user_sel:
        user_field = page.locator(user_sel).first
    else:  # 비밀번호 칸 앞에 있는 첫 텍스트 입력칸
        user_field = page.locator(
            "input[type=text], input[type=email], input:not([type])"
        ).first
    blocked = wait_registration_block(page)
    if blocked:
        raise registration_block_error(blocked)
    user_field.fill(user)
    pw_field.fill(pw)
    alert = visible_alert_text(page)
    if alert:
        print(f"로그인 전 팝업 감지: {redact(alert, user, pw)}")
        print("  → 팝업 닫기", "성공" if close_alert(page) else "실패")
    if cfg.get("submit_selector"):
        try:
            page.locator(cfg["submit_selector"]).first.click(timeout=10000)
        except PlaywrightTimeout:
            raise RuntimeError(
                "로그인 버튼 클릭이 막혔습니다. 팝업: " + (redact(visible_alert_text(page) or "알 수 없음", user, pw)))
    else:
        # 폼을 직접 submit 하지 않는다: GET 폼이면 계정이 URL 쿼리로 노출될 수 있음
        btn = page.get_by_role("button", name=re.compile("로그인|log\\s*in|sign\\s*in", re.I)).first
        if btn.count() == 0:
            btn = page.locator("button[type=submit], input[type=submit]").first
        if btn.count() > 0:
            btn.click()
        else:
            pw_field.press("Enter")
    wait_login_result(page, cfg, pw, pw_sel)


def settle(page, timeout=8000):
    """네트워크가 잠잠해질 때까지 잠시 대기하되, 계속 통신하는 페이지에서는 시간 초과를 무시한다."""
    from playwright.sync_api import TimeoutError as PlaywrightTimeout

    try:
        page.wait_for_load_state("networkidle", timeout=timeout)
    except PlaywrightTimeout:
        pass


def wait_login_result(page, cfg, pw, pw_sel):
    """로그인 처리(AJAX+리다이렉트)가 끝날 때까지 폴링하며 성공/거부/시간초과를 판정한다."""
    from playwright.sync_api import Error as PlaywrightError

    ok_sel = cfg.get("login_success_selector")
    deadline = time.time() + max(cfg.get("timeout_ms", 30000), 30000) / 1000
    shown = set()
    while time.time() < deadline:
        page.wait_for_timeout(500)
        try:
            if pw in page.url or quote(pw, safe="") in page.url or "pswd=" in page.url:
                raise RuntimeError("로그인 폼이 계정 정보를 URL 로 전송했습니다. submit_selector 를 지정하세요.")
            if page.locator("text=일치하지 않습니다 >> visible=true").count() > 0:
                rejected = True
            else:
                rejected = False
                # 로그인 후 뜨는 안내 팝업(예: 상품 등재 기간 안내)은 확인을 눌러 진행한다
                notice = visible_alert_text(page)
                if notice and REG_BLOCK_RE.search(notice):
                    raise registration_block_error(notice)
                if notice:
                    if notice not in shown:
                        shown.add(notice)
                        print(f"안내 팝업: {redact(notice, pw)}")
                    close_alert(page)
                    continue
                if ok_sel:
                    if page.locator(ok_sel).count() > 0:
                        return
                elif page.locator(pw_sel).count() == 0 or not page.locator(pw_sel).first.is_visible():
                    settle(page)
                    return
        except PlaywrightError:
            continue  # 페이지 전환 중 컨텍스트 소멸 → 다시 확인
        if rejected:
            raise RuntimeError(
                "로그인 거부: 사이트가 아이디/비밀번호 불일치를 응답했습니다. "
                "오류 5회 시 당일 접속이 제한되므로, 브라우저에서 직접 로그인되는지 확인 후 재실행하세요.")
    alert = visible_alert_text(page)
    raise RuntimeError("로그인 실패: 제한 시간 내에 로그인이 완료되지 않았습니다."
                       + (f" 팝업: {redact(alert, pw)}" if alert else " 계정/선택자를 확인하세요."))


EXTRACT_JS = """
(sel) => {
  const els = Array.from(document.querySelectorAll(sel));
  // 가장 안쪽 요소만 사용 (중첩 중복 방지)
  const leaf = els.filter(e => !els.some(o => o !== e && e.contains(o)));
  return leaf.map(e => {
    const a = e.querySelector('a[href]');
    const img = e.querySelector('img[src]');
    let image = img ? img.src : null;
    if (!image) {
      for (const n of e.querySelectorAll('*')) {
        const m = (n.getAttribute('style') || '').match(/url\\(["']?([^"')]+)/);
        if (m) { image = new URL(m[1], location.href).href; break; }
      }
    }
    return {
      text: (e.innerText || '').replace(/\\s+/g, ' ').trim(),
      link: a ? a.href : null,
      image,
    };
  }).filter(x => x.text.length > 0);
}
"""


def category_from_title(page):
    """페이지 제목 '세탁건조기 | 삼성 등외급몰' 에서 카테고리명('세탁건조기')을 얻는다."""
    try:
        name = page.title().split("|")[0].strip()
    except Exception:
        return None
    return name if name and name != "등외급몰" else None


def wait_list_ready(page, selector, empty_text, timeout):
    """상품이 나타나거나 '빈 목록' 안내문이 보일 때까지 대기. 'items' | 'empty' | 'timeout' 반환."""
    from playwright.sync_api import Error as PlaywrightError

    deadline = time.time() + timeout / 1000
    while time.time() < deadline:
        try:
            if page.locator(selector).count() > 0:
                page.wait_for_timeout(1000)  # 목록이 모두 그려질 시간
                return "items"
            if page.locator(f"text={empty_text} >> visible=true").count() > 0:
                return "empty"
        except PlaywrightError:
            pass
        page.wait_for_timeout(500)
    return "timeout"


SCRAPE_WARNINGS = []


def load_all(page, selector, more_selector, max_clicks=20):
    """'더보기' 류 버튼이 보이는 동안 눌러서 목록을 끝까지 불러온다. 눌린 횟수 반환."""
    from playwright.sync_api import Error as PlaywrightError

    clicks = 0
    for _ in range(max_clicks):
        try:
            btn = page.locator(more_selector).first
            if btn.count() == 0 or not btn.is_visible():
                break
            before = page.locator(selector).count()
            btn.click(timeout=10000)
            clicks += 1
            for _ in range(20):  # 항목이 늘어날 때까지 최대 약 10초 대기
                page.wait_for_timeout(500)
                if page.locator(selector).count() > before:
                    break
            else:
                break  # 눌러도 늘지 않으면 중단(무한 반복 방지)
        except PlaywrightError:
            break
    return clicks


def site_total(page):
    """페이지에 표시된 '검색 결과 N개' 의 총 개수 (없으면 None)."""
    from playwright.sync_api import Error as PlaywrightError

    try:
        body = page.inner_text("body", timeout=5000)
    except PlaywrightError:
        return None
    nums = [int(n.replace(",", "")) for n in re.findall(r"검색\s*결과\s*([\d,]+)\s*개", body)]
    return max(nums) if nums else None


SCRAPED_OK = set()   # 목록을 정상 조회한 카테고리(빈 목록 포함)
WARN_CATS = set()    # 조회에 실패했거나 일부만 수집된 카테고리(다음 실행의 재등록 판단에서 제외)
CAT_FAILURES = []


def goto_with_retry(page, url, timeout, tries=3):
    """목록 페이지로 이동한다. 이동한 뒤의 page 를 돌려준다(새 탭으로 바뀌었을 수 있음).

    사이트가 응답하지 않으면 30초 timeout 이 두 번 연달아 나는 일이 있었다
    (2026-12-29 Familynet Alert run 52438841719·52479078891: 로그인은 됐는데 목록 3곳 모두
    Page.goto timeout, 이어서 스크린샷도 timeout → 같은 탭이 멈춘 상태).
    같은 탭으로 바로 다시 시도하면 똑같이 막히므로, 재시도할 때는 멈춘 탭을 닫고 같은
    로그인 세션(쿠키 공유)의 새 탭을 열어, 잠시 기다린 뒤 더 긴 제한 시간으로 이동한다.
    """
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import TimeoutError as PlaywrightTimeout

    last = None
    for i in range(tries):
        try:
            page.goto(url, timeout=timeout if i == 0 else timeout * 2, wait_until="domcontentloaded")
            return page
        except PlaywrightTimeout as e:
            last = e
            print(f"  ⚠️ 페이지 이동 지연({i + 1}/{tries}): {url}")
            if i + 1 < tries:
                page = fresh_tab(page)
                page.wait_for_timeout(10000 * (i + 1))
        except PlaywrightError as e:
            # 탭이 멈췄다가 죽은 경우(Target crashed/closed) 도 새 탭으로 다시 시도한다.
            last = e
            print(f"  ⚠️ 페이지 이동 오류({i + 1}/{tries}): {str(e).splitlines()[0][:120]}")
            if i + 1 < tries:
                page = fresh_tab(page)
                page.wait_for_timeout(5000)
    raise last


def fresh_tab(page):
    """같은 브라우저 컨텍스트(로그인 쿠키 유지)에 새 탭을 열고, 응답 없는 기존 탭은 닫는다."""
    new = page.context.new_page()
    try:
        page.close(run_before_unload=False)
    except Exception:  # noqa: BLE001 — 이미 죽은 탭이면 닫기 실패는 무시
        pass
    print("  ↻ 응답 없는 탭을 닫고 새 탭으로 다시 시도합니다")
    return new


def scrape_entry(page, cfg, entry, base, selector, empty_text, timeout):
    url, category = entry["url"], entry.get("category")
    items = []
    if url != page.url:
        page = goto_with_retry(page, urljoin(base, url), timeout)
    for n in range(cfg.get("max_pages", 1)):
        state = wait_list_ready(page, selector, empty_text, timeout)
        more = cfg.get("load_more_selector")
        clicks = load_all(page, selector, more, cfg.get("max_more", 20)) if more and state == "items" else 0
        found = page.evaluate(EXTRACT_JS, selector) if state != "empty" else []
        category = category or category_from_title(page)
        for f in found:
            f["category"] = category
        total = site_total(page)
        print(f"  [{category or '-'}] {page.url} (p{n + 1}) → {len(found)}개"
              + (f" (사이트 표시 총 {total}개)" if total is not None else "")
              + (f", 더보기 {clicks}회" if clicks else "")
              + (" (빈 목록)" if state == "empty" else ""))
        if total is not None and len(found) < total and state != "empty":
            warn = f"[{category or page.url}] 총 {total}개 중 {len(found)}개만 수집"
            SCRAPE_WARNINGS.append(warn)
            WARN_CATS.add(category)
            print(f"  ⚠️ {warn} — load_more_selector/next_page_selector 설정을 확인하세요.")
        if state == "empty":
            break
        if not found:
            raise RuntimeError(
                f"수집 0건: {page.url} 에서 item_selector({selector!r}) 와 일치하는 상품도, "
                f"빈 목록 안내문({empty_text!r})도 찾지 못했습니다. 사이트 구조가 변경되었을 수 있습니다.")
        items.extend(found)
        nxt = cfg.get("next_page_selector")
        if not nxt or page.locator(nxt).count() == 0:
            break
        page.locator(nxt).first.click()
    if category:
        SCRAPED_OK.add(category)
    return items, page


def scrape_items(page, cfg):
    from playwright.sync_api import Error as PlaywrightError

    base = os.environ.get("FAMILYNET_URL") or cfg["base_url"]
    timeout = cfg.get("timeout_ms", 30000)
    entries = cfg.get("list_urls") or [page.url or base]
    selector = cfg.get("item_selector") or "tr, li, article"
    empty_text = cfg.get("empty_text") or "판매 가능한 상품이 없습니다"
    items, failed = [], 0
    for entry in entries:
        entry = {"url": entry} if isinstance(entry, str) else entry
        try:
            found, page = scrape_entry(page, cfg, entry, base, selector, empty_text, timeout)
            items.extend(found)
        except (RuntimeError, PlaywrightError) as e:
            # 재시도 중 새 탭으로 바뀌었으면 다음 카테고리는 지금 열린 탭에서 이어간다.
            open_pages = page.context.pages
            if open_pages and page not in open_pages:
                page = open_pages[-1]
            # 카테고리 하나가 실패해도 나머지는 계속한다(전부 실패하면 아래에서 오류로 처리).
            failed += 1
            name = entry.get("category") or entry["url"]
            msg = f"[{name}] 조회 실패: {str(e).splitlines()[0][:120]}"
            print(f"  ⚠️ {msg}")
            CAT_FAILURES.append(msg)
            WARN_CATS.add(entry.get("category"))
            SCRAPE_WARNINGS.append(msg)
    if entries and failed == len(entries):
        raise RuntimeError("모든 카테고리 조회에 실패했습니다: " + "; ".join(CAT_FAILURES)[:400])
    uniq, seen = [], set()
    for it in items:
        k = (it.get("category"), it.get("link") or it["text"])
        if k not in seen:
            seen.add(k)
            uniq.append(it)
    return uniq, page


# ---------------------------------------------------------------- 카테고리 메뉴 탐색/병합
DISCOVER_JS = r"""
() => {
  const out = new Map();
  const PATH = /^\/[^\/]+\/all-[^\/]+\/?$/;
  for (const a of document.querySelectorAll('a, button, [onclick]')) {
    const cand = [a.getAttribute('href') || ''];
    const oc = a.getAttribute('onclick') || '';
    const m = oc.match(/(?:window\.open\(|location\.href\s*=\s*)\s*['"]([^'"]+)['"]/);
    if (m) cand.push(m[1]);
    for (const raw of cand) {
      let u; try { u = new URL(raw, location.href); } catch { continue; }
      if (u.origin !== location.origin || !PATH.test(u.pathname)) continue;
      const name = (a.textContent || a.getAttribute('title') || a.querySelector('img')?.alt || '').replace(/\s+/g, ' ').trim();
      if (!name || name.length > 30) continue;
      const key = u.origin + u.pathname.replace(/\/?$/, '/');
      if (!out.has(key)) out.set(key, name);
    }
  }
  return [...out].map(([url, name]) => ({ url, name }));
}
"""


def discover_categories(page, cfg):
    """로그인된 상태에서 홈의 메뉴(href 또는 onclick 의 /<분류>/all-<분류>/ 주소)를 읽어 하위 카테고리 후보를 돌려준다.
    하위 메뉴가 클릭해야 펼쳐지는 구조일 수 있어, 상위 메뉴 버튼을 차례로 눌러 펼친 뒤 다시 읽는다."""
    base = os.environ.get("FAMILYNET_URL") or cfg["base_url"]
    page.goto(base, timeout=cfg.get("timeout_ms", 30000), wait_until="domcontentloaded")
    settle(page)
    found = {f["url"]: f for f in page.evaluate(DISCOVER_JS)}
    tops = page.locator("a.item__button, button.item__button")
    for i in range(min(tops.count(), 12)):   # 상위 메뉴를 하나씩 눌러 하위 메뉴를 펼침(페이지 이동 없음)
        try:
            tops.nth(i).click(timeout=3000)
            page.wait_for_timeout(300)
            for f in page.evaluate(DISCOVER_JS):
                found.setdefault(f["url"], f)
        except Exception:  # noqa: BLE001  보조 기능: 한 메뉴가 안 눌려도 계속
            continue
    found = list(found.values())
    print(f"카테고리 메뉴 탐색: 링크 {len(found)}개")
    for f in found:
        print(f"  - {f['name']} → {f['url']}")
    return found


def _nk(name):
    return re.sub(r"[\s/]+", "", name or "").lower()


def build_catalog(seed, discovered, prev):
    """기본 목록(seed) + 이전 결과(prev) + 이번 탐색(discovered)을 합쳐 웹앱용 카테고리 목록을 만든다."""
    disc_by_name = {}
    for d in discovered:
        disc_by_name.setdefault(_nk(d["name"]), d)
    prev_url = {}
    for g in (prev or {}).get("groups", []):
        for sub in g.get("subs", []):
            if sub.get("url"):
                prev_url[_nk(sub["name"])] = sub["url"]
    used, groups = set(), []
    for g in seed.get("groups", []):
        subs = []
        for sub in g.get("subs", []):
            nm = sub["name"]
            hit = disc_by_name.get(_nk(nm)) or next(
                (disc_by_name[k] for k in (_nk(x) for x in nm.split("/")) if len(nm.split("/")) > 1 and k in disc_by_name), None)
            url = (hit or {}).get("url") or sub.get("url") or prev_url.get(_nk(nm))
            if url:
                used.add(url)
            subs.append({"name": nm, "url": url})
        groups.append({"name": g["name"], "subs": subs})
    extra = [{"name": d["name"], "url": d["url"]} for d in discovered if d["url"] not in used]
    if extra:
        groups.append({"name": "신규 발견", "subs": extra})
    return {"updated_at": datetime.now(KST).strftime("%Y-%m-%d %H:%M KST"), "groups": groups}


def write_catalog(discovered):
    seed = load_json(CAT_SEED, {"groups": []})
    cat = build_catalog(seed, discovered, load_json(CATALOG, {}))
    CATALOG.write_text(json.dumps(cat, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    n = sum(len(g["subs"]) for g in cat["groups"])
    miss = [s["name"] for g in cat["groups"] for s in g["subs"] if not s["url"]]
    print(f"카테고리 목록 저장: 하위 {n}개" + (f", URL 미확인 {len(miss)}개 ({', '.join(miss)})" if miss else ""))
    return cat


def watched_targets(cat, watch):
    """체크한 하위 카테고리 → [{url, category}] (URL 을 모르는 항목은 경고만)."""
    by = {s["name"]: s.get("url") for g in cat.get("groups", []) for s in g.get("subs", [])}
    targets = []
    for name in watch:
        if by.get(name):
            targets.append({"url": by[name], "category": name})
        else:
            msg = f"[{name}] 사이트에서 URL 을 찾지 못해 건너뜀(메뉴 변경/미탐색)"
            print(f"  ⚠️ {msg}")
            SCRAPE_WARNINGS.append(msg)
    return targets


def redact(text, *secrets):
    """디버그 출력에서 계정/비밀번호(원문·URL 인코딩 포함)를 가린다."""
    for sec in secrets:
        for v in {sec, quote(sec, safe=""), quote(sec), quote(sec, safe="!~*'()")}:
            if v:
                text = text.replace(v, "***")
    return text


DISCOVERED = []


def run_scrape(cfg, user, pw, discover_only=False):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(
            args=["--no-sandbox"],
            executable_path=os.environ.get("CHROMIUM_PATH") or None,
        )
        page = browser.new_context(locale="ko-KR").new_page()
        try:
            login(page, cfg, user, pw)
            if discover_only:
                return discover_categories(page, cfg)
            items, page = scrape_items(page, cfg)
            try:   # 메뉴 탐색은 보조 기능: 실패해도 알림 실행은 계속
                DISCOVERED.extend(discover_categories(page, cfg))
            except Exception as e:  # noqa: BLE001
                print(f"카테고리 메뉴 탐색 실패(무시): {str(e).splitlines()[0][:120]}")
            return items
        except Exception:
            # 재시도 중 탭이 바뀌었을 수 있으므로 지금 열려 있는 마지막 탭을 기록한다.
            open_pages = page.context.pages
            save_debug(open_pages[-1] if open_pages else page, user, pw)
            raise
        finally:
            browser.close()


# ---------------------------------------------------------------- 메일
def build_html(matches, checked_at):
    """카테고리별로 묶은 목록. 신규(is_new) 물품은 '🆕 신규' 표시와 강조 배경으로 구분한다."""
    td = 'style="padding:8px;border:1px solid #ddd;vertical-align:top"'
    order, groups = [], {}
    for m in matches:
        c = m.get("category") or "기타"
        if c not in groups:
            groups[c] = []
            order.append(c)
        groups[c].append(m)
    n_new = sum(1 for m in matches if m.get("is_new"))
    blocks = []
    for c in order:
        items = sorted(groups[c], key=lambda m: not m.get("is_new"))   # 신규를 위로(나머지는 기존 순서 유지)
        rows = []
        for m in items:
            link = (f'<a href="{html.escape(m["link"])}">바로가기</a>' if m.get("link") else "-")
            img = (f'<img src="{html.escape(m["image"])}" width="80">' if m.get("image") else "")
            new = bool(m.get("is_new"))
            tag = ('<b style="color:#d93025">🆕 신규</b>' + (' <small style="color:#667085">재등록</small>' if m.get("relisted") else "") if new else '<span style="color:#667085">판매 중</span>')
            bg = ' style="background:#fff8e1"' if new else ""
            rows.append(
                f"<tr{bg}><td {td}>{tag}</td><td {td}>{img}</td>"
                f'<td {td}>{html.escape(m["text"])}</td><td {td}>{link}</td></tr>')
        cn = sum(1 for m in items if m.get("is_new"))
        blocks.append(
            f'<h3 style="margin:18px 0 6px">{html.escape(c)} <small style="font-weight:normal;color:#667085">'
            f'총 {len(items)}건' + (f' · 신규 {cn}건' if cn else '') + '</small></h3>'
            '<table style="border-collapse:collapse;font-size:14px">'
            "<tr><th>구분</th><th>이미지</th><th>물품 정보</th><th>링크</th></tr>"
            + "".join(rows) + "</table>")
    head = (f"신규 {n_new}건 포함 · 판매 중 {len(matches)}건" if n_new else f"판매 중 {len(matches)}건 (신규 없음)")
    return (
        '<div style="font-family:sans-serif">'
        f"<h2>🛒 등외급몰 {head}</h2>"
        f"<p>확인 시각: {checked_at}<br>"
        "<small>🆕 신규 = 지난 확인 이후 새로 올라온(또는 다시 올라온) 물품 · 판매 중 = 이미 올라와 있고 아직 남아 있는 물품. "
        "다른 분이 구매하면 재고가 바로 없어질 수 있으니 구매 전에 사이트에서 확인하세요.</small></p>"
        + "".join(blocks)
        + "</div>"
    )


ISSUE_DIR = ROOT / "issue_out"
WEEKDAYS = ["월", "화", "수", "목", "금", "토", "일"]
ISSUE_BODY_LIMIT = 60000   # GitHub 본문 한도(65,536자)보다 여유 있게


def _md(text):
    """마크다운 표 셀용 이스케이프(HTML 태그 무력화, 파이프/개행 제거)."""
    return html.escape(" ".join(str(text or "").split()), quote=False).replace("|", "\\|")


def build_markdown(matches, checked_at):
    """메일과 같은 내용을 GitHub 이슈용 마크다운으로: 카테고리별 표, 신규는 🆕 신규."""
    order, groups = [], {}
    for m in matches:
        c = m.get("category") or "기타"
        if c not in groups:
            groups[c], _ = [], order.append(c)
        groups[c].append(m)
    n_new = sum(1 for m in matches if m.get("is_new"))
    out = [f"확인 시각: {checked_at}", "",
           "> 🆕 신규 = 지난 확인 이후 새로 올라온 물품 · 판매 중 = 이미 올라와 있고 아직 남아 있는 물품. "
           "다른 분이 구매하면 재고가 바로 없어질 수 있으니 구매 전에 사이트에서 확인하세요.", ""]
    for c in order:
        items = sorted(groups[c], key=lambda m: not m.get("is_new"))
        cn = sum(1 for m in items if m.get("is_new"))
        out += [f"### {_md(c)} — 총 {len(items)}건" + (f" · 신규 {cn}건" if cn else ""), "",
                "| 구분 | 이미지 | 상품 | 직원가 | 링크 |", "|---|---|---|---|---|"]
        for m in items:
            t = re.match(r"^(.*?)\s*([\d,]{4,})\s*원\s*(?:구매하기)?\s*(.*)$", m["text"] or "")
            title, price = (t.group(1), t.group(2) + "원") if t else (m["text"], "-")
            img = (f'<img src="{html.escape(m["image"])}" width="64">' if (m.get("image") or "").startswith("http") else "")
            link = f'[바로가기]({m["link"]})' if (m.get("link") or "").startswith("http") else "-"
            tag = ("**🆕 신규**" + (" (재등록)" if m.get("relisted") else "")) if m.get("is_new") else "판매 중"
            out.append(f"| {tag} | {img} | {_md(title)[:140]} | {price} | {link} |")
        out.append("")
    body = "\n".join(out)
    if len(body) > ISSUE_BODY_LIMIT:
        body = body[:ISSUE_BODY_LIMIT].rsplit("\n", 1)[0] + "\n\n… (길이 제한으로 일부 생략되었습니다. 전체 목록은 웹앱 확인 결과 페이지를 보세요.)"
    return body, n_new


def write_issue_files(found, new, now, today_s):
    """메일 발송 뒤 워크플로의 'Post GitHub issue' 단계가 읽을 파일을 만든다(저장소에 커밋되지 않음)."""
    body, n_new = build_markdown(found, now)
    wd = WEEKDAYS[datetime.strptime(today_s, "%Y-%m-%d").weekday()]
    meta = {"date": today_s, "title": f"{today_s}({wd}) 신규 {n_new}건 · 판매 중 {len(found)}건",
            "new": n_new, "total": len(found), "checked_at": now}
    ISSUE_DIR.mkdir(exist_ok=True)
    (ISSUE_DIR / "body.md").write_text(body, encoding="utf-8")
    (ISSUE_DIR / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


def send_mail(subject, html_body):
    mail = load_json(MAIL_CFG, {})
    password = os.environ.get("GMAIL_APP_PASSWORD")
    if not password:
        raise RuntimeError("GMAIL_APP_PASSWORD 가 설정되지 않았습니다.")
    recipients = mail.get("email_to") or [mail["smtp_user"]]
    # 웹앱에서 지정한 수신 주소가 있으면 우선 사용
    extra = load_json(KEYWORDS, {}).get("notify_email")
    if extra:
        valid = [r for r in re.split(r"[,;\s]+", extra) if EMAIL_RE.match(r)]
        if valid:
            recipients = valid
        else:
            print(f"경고: 웹앱 수신 이메일 '{extra}' 가 올바르지 않아 config/email.json 값을 사용합니다.")
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = mail.get("email_from") or mail["smtp_user"]
    msg["To"] = ", ".join(recipients)
    msg.attach(MIMEText(html_body, "html", "utf-8"))
    with smtplib.SMTP(mail.get("smtp_host", "smtp.gmail.com"), mail.get("smtp_port", 587), timeout=30) as s:
        s.starttls()
        s.login(mail["smtp_user"], password)
        s.sendmail(msg["From"], recipients, msg.as_string())
    print(f"메일 발송 완료 → {', '.join(recipients)}")


# ---------------------------------------------------------------- 메인
INSPECT_JS = """
() => {
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const clip = (t, n) => (t || '').replace(/\\s+/g, ' ').trim().slice(0, n);
  const pag = Array.from(document.querySelectorAll(
    '[class*="pagin" i], [class*="paging" i], [id*="pagin" i], [id*="paging" i], nav[aria-label*="page" i]'))
    .filter(e => !String(e.className).includes('swiper') && !e.closest('[class*="swiper"]'));
  const more = Array.from(document.querySelectorAll('button, a')).filter(e =>
    /더\\s*보기|load\\s*more|show\\s*more|다음|next/i.test((e.innerText || '') + ' ' + (e.getAttribute('aria-label') || '')) && vis(e));
  const total = Array.from(document.querySelectorAll('*')).filter(e =>
    e.children.length < 4 && /검색\\s*결과\\s*[\\d,]+\\s*개|총\\s*[\\d,]+\\s*개/.test(e.innerText || '')).map(e => clip(e.innerText, 60));
  return {
    pagination: pag.map(e => ({tag: e.tagName, id: e.id, cls: String(e.className), visible: vis(e),
                               text: clip(e.innerText, 120), html: clip(e.outerHTML, 700)})),
    more_buttons: more.map(e => ({tag: e.tagName, cls: String(e.className), text: clip(e.innerText, 40), html: clip(e.outerHTML, 300)})),
    total_texts: [...new Set(total)].slice(0, 5),
    category_links: [...new Set(Array.from(document.querySelectorAll('a[href]'))
      .filter(a => a.getAttribute('href').includes('/all-'))
      .map(a => clip(a.innerText, 30) + ' -> ' + a.getAttribute('href')))].slice(0, 60),
    page_height: document.documentElement.scrollHeight,
  };
}
"""


def run_inspect(cfg, user, pw):
    """읽기 전용 점검: 각 목록 페이지의 페이지 번호/더보기 구조와 총 개수 문구를 출력하고 스크린샷을 남긴다."""
    from playwright.sync_api import sync_playwright

    base = os.environ.get("FAMILYNET_URL") or cfg["base_url"]
    timeout = cfg.get("timeout_ms", 30000)
    selector = cfg.get("item_selector") or "tr, li, article"
    empty_text = cfg.get("empty_text") or "판매 가능한 상품이 없습니다"
    DEBUG_DIR.mkdir(exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--no-sandbox"], executable_path=os.environ.get("CHROMIUM_PATH") or None)
        page = browser.new_context(locale="ko-KR", viewport={"width": 1280, "height": 900}).new_page()
        try:
            login(page, cfg, user, pw)
            DEBUG_DIR.mkdir(exist_ok=True)
            for i, entry in enumerate(cfg.get("list_urls") or []):
                entry = {"url": entry} if isinstance(entry, str) else entry
                page.goto(urljoin(base, entry["url"]), timeout=timeout, wait_until="domcontentloaded")
                state = wait_list_ready(page, selector, empty_text, timeout)
                info = page.evaluate(INSPECT_JS)
                info["items_on_page"] = page.locator(selector).count()
                info["state"] = state
                print(f"=== 점검 [{entry.get('category') or '-'}] {page.url}")
                print(redact(json.dumps(info, ensure_ascii=False, indent=1), user, pw))
                page.screenshot(path=str(DEBUG_DIR / f"inspect-{i}.png"), full_page=True)
        except Exception:
            save_debug(page, user, pw)
            raise
        finally:
            browser.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--test-email", action="store_true")
    ap.add_argument("--inspect", action="store_true",
                    help="읽기 전용: 목록 페이지의 페이지 번호/더보기 구조와 총 개수 문구를 출력")
    ap.add_argument("--discover", action="store_true",
                    help="읽기 전용: 로그인 후 사이트 메뉴에서 하위 카테고리 URL 을 찾아 docs/data/categories.json 갱신")
    ap.add_argument("--all-categories", action="store_true",
                    help="읽기 전용 점검: 체크 여부와 무관하게 모든 하위 카테고리를 조회(메일/상태 저장 없음, --dry-run 강제)")
    ap.add_argument("--force-mail", action="store_true",
                    help="오늘 이미 발송했어도 다시 발송(오늘 처음 올라온 물품을 신규로 표시). 실제 실행 모드에서만 의미 있음")
    ap.add_argument("--baseline", action="store_true",
                    help="현재 일치 물품을 '이미 본 것'으로만 기록하고 메일은 보내지 않음")
    ap.add_argument("--categories", default=os.environ.get("BASELINE_CATEGORIES", ""),
                    help="--baseline 과 함께 사용: 기준선 처리할 카테고리(쉼표 구분). 비우면 전체")
    ap.add_argument("--preview-mail", action="store_true",
                    help="현재 일치 물품 최대 3건을 미리보기 메일로 발송 (상태 저장 안 함)")
    args = ap.parse_args()
    now = datetime.now(KST).strftime("%Y-%m-%d %H:%M KST")

    if args.test_email:
        send_mail("[등외급몰 알림] 테스트 메일", f"<p>SMTP 설정이 정상입니다. ({now})</p>")
        return 0

    if args.inspect:
        user, pw = (os.environ.get("FAMILYNET_ID") or "").strip(), (os.environ.get("FAMILYNET_PW") or "").strip()
        if not user or not pw:
            print("FAMILYNET_ID / FAMILYNET_PW 가 설정되지 않았습니다.", file=sys.stderr)
            return 1
        run_inspect(load_json(SITE_CFG, {}), user, pw)
        return 0

    mail_days = {int(x) for x in os.environ.get("MAIL_WEEKDAYS", "1,3").split(",") if x.strip().isdigit()}   # 월=0 … 화=1, 목=3
    real_run = not (args.dry_run or args.test_email or args.inspect or args.baseline or args.preview_mail
                    or args.discover or args.all_categories)
    if real_run and os.environ.get("GITHUB_EVENT_NAME") == "schedule" and datetime.now(KST).weekday() not in mail_days:
        print("예약 실행이지만 화·목이 아니어서 확인/메일을 건너뜁니다.")
        return 0
    if args.all_categories:
        args.dry_run = True
    kwdata = load_json(KEYWORDS, {})
    keywords = [k.strip() for k in kwdata.get("keywords", []) if k.strip()]
    # 웹앱 '카테고리' 메뉴에서 체크한 하위 카테고리. 키가 없으면(구버전) site.json 의 list_urls 를 그대로 사용.
    watch = None
    if args.all_categories:
        cat0 = load_json(CATALOG, load_json(CAT_SEED, {"groups": []}))
        watch = [sub["name"] for g in cat0.get("groups", []) for sub in g.get("subs", [])]
    elif "watch_categories" in kwdata:
        watch = [w.strip() for w in kwdata.get("watch_categories") or [] if isinstance(w, str) and w.strip()]
    if not keywords and not watch and not args.discover:
        print("등록된 키워드/카테고리가 없습니다. docs 웹앱에서 추가하세요.")
        return 0

    user, pw = (os.environ.get("FAMILYNET_ID") or "").strip(), (os.environ.get("FAMILYNET_PW") or "").strip()
    if not user or not pw:
        print("FAMILYNET_ID / FAMILYNET_PW 가 설정되지 않았습니다.", file=sys.stderr)
        return 1

    cfg = load_json(SITE_CFG, {})
    if args.discover:
        write_catalog(run_scrape(cfg, user, pw, discover_only=True))
        return 0
    legacy_cats = {(e.get("category") if isinstance(e, dict) else None) for e in cfg.get("list_urls") or []} - {None}
    if watch is not None:
        catalog = load_json(CATALOG, load_json(CAT_SEED, {"groups": []}))
        cfg = {**cfg, "list_urls": watched_targets(catalog, watch)}
        if not cfg["list_urls"]:
            print("체크한 카테고리 중 조회할 URL 이 있는 항목이 없습니다.")
            return 0
    items = run_scrape(cfg, user, pw)
    if DISCOVERED and not args.dry_run:   # 메뉴가 바뀌었는지 매 실행마다 갱신(웹앱 목록용)
        write_catalog(DISCOVERED)
    print(f"수집한 항목 {len(items)}개, 키워드 {len(keywords)}개, 체크한 카테고리 {len(watch) if watch is not None else '-'}개")

    seen_state = load_json(SEEN, {})
    mailed_date = seen_state.get("mailed_date")
    seen = set(seen_state.get("seen", []))
    baselined = set(seen_state["baselined_categories"]) if "baselined_categories" in seen_state else set(legacy_cats)
    watch_set = set(watch or [])
    found, new, found_keys = [], [], set()
    for it in items:
        if it.get("category") in watch_set:
            # 체크한 카테고리의 물품은 키워드와 무관하게 모두 대상(한 물품당 한 건)
            kws = [it["category"]]
        else:
            kws = [k for k in keywords]
        for kw in kws:
            if kw not in watch_set and not matches_keyword(f'{it.get("category") or ""} {it["text"]}', kw):
                continue
            key = hashlib.sha1(f'{kw}|{norm(it["text"])}|{it.get("link")}'.encode()).hexdigest()
            if key in found_keys:  # 같은 상품이 여러 카테고리에 있어도 한 번만
                continue
            found_keys.add(key)
            rec = {"keyword": kw, "category": it.get("category"), "text": it["text"][:300],
                   "link": it.get("link"), "image": it.get("image"), "key": key}
            found.append(rec)
            if key not in seen:
                new.append(rec)

    # 재등록: 예전에 본 물품이라도 '직전 확인에는 없었다가 이번에 다시 나타난' 물품은 신규로 본다
    # (팔려서 사라졌다가 재고가 다시 등록된 경우). 직전 확인에서 실패/일부 수집이었거나 비어 있던 카테고리는 판단하지 않는다.
    if not args.baseline:
        prev_latest = load_json(LATEST, {})
        prev_by_cat, prev_warn = {}, set(prev_latest.get("warn_categories", []))
        for pm in prev_latest.get("matches", []):
            if pm.get("category") not in prev_warn:   # 직전 확인에서 실패/일부 수집이었던 카테고리는 판단 제외
                prev_by_cat.setdefault(pm.get("category"), set()).add(pm.get("link"))
        new_keys0 = {r["key"] for r in new}
        for r in found:
            if (r["key"] in seen and r["key"] not in new_keys0 and r.get("link")
                    and prev_by_cat.get(r["category"]) and r["link"] not in prev_by_cat[r["category"]]):
                r["relisted"] = True
                new.append(r)
        if any(r.get("relisted") for r in new):
            print(f"재등록(예전에 본 물품이 다시 올라옴) {sum(1 for r in new if r.get('relisted'))}건을 신규로 처리")

    # 새로 체크한 카테고리는 처음 한 번 '이미 본 것'으로만 기록(기존 물품이 한꺼번에 메일로 오지 않도록)
    first_cats = (watch_set & SCRAPED_OK) - baselined
    silent = [r for r in new if r["category"] in first_cats]
    if silent and not args.dry_run and not args.baseline and not args.preview_mail:
        silent_keys = {r["key"] for r in silent}
        new = [r for r in new if r["key"] not in silent_keys]
        seen.update(silent_keys)
        print(f"새로 체크한 카테고리 {sorted(first_cats)}: 기존 물품 {len(silent)}건은 기준선으로만 저장(메일 없음)")
    if not args.dry_run and not args.preview_mail:
        baselined |= (first_cats if not args.baseline else (watch_set & SCRAPED_OK))
    status = f"정상 (수집 {len(items)}건, 일치 {len(found)}건, 신규 {len(new)}건)"
    if SCRAPE_WARNINGS:
        status = status.replace("정상", "주의", 1) + " ⚠️ " + "; ".join(SCRAPE_WARNINGS)
    print(status)
    if args.dry_run:
        print(json.dumps(new, ensure_ascii=False, indent=2))
        return 0

    if args.preview_mail:
        if not found:
            print("일치하는 물품이 없어 미리보기 메일을 보내지 않습니다.")
            return 0
        sample = found[:3]
        send_mail(f"[등외급몰 미리보기] 일치 물품 {len(found)}건 중 {len(sample)}건 (테스트)",
                  build_html(sample, now))
        return 0  # 상태(seen/latest)는 저장하지 않는다

    if args.baseline:
        cats = {c.strip() for c in args.categories.split(",") if c.strip()}
        targets = [r for r in found if not cats or r["category"] in cats]
        seen.update(r["key"] for r in targets)
        left = len([r for r in found if r["key"] not in seen])
        status += (f" → 기준선 저장 {len(targets)}건"
                   + (f" ({', '.join(sorted(cats))})" if cats else "")
                   + f", 신규로 남김 {left}건, 메일 미발송")
        print(status)
    elif found:
        # 화·목 알림: 신규 + 아직 판매 중인 기존 물품을 한 통에 정리. 하루 한 번(신규가 더 생기면 추가 발송).
        today_s = datetime.now(KST).strftime("%Y-%m-%d")
        if seen_state.get("mailed_date") == today_s and not new and not args.force_mail:
            print(f"오늘({today_s}) 이미 알림을 보냈고 새 물품이 없어 메일을 건너뜁니다.")
        else:
            new_now = {r["key"] for r in new}
            if args.force_mail:   # 재발송: 오늘 처음 확인된(최초 확인일=오늘) 물품도 신규로 표시
                first_by_link = {m.get("link"): m.get("first_seen") for m in load_json(LATEST, {}).get("matches", [])}
                new_now |= {r["key"] for r in found if first_by_link.get(r["link"]) == today_s}
            for r in found:
                r["is_new"] = r["key"] in new_now
            send_mail(f"[등외급몰] 신규 {len(new_now)}건 · 판매 중 {len(found)}건" if new_now
                      else f"[등외급몰] 판매 중 {len(found)}건 (신규 없음)", build_html(found, now))
            seen.update(r["key"] for r in new)
            mailed_date = today_s
            try:   # 이슈 기록은 보조 기능: 실패해도 메일/상태 저장에는 영향 없음
                write_issue_files(found, new, now, today_s)
            except Exception as e:  # noqa: BLE001
                print(f"이슈 기록용 파일 생성 실패(무시): {e}")

    # 게시판용 부가 정보: 최초 확인일(이전 기록 유지)과 이번 실행에서의 신규 여부
    prev_seen = {m.get("link"): m.get("first_seen") for m in load_json(LATEST, {}).get("matches", [])}
    today = datetime.now(KST).strftime("%Y-%m-%d")
    new_keys = ({r["key"] for r in found if r["key"] not in seen} if args.baseline
                else {r["key"] for r in new})
    for r in found:
        r["first_seen"] = prev_seen.get(r["link"]) or today
        r["is_new"] = r["key"] in new_keys

    SEEN.write_text(json.dumps({"seen": sorted(seen), "baselined_categories": sorted(baselined),
                                **({"mailed_date": mailed_date} if mailed_date else {})},
                               ensure_ascii=False, indent=1), encoding="utf-8")
    LATEST.write_text(json.dumps(
        {"checked_at": now, "status": status, "warn_categories": sorted(c for c in WARN_CATS if c),
         "matches": [{k: v for k, v in r.items() if k != "key"} for r in found]},
        ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
