#!/usr/bin/env python3
"""
e-Jagriti case saver  (semi-automated, personal use)
----------------------------------------------------
For consumer commission cases on e-Jagriti (https://e-jagriti.gov.in/).

You type the captcha once per case. The script then:
  * saves the full case details (parties, status, hearings),
  * downloads the "Daily Order" PDF for every hearing,
  * builds one offline HTML file and one PDF for the whole case, and
  * remembers what it has saved, so later runs only fetch new hearings.

Setup (once):
    python -m pip install playwright
    python -m playwright install chromium

Run:
    python ejagriti_cases.py                       # uses ejagriti_cases.txt
    python ejagriti_cases.py --no-orders           # skip the Daily Order PDFs
    python ejagriti_cases.py --ntfy my-secret-topic   # phone notification
"""
import argparse
import base64
import html as htmlmod
import json
import re
import sys
import threading
import urllib.request
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout

SEARCH = "https://e-jagriti.gov.in/complete-case-details-search"
BASE = Path(__file__).resolve().parent
DATA = BASE / "ejagriti_data"
STATE_FILE = DATA / "state.json"
DEBUG = DATA / "debug"

# Text that only appears once the case details have loaded (need 2+ to match).
RESULT_MARKERS = ["basic case details", "case identification", "filing reference",
                  "date of next hearing", "proceedings / daily order", "opposite party"]
CAPTCHA_ERRORS = ["invalid captcha", "captcha mismatch", "incorrect captcha", "wrong captcha",
                  "captcha is invalid", "captcha does not match", "enter valid captcha"]
NOT_FOUND = ["no record found", "no records found", "case not found", "no data found",
             "invalid case number", "case does not exist"]

ENTER = threading.Event()  # Enter in the terminal = "results are showing, carry on"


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
        num = parts[0].upper()
        label = parts[1].strip() if len(parts) > 1 else ""
        if "/" not in num:
            print(f"  ! Skipping '{num}' - use the full case number, e.g. DC/123/CC/45/2026")
            continue
        cases.append((num, label))
    return cases


def load_state():
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {}


def save_state(state):
    DATA.mkdir(exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")


def safe_name(case_no):
    return re.sub(r"[^A-Za-z0-9]+", "_", case_no).strip("_")


def iso(date):
    m = re.search(r"(\d{2})[-/.](\d{2})[-/.](\d{4})", date or "")
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else "nodate"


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


def dump_debug(page, name):
    DEBUG.mkdir(parents=True, exist_ok=True)
    try:
        (DEBUG / f"{name}.html").write_text(page.content(), encoding="utf-8")
    except Exception:
        pass


# ---------------------------------------------------------------- search
FILL_CASE_JS = """(value) => {
  const vis = e => !!(e.offsetParent || e.getClientRects().length);
  const inputs = [...document.querySelectorAll('input')].filter(e =>
      vis(e) && !['hidden','checkbox','radio','button','submit'].includes(e.type));
  const labelOf = e => {
    const id = e.id && document.querySelector(`label[for="${CSS.escape(e.id)}"]`);
    return [(id && id.innerText) || '', e.placeholder || '', e.name || '', e.id || '',
            e.getAttribute('aria-label') || ''].join(' ').toLowerCase(); };
  const box = inputs.find(e => /case\\s*(number|no)/.test(labelOf(e)))
           || inputs.find(e => !/captcha/.test(labelOf(e)));
  const cap = inputs.find(e => /captcha/.test(labelOf(e)));
  if (box) box.setAttribute('data-ej', 'case');
  if (cap) cap.setAttribute('data-ej', 'captcha');
  return {box: !!box, cap: !!cap};
}"""


def open_case(page, case_no):
    """Load the search form, fill the case number, wait for the human to solve the captcha."""
    page.goto(SEARCH, wait_until="domcontentloaded")
    try:
        page.wait_for_selector("input", timeout=20000)
    except PWTimeout:
        pass
    page.wait_for_timeout(1500)
    found = page.evaluate(FILL_CASE_JS, case_no)
    if found["box"]:
        page.locator("[data-ej=case]").fill(case_no)  # real typing so React notices
    else:
        print(f"    Couldn't find the Case Number box - please type {case_no} into it yourself.")
    if found["cap"]:
        page.locator("[data-ej=captcha]").focus()

    print("    -> Type the captcha in the browser and search (3 min limit).")
    print("       If the case details show but nothing happens here, press Enter in this window.")
    ENTER.clear()
    deadline = datetime.now().timestamp() + 180
    last_warn = ""
    while datetime.now().timestamp() < deadline:
        page.wait_for_timeout(1000)
        if ENTER.is_set():
            page.wait_for_timeout(1000)
            return "ok"
        low = body_text(page).lower()
        if sum(m in low for m in RESULT_MARKERS) >= 2:
            page.wait_for_timeout(2000)  # let the sections finish loading
            return "ok"
        if any(e in low for e in NOT_FOUND):
            return "notfound"
        err = next((e for e in CAPTCHA_ERRORS if e in low), "")
        if err and err != last_warn:
            print("    The site says the captcha was wrong - type the new one and search again.")
        last_warn = err
    return "timeout"


def expand_sections(page):
    """Open any collapsed sections (parties, proceedings) so everything is on the page."""
    for _ in range(3):
        n = page.evaluate("""() => {
            const s = [...document.querySelectorAll('[aria-expanded="false"]')]
                .filter(e => /accordion/i.test(e.className) && (e.offsetParent || e.getClientRects().length));
            s.forEach(e => e.click());
            return s.length; }""")
        if not n:
            return
        page.wait_for_timeout(2500)


# ---------------------------------------------------------------- read the case
EXTRACT_JS = r"""() => {
  const t = e => (e ? e.innerText : '').replace(/\s+/g, ' ').trim();
  const q = (sel, root) => (root || document).querySelector(sel);
  const out = {case_no: t(q('.case-number')), status: t(q('.case-status-badge')),
               reference: t(q('.case-reference')), stats: [], parties: [], sections: [],
               extra: [], hearings: []};
  document.querySelectorAll('.case-hero-stats .case-stat').forEach(s =>
      out.stats.push([t(q('span', s)), t(q('strong', s))]));
  document.querySelectorAll('.party-card').forEach(p => out.parties.push(p.innerText.trim()));
  document.querySelectorAll('.case-detail-section').forEach(sec => {
      const rows = [...sec.querySelectorAll('.detail-item')].map(d =>
          [t(q('.detail-label', d)), t(q('.detail-value', d))]);
      out.sections.push({title: t(q('h5', sec)), rows});
  });
  document.querySelectorAll('.MuiAccordion-root').forEach(a => {
      const title = t(q('.accordion-title-wrapper strong', a));
      if (!title || /proceedings|basic case/i.test(title)) return;
      const body = q('.MuiAccordionDetails-root', a);
      out.extra.push({title, text: body ? body.innerText.trim() : ''});
  });
  document.querySelectorAll('.hearing-timeline-item').forEach((h, i) => {
      const pairs = [...h.querySelectorAll('.timeline-content > div')].map(d =>
          [t(q('span', d)), t(q('strong', d))]);
      const btn = [...h.querySelectorAll('button, a')].find(b => /daily order|judg|order/i.test(b.innerText));
      if (btn) btn.setAttribute('data-ej-order', String(i));
      out.hearings.push({i, date: t(q('.timeline-date', h)), stage: t(q('.timeline-header h5', h)),
                         status: t(q('.timeline-status', h)), pairs,
                         button: btn ? t(btn) : ''});
  });
  return out;
}"""


def hearing_key(h):
    return " | ".join([h["date"], h["stage"]] + [f"{a}: {b}" for a, b in h["pairs"]])


# ---------------------------------------------------------------- Daily Order PDFs
PDF_FROM_DOM_JS = """async () => {
  const el = [...document.querySelectorAll('iframe, object, embed')]
      .find(e => /pdf|blob:|base64/i.test(e.src || e.data || '') || /pdf/i.test(e.type || ''));
  if (!el) return null;
  const src = el.src || el.data;
  if (src.startsWith('data:')) return src.split(',')[1];
  try {
    const buf = await (await fetch(src)).arrayBuffer();
    let s = ''; const b = new Uint8Array(buf);
    for (let i = 0; i < b.length; i += 0x8000) s += String.fromCharCode(...b.subarray(i, i + 0x8000));
    return btoa(s);
  } catch (e) { return null; }
}"""


def pdf_in_json(raw):
    """Many government sites send the PDF as a base64 string inside JSON."""
    m = re.search(rb'"(JVBERi0[A-Za-z0-9+/=\\\\]+)"', raw)
    if not m:
        return None
    try:
        return base64.b64decode(m.group(1).replace(b"\\/", b"/").replace(b"\\", b""))
    except Exception:
        return None


def close_extras(page, context):
    for p in context.pages:
        if p is not page:
            try:
                p.close()
            except Exception:
                pass
    for sel in [".MuiDialog-root button[aria-label*='close' i]", ".MuiDialog-root button:has-text('Close')",
                ".modal.show .btn-close", ".modal.show button:has-text('Close')"]:
        loc = page.locator(sel)
        try:
            if loc.count() and loc.first.is_visible():
                loc.first.click(timeout=2000)
                page.wait_for_timeout(500)
                return
        except Exception:
            continue
    page.keyboard.press("Escape")
    page.wait_for_timeout(400)


def grab_order(page, context, idx):
    """Click a hearing's Daily Order button and catch the PDF, however the site serves it."""
    responses, downloads = [], []
    on_resp = lambda r: responses.append(r)
    on_dl = lambda d: downloads.append(d)
    context.on("response", on_resp)
    page.on("download", on_dl)
    before = set(context.pages)
    try:
        page.locator(f"[data-ej-order='{idx}']").click(timeout=10000)
        page.wait_for_timeout(4000)
        new_pages = [p for p in context.pages if p not in before]
        for p in new_pages:
            try:
                p.wait_for_load_state("load", timeout=15000)
            except Exception:
                pass
        body = None
        if downloads:
            body = Path(downloads[0].path()).read_bytes()
        for r in responses:
            if body:
                break
            try:
                ctype = r.headers.get("content-type", "").lower()
                if "pdf" in ctype or "octet-stream" in ctype:
                    b = r.body()
                    body = b if b[:4] == b"%PDF" else None
                elif "json" in ctype or "text" in ctype:
                    body = pdf_in_json(r.body())
            except Exception:
                continue
        for p in new_pages + [page]:
            if body:
                break
            try:
                if p is not page and p.url.startswith("http"):
                    r = context.request.get(p.url)
                    if r.ok and r.body()[:4] == b"%PDF":
                        body = r.body()
                        break
                b64 = p.evaluate(PDF_FROM_DOM_JS) if p.url.startswith(("http", "blob:")) else None
                if b64:
                    body = base64.b64decode(b64)
            except Exception:
                continue
        return body if body and body[:4] == b"%PDF" else None
    finally:
        context.remove_listener("response", on_resp)
        page.remove_listener("download", on_dl)
        close_extras(page, context)


# ---------------------------------------------------------------- offline HTML + PDF
CSS = """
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
main{flex:1;min-width:0}
h2{font-size:16px;margin:26px 0 8px;border-bottom:1px solid var(--line);padding-bottom:4px}
table{border-collapse:collapse;width:100%;margin:6px 0}
th,td{border:1px solid var(--line);padding:6px 9px;text-align:left;vertical-align:top}
th{width:34%;font-weight:600;color:var(--muted)}
.parties{display:flex;gap:12px;flex-wrap:wrap}
.parties pre{flex:1;min-width:240px;white-space:pre-wrap;font:inherit;border:1px solid var(--line);border-radius:8px;padding:8px 12px;margin:0}
.hearing{border:1px solid var(--line);border-radius:8px;margin:12px 0;scroll-margin-top:72px}
.hearing:target{background:var(--hl)}
.hbar{display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px;padding:8px 12px;background:var(--bar);border-bottom:1px solid var(--line);border-radius:8px 8px 0 0}
.hbody{padding:6px 14px 10px}
.hbody table th{width:22%}
a{color:var(--accent)}
.muted{color:var(--muted)}
@media (max-width:760px){aside{display:none}.wrap{padding:10px}}
@media print{header,aside{display:none}.hearing{break-inside:avoid}}
"""


def esc(s):
    return htmlmod.escape(s or "")


def build_offline(folder, name, label, info, orders):
    """One self-contained HTML file for the case, plus a PDF copy of it."""
    rows = lambda pairs: "".join(f"<tr><th>{esc(a)}</th><td>{esc(b)}</td></tr>" for a, b in pairs if a)
    parts = [f'<section id="summary"><h2>Case {esc(info["case_no"])}</h2><table>'
             + rows([("Status", info["status"]), ("Reference", info["reference"].split(":")[-1].strip())]
                    + info["stats"]) + "</table>"]
    if info["parties"]:
        parts.append('<h2>Parties</h2><div class="parties">'
                     + "".join(f"<pre>{esc(p)}</pre>" for p in info["parties"]) + "</div>")
    for sec in info["sections"]:
        parts.append(f"<h2>{esc(sec['title'])}</h2><table>{rows(sec['rows'])}</table>")
    for ex in info["extra"]:
        parts.append(f"<h2>{esc(ex['title'])}</h2><p>{esc(ex['text']).replace(chr(10), '<br>')}</p>")

    hs, index = [], []
    for h in info["hearings"]:
        anchor = f"h-{iso(h['date'])}-{h['i']}"
        stub = orders.get(hearing_key(h))
        if stub and (folder / f"{stub}.pdf").exists():
            link = f'<a href="{esc(stub)}.pdf">Open Daily Order (PDF)</a>'
        elif h["button"]:
            link = '<span class="muted">Daily Order not saved yet</span>'
        else:
            link = '<span class="muted">No Daily Order</span>'
        hs.append(f'<section class="hearing" id="{anchor}"><div class="hbar"><strong>{esc(h["date"])} '
                  f'&middot; {esc(h["stage"])}</strong><span>{esc(h["status"])} &middot; {link}</span></div>'
                  f'<div class="hbody"><table>{rows(h["pairs"])}</table></div></section>')
        index.append(f'<a href="#{anchor}">{esc(h["date"])}</a>')
    parts.append(f'<h2 id="hearings">Proceedings, newest first ({len(hs)})</h2>' + "".join(hs))

    title = esc(f"{label} - {info['case_no']}" if label else info["case_no"])
    page = (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{title}</title><style>{CSS}</style></head><body>'
            f'<header><h1>{title}</h1><p>Saved from e-Jagriti on {datetime.now():%d-%m-%Y %H:%M} '
            f'&middot; {len(hs)} hearings &middot; works offline</p></header>'
            f'<div class="wrap"><aside><b>Hearings</b><a href="#summary">Case details</a>{"".join(index)}</aside>'
            f'<main>{"".join(parts)}</main></div></body></html>')
    out = folder / f"{name}_case.html"
    out.write_text(page, encoding="utf-8")
    return out, page


def render_pdf(pdf_page, html, path):
    pdf_page.set_content(html, wait_until="load")
    pdf_page.emulate_media(media="print")
    pdf_page.pdf(path=str(path), format="A4", print_background=False,
                 margin={"top": "12mm", "bottom": "12mm", "left": "12mm", "right": "12mm"})


# ---------------------------------------------------------------- main
def process_case(page, context, pdf_page, case_no, label, state, want_orders):
    name = safe_name(case_no)
    seen = state.setdefault(case_no, {})
    orders = seen.setdefault("orders", {})
    folder = DATA / name
    folder.mkdir(parents=True, exist_ok=True)

    expand_sections(page)
    info = page.evaluate(EXTRACT_JS)
    if not info["case_no"] and not info["sections"]:
        dump_debug(page, name)
        print(f"    ! Couldn't read the case details. Saved the page to debug\\{name}.html")
        return None
    info["case_no"] = info["case_no"] or case_no

    old_keys = set(seen.get("hearings", []))
    new_hearings = [h for h in info["hearings"] if hearing_key(h) not in old_keys]
    print(f"    {len(info['hearings'])} hearings on record, {len(new_hearings)} new")

    got = []
    if want_orders:
        todo = [h for h in info["hearings"] if h["button"]
                and not (orders.get(hearing_key(h)) and (folder / f"{orders[hearing_key(h)]}.pdf").exists())]
        if todo:
            print(f"    Daily Orders to fetch: {len(todo)}")
        failed = 0
        for h in todo:
            key = hearing_key(h)
            stub = orders.get(key) or f"{name}_{iso(h['date'])}_daily_order"
            taken = {v for k, v in orders.items() if k != key}
            n = 2
            while stub in taken:
                stub = f"{name}_{iso(h['date'])}_daily_order_{n}"
                n += 1
            pdf = grab_order(page, context, h["i"])
            if pdf:
                (folder / f"{stub}.pdf").write_bytes(pdf)
                orders[key] = stub
                got.append(stub)
                print(f"    + saved {stub}.pdf")
            else:
                failed += 1
                print(f"    ! no PDF for the hearing on {h['date']} (may not be uploaded yet)")
                if failed == 1:
                    dump_debug(page, f"{name}_order")
            page.evaluate(EXTRACT_JS)  # re-tag the buttons in case the page re-rendered
            page.wait_for_timeout(1500)  # be gentle with the server

    seen["hearings"] = [hearing_key(h) for h in info["hearings"]]
    seen["next_hearing"] = next((b for sec in info["sections"] for a, b in sec["rows"]
                                 if a.lower().startswith("date of next hearing")), "")
    seen["status"] = info["status"]
    save_state(state)

    out, html = build_offline(folder, name, label, info, orders)
    render_pdf(pdf_page, html, folder / f"{name}_case.pdf")
    (folder / "case_details.json").write_text(json.dumps(info, indent=2, ensure_ascii=False),
                                              encoding="utf-8")
    print(f"    + offline case file: {out.name} (and {name}_case.pdf)")
    return new_hearings, got, seen["next_hearing"]


def main():
    ap = argparse.ArgumentParser(description="Save e-Jagriti consumer cases (you solve the captcha).")
    ap.add_argument("--cases", default=str(BASE / "ejagriti_cases.txt"),
                    help="file with one case number per line")
    ap.add_argument("--no-orders", action="store_true", help="skip the Daily Order PDFs")
    ap.add_argument("--ntfy", default="", help="ntfy.sh topic for a phone notification")
    args = ap.parse_args()

    if not Path(args.cases).exists():
        sys.exit(f"Case list not found: {args.cases}\n"
                 "Copy ejagriti_cases.example.txt to ejagriti_cases.txt and add your case numbers.")
    cases = load_cases(args.cases)
    if not cases:
        sys.exit("No valid case numbers in the cases file.")
    state = load_state()
    summary, updates = [], False
    threading.Thread(target=_listen_for_enter, daemon=True).start()

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=False)
        context = browser.new_context(accept_downloads=True)
        page = context.new_page()
        # A separate, hidden browser that only turns saved pages into PDFs
        # (it never visits e-Jagriti).
        pdf_browser = pw.chromium.launch(headless=True)
        pdf_page = pdf_browser.new_page()
        for n, (case_no, label) in enumerate(cases, 1):
            print(f"\n[{n}/{len(cases)}] {case_no} {label}")
            status = open_case(page, case_no)
            if status != "ok":
                print(f"    Skipped ({status}).")
                summary.append(f"{case_no}: skipped ({status})")
                continue
            res = process_case(page, context, pdf_page, case_no, label, state, not args.no_orders)
            if res is None:
                summary.append(f"{case_no}: couldn't read the case page")
                continue
            new_h, got, nxt = res
            updates = updates or bool(new_h or got)
            line = f"{case_no} {label}: {len(new_h)} new hearing(s), {len(got)} new order PDF(s)"
            summary.append(line + (f", next hearing {nxt}" if nxt else ""))
        pdf_browser.close()
        browser.close()

    print("\n================ SUMMARY ================")
    msg = "\n".join(summary) if summary else "Nothing to report."
    print(msg)
    DATA.mkdir(exist_ok=True)
    with open(DATA / "log.txt", "a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%Y-%m-%d %H:%M}\n{msg}\n\n")
    if updates:
        notify(args.ntfy, "e-Jagriti update", msg)


if __name__ == "__main__":
    main()
