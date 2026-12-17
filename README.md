# eCourts and e-Jagriti case tracker

A personal helper for keeping offline copies of Indian district court cases from
[eCourts](https://services.ecourts.gov.in/ecourtindia_v6/).

You type the captcha yourself, once per case. The script then does the clicking:
it saves order PDFs, every "Business on Date" Daily Status page, and a single
offline HTML file for the whole case.

It does **not** solve or bypass captchas, call private APIs, or hide that it is a
browser. It pauses between requests so it doesn't load the court servers.

## Disclaimer

**Use at your own risk.** I built this tool for my own personal use, to keep
track of my own cases. It is prone to errors and may break whenever the
eCourts website changes. It is provided **as is, without any warranty** of any
kind (see [LICENSE](LICENSE)).

I may or may not update it, or fix issues that others run into. Always check
important details, such as hearing dates, on the official eCourts website.

## Setup (Windows)

```
python -m pip install playwright
python -m playwright install chromium
```

If `python` is not found, use `py` instead.

## Use

1. Copy `cases.example.txt` to `cases.txt` and list your CNRs, one per line
   (an optional label can follow the CNR).
2. Run:

   ```
   python ecourts_orders.py
   ```

3. A Chromium window opens with the CNR filled in. Type the captcha and click
   Search (you have 3 minutes). If the case details load but the script keeps
   waiting, press Enter in the terminal.

Later runs only fetch dates and orders that are new. Deleted PDFs are rebuilt
from the saved HTML copies.

### Options

| Option | What it does |
|---|---|
| `--no-history` | Skip Case History / Daily Status pages |
| `--ntfy <topic>` | Send a phone notification through the ntfy.sh app |
| `--cases <file>` | Use a different case list |

## Output

Everything goes into `ecourts_data/<CNR>/`:

- one PDF per hearing date, plus `<CNR>_case_history_ALL.pdf` with all of them
- `<CNR>_case.html`: one offline file with the case details and history; click a
  date to jump to that day's Daily Status
- `daily_status_html/` copies and any order PDFs

`ecourts_data/` and `cases.txt` are in `.gitignore`, so your case data is never
uploaded.

## e-Jagriti (consumer commission cases)

`ejagriti_cases.py` does the same for consumer cases on
[e-Jagriti](https://e-jagriti.gov.in/complete-case-details-search).

1. Copy `ejagriti_cases.example.txt` to `ejagriti_cases.txt` and list your case
   numbers, one per line, for example `DC/123/CC/45/2026` (an optional label can
   follow).
2. Run:

   ```
   python ejagriti_cases.py
   ```

3. Type the captcha in the browser window and search. If the case details load
   but the script keeps waiting, press Enter in the terminal.

Everything goes into `ejagriti_data/<case number>/`:

- `<case>_case.html`: one offline file with the case details, parties and every
  hearing, newest first, each linked to its Daily Order PDF
- `<case>_case.pdf`: the same as a PDF
- one `..._daily_order.pdf` per hearing whose order is uploaded
- `case_details.json` with the raw details

Later runs only download Daily Orders that are new or missing, and the summary
shows the next hearing date. Options: `--no-orders`, `--ntfy <topic>`,
`--cases <file>`.

## Legal

See [LEGAL.md](LEGAL.md) for the Indian laws that support this kind of personal
use, and what not to change. It is not legal advice.

## Official alternatives

- SMS `ECOURTS <CNR>` to 9766899899
- Register your mobile/email on the case at the court for automatic updates
- The eCourts app's "My Cases"

## License

[MIT](LICENSE)
