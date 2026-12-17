#!/usr/bin/env python3
"""
eCourts order fetcher  (semi-automated, personal use)
-----------------------------------------------------
You type the captcha once per case. The script then:
  * opens every order / judgment in the case,
  * saves each PDF as  ecourts_data/<CNR>/<CNR>_<date>_<n>.pdf,
  * remembers what it has already saved, and
  * tells you which orders are NEW since the last run
    (optionally as a phone push via ntfy.sh).

Setup (once):
    pip install playwright
    python -m playwright install chromium

Run:
    python ecourts_orders.py                 # uses cases.txt
    python ecourts_orders.py --no-history    # skip the Case History PDFs
    python ecourts_orders.py --ntfy my-secret-topic   # phone notification
"""
import argparse
import html as htmlmod
import json
import re
import sys
import threading
import urllib.request
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

HOME = "https://services.ecourts.gov.in/ecourtindia_v6/"
BASE = Path(__file__).resolve().parent
DATA = BASE / "ecourts_data"
STATE_FILE = DATA / "state.json"
DEBUG = DATA / "debug"

# Text that only appears once the case details have loaded (need 2+ to match).
RESULT_MARKERS = ["first hearing date", "next hearing date", "decision date",
                  "petitioner and advocate", "respondent and advocate", "case history",
                  "registration date", "filing date", "nature of disposal", "case stage"]
CAPTCHA_ERRORS = ["invalid captcha", "captcha mismatch", "incorrect captcha", "wrong captcha",
                  "captcha is invalid", "captcha does not match"]
NOT_FOUND = ["does not exist", "not exists", "record not found", "no record", "invalid cnr"]


# Pressing Enter in the terminal tells the script "results are showing, carry on".
ENTER = threading.Event()


def _listen_for_enter():
    while True:
        try:
            input()
        except EOFError:
            return
        ENTER.set()


# ---------------------------------------------------------------- helpers
def load_cases(path):
    cases = []
    for raw in Path(path).read_text(encoding="utf-8-sig").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split(maxsplit=1)
        cnr = parts[0].upper()
        label = parts[1].strip() if len(parts) > 1 else ""
        if not re.fullmatch(r"[A-Z]{4}\d{12}", cnr):
            print(f"  ! Skipping '{cnr}' - a CNR is 16 characters, e.g. ABCD010012342024")
            continue
        cases.append((cnr, label))
    return cases


def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {}


def save_state(state):
    DATA.mkdir(exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def norm(text):
    return re.sub(r"\s+", " ", text or "").strip()


def file_stub(cnr, row_text, i):
    m = re.search(r"(\d{2})[-/.](\d{2})[-/.](\d{4})", row_text)
    date = f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else "nodate"
    n = re.match(r"\s*(\d+)", row_text)
    num = n.group(1) if n else str(i + 1)
    return f"{cnr}_{date}_{num}"


def notify(topic, title, message):
    if not topic:
        return
    try:
        req = urllib.request.Request(
            f"https://ntfy.sh/{topic}", data=message.encode("utf-8"),
            headers={"Title": title.encode("ascii", "ignore").decode()})
        urllib.request.urlopen(req, timeout=15)
    except Exception as e:  # notification is a bonus, never fatal
        print(f"  ! Could not send ntfy notification: {e}")


def body_text(page):
    try:
        return page.evaluate("() => document.body.innerText") or ""
    except Exception:
        return ""


# ---------------------------------------------------------------- page actions
def fill_first(page, selectors, value=None, focus=False):
    for sel in selectors:
        loc = page.locator(sel)
        try:
            if loc.count() and loc.first.is_visible():
                if value is not None:
                    loc.first.fill(value)
                if focus:
                    loc.first.focus()
                return True
        except Exception:
            continue
    return False


def open_case(page, cnr):
    """Load the CNR form, fill the CNR, wait for the human to solve the captcha."""
    page.goto(HOME, wait_until="domcontentloaded")
    page.wait_for_timeout(1000)
    filled = fill_first(page, ["#cino", "input[name='cino']", "input[id*='cnr' i]",
                               "input[name*='cnr' i]", "input[placeholder*='CNR' i]"], cnr)
    if not filled:
        print(f"    Couldn't find the CNR box - please paste {cnr} into it yourself.")
    fill_first(page, ["#fcaptcha_code", "input[name*='captcha' i]", "input[id*='captcha' i]"],
               focus=True)

    print("    -> Type the captcha in the browser and click Search (3 min limit).")
    print("       If the case details show but nothing happens here, press Enter in this window.")
    manual = ENTER
    manual.clear()

    deadline = datetime.now().timestamp() + 180
    last_warn = ""
    while datetime.now().timestamp() < deadline:
        page.wait_for_timeout(1000)
        if manual.is_set():
            page.wait_for_timeout(1000)
            return "ok"
        low = body_text(page).lower()
        if sum(m in low for m in RESULT_MARKERS) >= 2:
            page.wait_for_timeout(2000)  # let the tables finish loading
            return "ok"
        if any(e in low for e in NOT_FOUND):
            return "notfound"
        err = next((e for e in CAPTCHA_ERRORS if e in low), "")
        if err and err != last_warn:
            print("    The site says the captcha was wrong - type the new one and search again.")
        last_warn = err
    return "timeout"


def tag_links(page, header_words, attr):
    """Mark the links in tables whose header mentions any of header_words.
    Returns [{i, text}] so we can click them one by one."""
    return page.evaluate(
        """([words, attr]) => {
            const out = []; let i = 0;
            const tables = [...document.querySelectorAll('table')].filter(t => {
                if (!t.offsetParent) return false;               // hidden
                const head = (t.querySelector('thead, tr') || t).innerText.toLowerCase();
                return words.some(w => head.includes(w));
            });
            for (const t of tables) for (const row of t.querySelectorAll('tr')) {
                const a = row.querySelector('a');
                if (!a) continue;
                a.setAttribute(attr, String(i));
                out.push({i, text: row.innerText.replace(/\\s+/g, ' ').trim()});
                i++;
            }
            return out;
        }""", [header_words, attr])


def close_popups(page, context):
    for p in context.pages:
        if p is not page:
            try:
                p.close()
            except Exception:
                pass
    for sel in [".modal.show .btn-close", ".modal.show .close",
                ".modal.show [data-bs-dismiss='modal']", ".modal.show [data-dismiss='modal']",
                ".modal.show button:has-text('Close')", ".modal[style*='block'] .close"]:
        loc = page.locator(sel)
        try:
            if loc.count() and loc.first.is_visible():
                loc.first.click(timeout=2000)
                page.wait_for_timeout(500)
                return
        except Exception:
            continue
    page.keyboard.press("Escape")
    page.wait_for_timeout(500)


def is_pdf(resp):
    ctype = resp.headers.get("content-type", "").lower()
    return "pdf" in ctype or resp.url.lower().split("?")[0].endswith(".pdf")


def grab_pdf(page, context, idx):
    link = page.locator(f"a[data-ecf-order='{idx}']")
    body = None
    try:
        with context.expect_event("response", predicate=is_pdf, timeout=30000) as info:
            link.click()
        body = info.value.body()
    except PWTimeout:
        pass
    except Exception:
        pass
    if not body:  # fall back: PDF shown in an iframe/object inside the viewer
        src = page.evaluate("""() => {
            const el = [...document.querySelectorAll('iframe, object, embed')]
                .find(e => (e.src || e.data || '').toLowerCase().includes('pdf'));
            return el ? (el.src || el.data) : null; }""")
        if src:
            r = page.request.get(src)
            if r.ok:
                body = r.body()
    close_popups(page, context)
    return body if body and body[:4] == b"%PDF" else None


# ---- Case History -> "Daily Status" pages ---------------------------------
# Clicking a "Business on Date" link swaps the page to a "Daily Status" view;
# the site's own blue Back button returns to the case. We use that button,
# never the browser's back button.

CAPTURE_JS = """() => {
  const vis = e => !!(e.offsetParent || e.getClientRects().length);
  const c = [...document.querySelectorAll('div, section, form, td')].filter(e =>
      vis(e) && /daily status/i.test(e.innerText) && /business/i.test(e.innerText));
  if (!c.length) return null;
  c.sort((a, b) => a.innerText.length - b.innerText.length);
  return {html: c[0].outerHTML, text: c[0].innerText};
}"""

BACK_JS = """() => {
  const vis = e => !!(e.offsetParent || e.getClientRects().length);
  const label = e => (e.innerText || e.value || '').trim().toLowerCase();
  const backs = [...document.querySelectorAll('button, a, input[type=button], input[type=submit]')]
      .filter(e => vis(e) && label(e) === 'back');
  if (!backs.length) return false;
  const y = e => e.getBoundingClientRect().top + window.scrollY;
  const h = [...document.querySelectorAll('h1,h2,h3,h4,h5,div,span,p')]
      .find(e => vis(e) && e.innerText.trim().toLowerCase() === 'daily status');
  let b = backs[0];
  if (h) b = backs.reduce((best, e) => Math.abs(y(e) - y(h)) < Math.abs(y(best) - y(h)) ? e : best);
  b.click();
  return true;
}"""

PDF_CSS = """
body{font-family:Arial,Helvetica,sans-serif;font-size:12pt;color:#111;margin:0}
.page{page-break-after:always;padding:4mm}
.page:last-child{page-break-after:auto}
table{border-collapse:collapse;margin:8px 0}
td,th{padding:4px 10px;vertical-align:top;text-align:left}
a{color:#111;text-decoration:none}
button,input,img,script,.btn{display:none!important}
"""


def wrap_html(snippets):
    pages = "".join(f'<div class="page">{s}</div>' for s in snippets)
    return f'<!doctype html><html><head><meta charset="utf-8"><style>{PDF_CSS}</style></head><body>{pages}</body></html>'


def clean_snippet(html):
    html = re.sub(r"<script\b.*?</script>", "", html, flags=re.S | re.I)
    html = re.sub(r"<img\b[^>]*>", "", html, flags=re.I)
    return html


def render_pdf(pdf_page, html, path):
    pdf_page.set_content(html, wait_until="load")
    pdf_page.pdf(path=str(path), format="A4", print_background=True,
                 margin={"top": "12mm", "bottom": "12mm", "left": "12mm", "right": "12mm"})


def click_back(page):
    if not page.evaluate(BACK_JS):
        return False
    try:
        page.wait_for_function("""() => {
            const t = document.body.innerText.toLowerCase();
            return t.includes('business on date') && !t.includes('daily status'); }""",
            timeout=20000)
        page.wait_for_timeout(800)
        return True
    except PWTimeout:
        return False


def fetch_daily_status(page, pdf_page, cnr, seen, folder):
    html_dir = folder / "daily_status_html"
    html_dir.mkdir(exist_ok=True)
    rows = tag_links(page, ["business on date"], "data-ecf-hist")
    if not rows:
        print("    No Case History dates found.")
        return []
    # Rebuild any PDF you deleted from its saved copy - no need to visit the site.
    restored = 0
    for key, stub in list(seen.items()):
        if stub and not (folder / f"{stub}.pdf").exists():
            src = html_dir / f"{stub}.html"
            if src.exists():
                render_pdf(pdf_page, wrap_html([src.read_text(encoding="utf-8")]),
                           folder / f"{stub}.pdf")
                restored += 1
            else:
                seen[key] = None  # nothing saved locally -> fetch it again below
    if restored:
        print(f"    + rebuilt {restored} deleted PDF(s) from saved copies")

    todo = [r["text"] for r in rows if not seen.get(r["text"])]
    print(f"    Case History: {len(rows)} dates, {len(todo)} to fetch")
    new = []
    for key in todo:
        rows = tag_links(page, ["business on date"], "data-ecf-hist")  # page re-renders after Back
        r = next((x for x in rows if x["text"] == key), None)
        if r is None:
            print(f"    ! lost track of: {key[:60]}")
            continue
        link = page.locator(f"a[data-ecf-hist='{r['i']}']")
        date = norm(link.inner_text())
        link.click()
        try:
            page.wait_for_function(
                """(d) => { const t = document.body.innerText;
                            return /daily status/i.test(t) && t.includes(d); }""",
                arg=date, timeout=20000)
            page.wait_for_timeout(600)
            cap = page.evaluate(CAPTURE_JS)
        except PWTimeout:
            cap = None
        if cap:
            m = re.search(r"(\d{2})-(\d{2})-(\d{4})", date)
            iso = f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else "nodate"
            stub = f"{cnr}_{iso}_daily_status"
            taken = {v for k, v in seen.items() if v and k != key}
            n = 2
            while stub in taken:
                stub = f"{cnr}_{iso}_daily_status_{n}"
                n += 1
            snippet = clean_snippet(cap["html"])
            (html_dir / f"{stub}.html").write_text(snippet, encoding="utf-8")
            render_pdf(pdf_page, wrap_html([snippet]), folder / f"{stub}.pdf")
            seen[key] = stub
            new.append(stub)
            print(f"    + saved {stub}.pdf")
        else:
            print(f"    ! Daily Status for {date} didn't load")
        if not click_back(page):
            print("    ! Couldn't return to the case page. Run the script again to continue")
            print("      (it will skip the dates already saved).")
            break
        page.wait_for_timeout(1000)  # be gentle with the server

    saved = sorted(html_dir.glob("*.html"))  # names hold yyyy-mm-dd, so this is date order
    combined = folder / f"{cnr}_case_history_ALL.pdf"
    if saved and (new or restored or not combined.exists()):
        render_pdf(pdf_page, wrap_html([p.read_text(encoding="utf-8") for p in saved]), combined)
        print(f"    + updated {combined.name} ({len(saved)} dates in one file)")
    return new


# ---- Single offline HTML file per case ------------------------------------
# Copies the case page as shown, then rewires the "Business on Date" links so
# they jump to that date's Daily Status further down the same file.

CASE_CAPTURE_JS = r"""() => {
  const vis = e => !!(e.offsetParent || e.getClientRects().length);
  const all = [...document.querySelectorAll('div, section, form, main')]
      .filter(e => vis(e) && /business on date/i.test(e.innerText));
  if (!all.length) return null;
  const withParties = all.filter(e => /petitioner/i.test(e.innerText));
  const pool = withParties.length ? withParties : all;
  pool.sort((a, b) => a.innerText.length - b.innerText.length);
  const src = pool[0];
  src.querySelectorAll('*').forEach(e => { if (!vis(e)) e.setAttribute('data-ecf-hidden', '1'); });
  const keys = [...src.querySelectorAll('tr')].map(r => r.innerText.replace(/\s+/g, ' ').trim());
  const clone = src.cloneNode(true);
  src.querySelectorAll('[data-ecf-hidden]').forEach(e => e.removeAttribute('data-ecf-hidden'));
  [...clone.querySelectorAll('tr')].forEach((r, i) => r.querySelectorAll('a').forEach(a => {
      [...a.attributes].forEach(at => a.removeAttribute(at.name));
      a.setAttribute('href', '#');
      a.setAttribute('data-rowkey', keys[i] || '');
  }));
  clone.querySelectorAll('[data-ecf-hidden], script, button, input, img, select, iframe, object, embed')
      .forEach(e => e.remove());
  clone.querySelectorAll('*').forEach(e => [...e.attributes].forEach(at => {
      if (/^on/i.test(at.name) || at.name === 'style') e.removeAttribute(at.name); }));
  clone.querySelectorAll('table').forEach(t => {
      const head = (t.querySelector('tr') || t).textContent.toLowerCase();
      if (head.includes('business on date')) t.id = 'case-history'; });
  return clone.outerHTML;
}"""

CASE_CSS = """
:root{--bg:#fff;--fg:#1a1a1a;--muted:#666;--line:#d9dce3;--accent:#2b4c9b;--hl:#fff6d5;--bar:#f3f5fa}
@media (prefers-color-scheme:dark){:root{--bg:#121417;--fg:#e6e6e6;--muted:#9aa3ad;--line:#333a44;--accent:#8fb0ff;--hl:#3a3420;--bar:#1b1f27}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.55 "Segoe UI",system-ui,Arial,sans-serif}
header{position:sticky;top:0;z-index:5;background:var(--bar);border-bottom:1px solid var(--line);padding:10px 16px}
header h1{font-size:17px;margin:0}
header p{margin:2px 0 0;color:var(--muted);font-size:13px}
.wrap{display:flex;gap:24px;max-width:1150px;margin:0 auto;padding:16px}
aside{flex:0 0 140px;position:sticky;top:72px;align-self:flex-start;max-height:calc(100vh - 90px);overflow:auto;font-size:14px}
aside b{display:block;margin:0 0 6px;color:var(--muted);font-weight:600}
aside a{display:block;padding:3px 8px;border-radius:4px;color:var(--accent);text-decoration:none;font-variant-numeric:tabular-nums}
aside a:hover{background:var(--bar)}
main{flex:1;min-width:0}
h2{font-size:16px;margin:28px 0 8px}
table{border-collapse:collapse;width:100%;margin:10px 0}
th,td{border:1px solid var(--line);padding:6px 9px;text-align:left;vertical-align:top}
a{color:var(--accent)}
a.nolink{color:inherit}
#case-history,.day{scroll-margin-top:72px}
.day{border:1px solid var(--line);border-radius:8px;margin:16px 0}
.day:target{background:var(--hl)}
.daybar{display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px;padding:8px 12px;background:var(--bar);border-bottom:1px solid var(--line);border-radius:8px 8px 0 0}
.daybar nav{display:flex;gap:16px}
.daybar a{text-decoration:none}
.daybody{padding:4px 14px 10px;overflow-x:auto}
.daybody table{width:auto}
.daybody td,.daybody th{border:none;padding:3px 8px}
@media (max-width:760px){aside{display:none}.wrap{padding:10px}}
@media print{header,aside,.daybar nav{display:none}.day{break-inside:avoid}}
"""


def pretty_date(stub):
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", stub)
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else stub


def link_rows(case_html, mapping):
    def rep(m):
        target = mapping.get(htmlmod.unescape(m.group(1)))
        return f'href="{target}"' if target else 'class="nolink"'
    return re.sub(r'href="#" data-rowkey="([^"]*)"', rep, case_html)


def build_case_html(folder, cnr, label, seen):
    case_file = folder / "case_page.html"
    if not case_file.exists():
        return None
    html_dir = folder / "daily_status_html"
    days = sorted({s for s in seen["daily"].values()
                   if s and (html_dir / f"{s}.html").exists()}, reverse=True)  # newest first
    mapping = {k: f"#{v}" for k, v in seen["daily"].items() if v in days}
    mapping.update({k: f"{v}.pdf" for k, v in seen["orders"].items()
                    if v and (folder / f"{v}.pdf").exists()})
    case = link_rows(case_file.read_text(encoding="utf-8"), mapping)

    sections = []
    for i, s in enumerate(days):
        newer = f'<a href="#{days[i-1]}">&larr; Newer</a>' if i > 0 else "<span></span>"
        older = f'<a href="#{days[i+1]}">Older &rarr;</a>' if i < len(days) - 1 else "<span></span>"
        body = (html_dir / f"{s}.html").read_text(encoding="utf-8")
        sections.append(
            f'<section class="day" id="{s}"><div class="daybar"><strong>Business on {pretty_date(s)}</strong>'
            f'<nav>{newer}<a href="#case-history">&uarr; Case history</a>{older}</nav></div>'
            f'<div class="daybody">{body}</div></section>')
    index = "".join(f'<a href="#{s}">{pretty_date(s)}</a>' for s in days)
    title = htmlmod.escape(f"{label} - {cnr}" if label else cnr)
    page = (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{title}</title><style>{CASE_CSS}</style></head><body>'
            f'<header><h1>{title}</h1><p>Saved from eCourts on {datetime.now():%d-%m-%Y %H:%M} '
            f'&middot; {len(days)} hearing dates &middot; works offline</p></header>'
            f'<div class="wrap"><aside><b>Hearing dates</b>{index}</aside><main>'
            f'<section id="case">{case}</section>'
            f'<h2>Daily status, newest first</h2>{"".join(sections)}'
            f'</main></div></body></html>')
    out = folder / f"{cnr}_case.html"
    out.write_text(page, encoding="utf-8")
    return out


# ---------------------------------------------------------------- main
def process_case(page, context, pdf_page, cnr, label, state, want_history):
    seen = state.setdefault(cnr, {})
    # state maps each row -> the file it was saved as (older runs stored plain lists)
    for part in ("orders", "daily"):
        v = seen.get(part)
        seen[part] = v if isinstance(v, dict) else {}
    folder = DATA / cnr
    folder.mkdir(parents=True, exist_ok=True)
    new_orders = []

    case_snapshot = page.evaluate(CASE_CAPTURE_JS)  # copy of the case page for the offline file
    if case_snapshot:
        (folder / "case_page.html").write_text(case_snapshot, encoding="utf-8")

    rows = tag_links(page, ["order date", "order number", "order on", "order details"],
                     "data-ecf-order")
    if not rows:
        DEBUG.mkdir(parents=True, exist_ok=True)
        (DEBUG / f"{cnr}.html").write_text(page.content(), encoding="utf-8")
        print("    No uploaded order PDFs listed for this case.")
    for r in rows:
        key = r["text"]
        old = seen["orders"].get(key)
        if old and (folder / f"{old}.pdf").exists():
            continue  # already downloaded and still on disk
        stub = old or file_stub(cnr, key, r["i"])
        pdf = grab_pdf(page, context, r["i"])
        if pdf:
            (folder / f"{stub}.pdf").write_bytes(pdf)
            seen["orders"][key] = stub
            new_orders.append(stub)
            print(f"    + saved {stub}.pdf")
        else:
            print(f"    ! couldn't get PDF for: {key[:70]}")
        page.wait_for_timeout(1000)  # be gentle with the server

    new_days = []
    if want_history:
        new_days = fetch_daily_status(page, pdf_page, cnr, seen["daily"], folder)

    save_state(state)
    offline = build_case_html(folder, cnr, label, seen)
    if offline:
        print(f"    + offline case file: {offline.name}")
    return new_orders, new_days


def main():
    ap = argparse.ArgumentParser(description="Fetch eCourts orders (you solve the captcha).")
    ap.add_argument("--cases", default=str(BASE / "cases.txt"), help="file with one CNR per line")
    ap.add_argument("--no-history", action="store_true",
                    help="skip the Case History / Daily Status PDFs")
    ap.add_argument("--ntfy", default="", help="ntfy.sh topic for a phone notification")
    args = ap.parse_args()

    cases = load_cases(args.cases)
    if not cases:
        sys.exit("No valid CNRs in cases file.")
    state = load_state()
    summary = []
    threading.Thread(target=_listen_for_enter, daemon=True).start()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False)
        context = browser.new_context(accept_downloads=True)
        page = context.new_page()
        # A separate, hidden browser that only turns saved pages into PDFs
        # (it never visits eCourts).
        pdf_browser = pw.chromium.launch(headless=True)
        pdf_page = pdf_browser.new_page()
        for n, (cnr, label) in enumerate(cases, 1):
            print(f"\n[{n}/{len(cases)}] {cnr} {label}")
            status = open_case(page, cnr)
            if status != "ok":
                print(f"    Skipped ({status}).")
                summary.append(f"{cnr}: skipped ({status})")
                continue
            orders, days = process_case(page, context, pdf_page, cnr, label, state,
                                        not args.no_history)
            if orders or days:
                summary.append(f"{cnr} {label}: {len(orders)} new order(s), "
                               f"{len(days)} new hearing date(s)")
        pdf_browser.close()
        browser.close()

    print("\n================ SUMMARY ================")
    msg = "\n".join(summary) if summary else "Nothing new - everything is already saved."
    print(msg)
    DATA.mkdir(exist_ok=True)
    with open(DATA / "log.txt", "a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%Y-%m-%d %H:%M}\n{msg}\n\n")
    if summary:
        notify(args.ntfy, "eCourts update", msg)


if __name__ == "__main__":
    main()
