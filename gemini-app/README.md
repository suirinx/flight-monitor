<div align="center">

<img src="./docs/assets/flight-monitor-logo.svg" alt="Flight Monitor — Gemini App Edition" width="80" height="80" />

# Flight Monitor — Gemini App Edition

Find genuinely cheap flights across whole regions in **Gemini App** — with live browser price checks, baggage math, and visa alerts.

[![Download Gemini App Bundle](https://img.shields.io/badge/Download%20Gemini%20App%20Bundle-.zip%20~430KB-1d4ed8?style=flat-square)](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-gemini-app.zip)
[![Antigravity Edition](https://img.shields.io/badge/Antigravity%20Edition-Main%20Page-0f766e?style=flat-square)](../README.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-10b981?style=flat-square)](./LICENSE)
[![Read-Only · Local-First](https://img.shields.io/badge/Privacy-Read--Only%20%C2%B7%20Local--First-0f172a?style=flat-square)](./PRIVACY.md)

**[Downloads](#downloads-and-setup) · [Live Demo](https://suirinx.github.io/flight-monitor/) · [What’s new](./CHANGELOG.md) · [Main Page](../README.md) · [简体中文](./README.zh-CN.md)**

<img src="../docs/images/en/html-dashboard.webp" alt="Flight Monitor offline deal dashboard" width="100%" />

</div>

## Who is this edition for?

> This standalone edition is tailored specifically for **Gemini App** users and is completely separate from the root **[Google Antigravity Edition](../README.md)**.

You get the exact same regional search, baggage calculator, passport visa rules, and offline interactive deal webpage — adapted cleanly for Gemini App:

- **Live browser checks with a separate local Chrome window**: no browser extensions or heavy automation frameworks needed. Open one isolated Chrome window before searching (your daily tabs and profile stay untouched), and Flight Monitor cross-checks **Google Flights** and **Trip.com** live while saving pre-payment screenshots for top picks.
- **Automatic throwaway ("hidden-city") ticket warnings**: spots unusual fares that expect you to skip the final flight leg (where checked bags are not allowed), marks them with a clear red warning, keeps them out of Checked-Bag rankings, and lets you hide them in one click.
- **Strict departure-time cutoffs & steadier links**: respects constraints like *"only depart after 9 PM"* across every step, and uses cleaner Google Flights links that avoid region/currency errors.

## Is that lowest ticket still cheap after bags, layovers, and visas?

The cheapest fare in a search list can double once you add a checked bag, jump in price right before checkout, or route you through an airport that quietly requires a transit visa. **Flight Monitor** searches across whole regions, checks real checkout prices in a live browser, and flags baggage fees and visa requirements for **your actual passport** before you buy.

> Strictly read-only and local-first by design: Flight Monitor **never books tickets, never asks for passport numbers or payment cards, never pays, and never bypasses CAPTCHAs**. Your searches and price history stay on your own computer.

### What you get after a search

<table>
  <tr>
    <td align="center" width="50%"><img src="../docs/images/en/hero-workflow.webp" alt="Natural conversation intake and whole-region search" /><br /><sub>Natural conversation &amp; whole-region search</sub></td>
    <td align="center" width="50%"><img src="../docs/images/en/excel-top-picks.webp" alt="Multi-currency Excel workbook with baggage, visa alerts, and price chart" /><br /><sub>Multi-currency Excel, visa alerts &amp; price chart</sub></td>
  </tr>
</table>

- **Offline deal webpage** ([Live Demo ↗](https://suirinx.github.io/flight-monitor/) · [Local sample](./docs/examples/sample-flight-deals-en.html)): one self-contained file that opens even without internet. Filter by board, date, stops, checked bags, or hide throwaway fares on the left; inspect timelines, multi-site price comparisons, baggage/visa notes, direct verification links, and 3-way comparisons on the right.
- **Multi-sheet Excel workbook** ([Sample `.xlsx`](./docs/examples/sample-flight-deals-en.xlsx)): color-coded summary in multiple currencies, full segment details, every searched flight preserved for filtering, and an embedded price-trend chart once you track 2+ runs.
- **Flight calendar & drop alerts**: standard `.ics` calendar events in accurate airport timezones with 24h and 3h check-in reminders, plus optional sanitized Telegram, Feishu, Discord, or Bark alerts for ongoing price watches.

## Downloads and setup

Requires **Python 3.11+**, **[uv](https://docs.astral.sh/uv/)**, and local **Google Chrome** *(only 3 lightweight dependencies; optional `ffmpeg` to compress saved screenshots)*:

1. **Download and unzip**: grab **[`flight-monitor-gemini-app.zip`](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-gemini-app.zip)** *(~430 KB, Gemini App Edition only)* and unzip it.
2. **Run one-time setup & self-check** inside `flight-monitor-gemini-app/`:
   ```bash
   cd flight-monitor-gemini-app
   uv sync

   ./fcli.sh doctor        # macOS / Linux / Git Bash
   .\fcli.ps1 doctor       # Windows PowerShell
   ```
3. **Open a separate local Chrome window** for price checks (leaves your everyday browser tabs and profile untouched):
   ```powershell
   # Windows PowerShell
   & "C:\Program Files\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --user-data-dir="$env:TEMP\flight-monitor-chrome-cdp"

   # Confirm the connection
   .\fcli.ps1 verify-cdp --probe-only
   ```
4. **Start chatting**: open `flight-monitor-gemini-app/` in **Gemini App** and say: *"I want to travel — help me find the cheapest flights."*

*(Using **Google Antigravity** instead? Download **[`flight-monitor-antigravity.zip`](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-antigravity.zip)** or return to the [Main Page](../README.md).)*

## Before you book

Flight Monitor compares fares across independent sources, merges duplicate codeshare listings for the same physical flight, flags unusually cheap single-site outliers as possible stale fares, and checks top picks right up to the step before payment with screenshots saved as proof.

Live airfares and seat availability can still change by the minute. Flight Monitor always stops before passenger details, passport numbers, or payment — click the direct airline or booking-site link to review fare and baggage rules yourself before purchasing. If a website shows a CAPTCHA or login wall, Flight Monitor stops cleanly and reports the gap honestly without bypassing it. Upstream API checks are strictly read-only and never change code without your approval.

## Open source and privacy

Flight Monitor uses the [MIT license](./LICENSE). Read the [privacy guide](./PRIVACY.md), [security policy](./SECURITY.md), [changelog](./CHANGELOG.md), and [detailed workflow specification](./docs/workflow-spec.en.md), or [contribute](./CONTRIBUTING.md).

<details>
<summary>Developer &amp; power-user reference (CLI recipes, test suite &amp; layout)</summary>

```bash
# 39-hub bidirectional open-jaw + dynamic Top-16 round-trip + Smart DIY3 sweep
flight-monitor search --from PVG,SHA --to EUROPE --depart 2027-02-05 --depart-end 2027-02-07 \
  --return 2027-02-11 --return-end 2027-02-13 --open-jaw --max-roundtrip-hubs 16 --smart-diy3 \
  --expand-gateways --checked-bags 0 --arrive-before 2027-02-14T09:00:00 --arrive-tz Asia/Shanghai \
  --max-concurrency 6 --check-flex --output quotes.json

# Flexible multi-day price calendar scan
flight-monitor calendar --from BUD --to LTN --start 2027-01-15 --end 2027-02-15

# One-shot ranking + multi-currency Excel + offline HTML dashboard + .ics calendar
flight-monitor query --config cfg.yaml --input quotes.json \
  --export-excel-dir exports --export-html-dir exports --export-ics-dir exports \
  --lang en --display-currency USD

# Read-only upstream API drift check
flight-monitor watch-upstream --check-github

# Ongoing SQLite price watch + alerts
flight-monitor init <task_key> --config config.yaml
flight-monitor gate <task_key>
flight-monitor fx <task_key> --run-id <run_id> --live
flight-monitor ingest <task_key> --run-id <run_id> --input quotes.json --export-excel --export-html --export-ics --render-brief --lang en --display-currency USD
flight-monitor buy-advice <task_key> --lang en
flight-monitor notify <task_key> --provider telegram --webhook-url <https_url> --chat-id <id> --dry-run

# Local Chrome CDP verification + optional L3 screenshots & WebP compression
.\fcli.ps1 verify-cdp --plan quotes.json --output extra.json --evidence-dir exports/evidence --verify-l3 --max-l3 6 --compress-evidence

# Run Gemini App Edition test suite
uv run python -B -X utf8 -m unittest discover -s .agents/skills/flight-monitor/tests -p "test_*.py" -v
```

```text
gemini-app/                                   # Isolated Gemini App Edition
├── README.md / README.zh-CN.md               # English & Simplified Chinese guides
├── CHANGELOG.md                              # Release history
├── PRIVACY.md / SECURITY.md / CONTRIBUTING.md / LICENSE
├── pyproject.toml / uv.lock                  # PEP 621 package (3 runtime deps)
├── fcli.ps1 / fcli.sh                        # Windows & POSIX launchers
├── AGENTS.md                                 # Gemini App guardrails & safety rules
├── flight_monitor/                           # CLI & MCP entrypoints
├── docs/                                     # Logo, visuals, samples & full specs
└── .agents/skills/flight-monitor/            # Core scripts, local Chrome verifier, DBs & tests
```

*(Runtime folders `monitors/` and `exports/` are `.gitignore`d so personal searches, ledgers, and screenshots always stay strictly on your machine.)*

</details>
