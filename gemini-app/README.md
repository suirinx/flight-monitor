<div align="center">

<img src="./docs/assets/flight-monitor-logo.svg" alt="Flight Monitor" width="80" height="80" />

# Flight Monitor — Gemini App Edition

Find genuinely cheap flights across whole regions in **Gemini App** — verified live via local Chrome CDP before you book.

[![Download Gemini App Bundle](https://img.shields.io/badge/Download%20Gemini%20App%20Bundle-.zip%20~430KB-1d4ed8?style=flat-square)](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-gemini-app.zip)
[![Antigravity Edition](https://img.shields.io/badge/Antigravity%20Edition-Main%20Page-0f766e?style=flat-square)](../README.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-10b981?style=flat-square)](./LICENSE)
[![Read-Only: Never Books](https://img.shields.io/badge/Safety-Read--Only%20%C2%B7%20Never%20Books-0f172a?style=flat-square)](./PRIVACY.md)

**[Direct Download .zip ⬇](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-gemini-app.zip) · [Why Gemini App Edition?](#what-makes-the-gemini-app-edition-different) · [Get started](#get-started) · [What’s new](./CHANGELOG.md) · [Main Page](../README.md) · [简体中文](./README.zh-CN.md)**

<img src="./docs/images/en/html-dashboard.webp" alt="Flight Monitor interactive offline deal dashboard" width="100%" />

</div>

## What makes the Gemini App Edition different?

> **Target tool**: This self-contained `gemini-app/` directory is built specifically for **Gemini App** (and any terminal-capable AI workspace without Antigravity's built-in `webview_browser` subagent). It is completely isolated from the root **[Antigravity Edition](../README.md)**.

- **Zero-dependency Local Chrome CDP Verifier (`cdp_verifier.py` / `verify-cdp`)**: Connects strictly to local loopback (`127.0.0.1` / `[::1]` with IPv6 fallback) on a user-launched isolated Chrome instance (`--remote-debugging-port=9222`), cross-checking Google Flights & Trip.com in isolated tabs, capturing L3 checkout screenshots, compressing WebP evidence via `evidence_compressor.py`, and stopping cleanly on CAPTCHAs or login walls.
- **Hidden-City (Throwaway-Ticket) Audit**: Flags suspicious single-source fares (>45% and ≥¥1,500 lower) and Kiwi/L3 throwaway tickets (`hidden_city: true`), strips free checked-bag eligibility so they never pollute Checked-Bag TOP5, and renders a red badge + one-click hide toggle in HTML.
- **3-Layer Earliest-Departure Filter (`--depart-after`) & Currency Auto-Fallback (`--gf-currency auto`)**: Enforces earliest departure cutoffs across `search`, `verify-cdp`, and `merge-quotes`, and automatically retries currency-free Google Flights `url_fallback` links if overseas/cloud IPs hit `"Oops"`.
- **Unified Offline HTML Workbench (`flight-monitor-workbench-v1.1`)**: Single-file zero-CDN split-pane HTML workbench shared identically with Antigravity — combining date ribbon, 6 boards (incl. **All Searched** `search_archive` & **Held / Excluded**), same-flight multi-seller quote comparison, Hidden-City badge & toggle, flight/layover ratio bars, interactive SVG price-trend modal, 3-way compare, boarding-pass timeline, and one-click **Browser Cross-Check Direct Links** (with currency-free Google Flights fallbacks).

## Is that low fare still cheap once you check bags, transfers, and visas?

A teaser fare can double the moment you add a checked bag, turn out to be a stale ghost price at checkout, or route you through a layover that quietly requires a transit visa. **Flight Monitor** sweeps whole regions for real bookable flights, verifies the live pre-payment total in a real browser, and flags baggage fees and visa rules for **your actual passport** — so you can decide in 30 seconds instead of juggling twenty tabs at midnight.

> Strictly read-only and local-first by design: Flight Monitor never books tickets, never asks for passport numbers or payment cards, never bypasses CAPTCHAs, and keeps your searches and SQLite history strictly on your own machine.

### Start with one sentence — or explore the live demo first

1. **[Open the live interactive demo](https://suirinx.github.io/flight-monitor/)** in your browser (nothing to install) to switch between **Main TOP10**, **Zero Transit-Visa TOP5**, **Checked-Bag TOP5**, and **Best by Airport TOP10**, toggle **Est. +20kg Bag** sorting, or inspect the [sample Excel workbook](./docs/examples/sample-flight-deals-en.xlsx).
2. **Talk naturally in Gemini App** — open this `gemini-app/` directory in **Gemini App** (or connect `flight-monitor-mcp` to any MCP client) and simply say *"I want to travel to Europe next February — find me the cheapest way to go."* Before browser checks begin, it gives you the exact one-line command to launch an isolated local Chrome CDP window (`--remote-debugging-port=9222`), sweeps up to **39 European hubs** across every date in your window, runs `verify-cdp` against **Google Flights** and **Trip.com**, and captures pre-payment L3 proof screenshots.
3. **Decide cleanly offline** with a zero-CDN interactive HTML dashboard, a multi-currency Excel workbook (preserving every searched flight plus an automatic price-trend chart), an `.ics` calendar file, and calm **`BUY_NOW` / `BOOK_SOON` / `WATCH_WAIT`** timing guidance.

Every search supports **open-jaw routes** (*fly into Madrid, home from Barcelona*), optional **Smart DIY3** (*intercontinental gateway + European low-cost hop*) and nearby-hub rail/air combos, transparent **54-airline `+20kg` baggage estimates**, and **40+ global passport & 199-country PRC visa rules** across `405` airports — automatically catching `ESTA`, `UK ETA`, airport swaps (`LHR→STN`), self-transfers, and double-Schengen layovers. Choose **Hybrid Mode** *(default: fast keyless sweep + real Chrome cross-check + L3 proof)*, **Browser-Only Mode** *(independent Chrome scan without aggregator APIs)*, or **Dual-Compare Mode** *(both paths merged side-by-side into one ledger)*.

### Inside a search

<table>
  <tr>
    <td align="center" width="50%"><img src="./docs/images/en/hero-workflow.webp" alt="Guided conversation intake and concurrent regional search" /><br /><sub>Natural conversation &amp; whole-region sweep</sub></td>
    <td align="center" width="50%"><img src="./docs/images/en/excel-top-picks.webp" alt="Multi-sheet Excel workbook with baggage estimates, visa alerts, and price chart" /><br /><sub>Multi-currency Excel, visa alerts &amp; trend chart</sub></td>
  </tr>
</table>

| Output | What it gives you | Sample |
| :--- | :--- | :--- |
| **Unified Offline HTML Workbench** | Single file, zero CDN, works offline. Switch across 6 boards (incl. **All Searched** & **Held / Excluded**), compare multiple sellers per flight, open quick-verify links, hide Hidden-City fares, filter **L3 Verified / Direct Airline**, sort by **Est. +20kg Bag / Cutoff Buffer**, and view interactive price trends. | [Live Demo ↗](https://suirinx.github.io/flight-monitor/) · [Local HTML](./docs/examples/sample-flight-deals-en.html) |
| **Verified Multi-Currency Excel** | Color-coded **Top Picks Overview** in `CNY`, `USD`, `EUR`, `GBP`, `JPY`, etc., rank-ordered **Ticket Details**, an untruncated **Full Search Archive**, and an embedded **Price History Chart** (`≥ 2` runs). | [Sample `.xlsx`](./docs/examples/sample-flight-deals-en.xlsx) |
| **Calendar `.ics` & Price Watch** | Accurate airport-timezone `.ics` events with 24h & 3h check-in reminders, SQLite price-drop history, ±3-day flex scans, and optional sanitized **Telegram / Feishu / Discord / Bark** alerts. | Built into every `query` & `ingest` run |

## Get started

Requires **Python 3.11+** and **[uv](https://docs.astral.sh/uv/)** *(3 tiny runtime dependencies, `< 80 ms` startup; optional `ffmpeg` for WebP screenshot compression)*.

| Method | Best for | Setup *(Zero Extra Files)* |
| :--- | :--- | :--- |
| **Download Gemini App Bundle *(Recommended · No Git)*** | Using **Gemini App** without downloading Antigravity or developer test files | Download **[`flight-monitor-gemini-app.zip`](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-gemini-app.zip)** → unzip → `uv sync` → open in **Gemini App** |
| **Local Chrome CDP Verification (`verify-cdp`)** | Running automated loopback Chrome verification on Google Flights & Trip.com without Playwright | Launch isolated Chrome with `--remote-debugging-port=9222`, then run `.\fcli.ps1 verify-cdp` |
| **Local MCP Server** | Plugging flight search & buy-timing tools into any MCP client | Point MCP config to `flight-monitor-mcp` inside the unzipped folder |

**1. Direct download & setup (no full-repo `git clone` needed):**

1. Download **[`flight-monitor-gemini-app.zip`](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-gemini-app.zip)** (~430 KB, Gemini App Edition only) and unzip it.
2. Run dependency setup & self-check inside `flight-monitor-gemini-app/`:

```bash
cd flight-monitor-gemini-app
uv sync

./fcli.sh doctor        # macOS / Linux / Git Bash
.\fcli.ps1 doctor       # Windows PowerShell
```

**2. Start an isolated local Chrome CDP window before browser verification:**

```powershell
# Windows PowerShell (keeps your daily Chrome tabs and profile untouched)
& "C:\Program Files\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --user-data-dir="$env:TEMP\flight-monitor-chrome-cdp"

# Verify loopback CDP connectivity
.\fcli.ps1 verify-cdp --probe-only
```

3. Open `flight-monitor-gemini-app/` in **Gemini App** and simply say: *"I want to travel — help me find the cheapest flights!"*

*(Using **Google Antigravity** instead? Download **[`flight-monitor-antigravity.zip`](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-antigravity.zip)** or return to the [Main Page](../README.md).)*

## Before you book

Flight Monitor cross-checks fares across independent sources, merges codeshare twins (like `FM870` ≈ `MU8640`), flags suspicious single-source discounts as suspected phantom cache fares, and verifies top picks on live pre-payment checkout pages with compressed WebP screenshots as proof.

Live airfares can still shift by the minute. Flight Monitor stops strictly before passenger, passport, or payment fields — you click the direct airline or OTA link to review fare rules and complete booking yourself. If a site shows a CAPTCHA or forces a login wall, Flight Monitor stops respectfully without bypassing it and reports the gap honestly. Upstream API checks are read-only and never change code without your explicit approval.

## Open source and privacy

Flight Monitor uses the [MIT license](./LICENSE). Read the [privacy guide](./PRIVACY.md), [security policy](./SECURITY.md), [changelog](./CHANGELOG.md), and [detailed workflow specification](./docs/workflow-spec.en.md), or [contribute](./CONTRIBUTING.md).

<details>
<summary>Power-user CLI recipes, test suite &amp; repository layout</summary>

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

# Read-only upstream API & scraper drift check (never edits code automatically)
flight-monitor watch-upstream --check-github

# Ongoing SQLite price watch + dashboard + .ics + buy-timing advice + sanitized HTTPS webhook
flight-monitor init <task_key> --config config.yaml
flight-monitor gate <task_key>
flight-monitor fx <task_key> --run-id <run_id> --live
flight-monitor ingest <task_key> --run-id <run_id> --input quotes.json --export-excel --export-html --export-ics --render-brief --lang en --display-currency USD
flight-monitor buy-advice <task_key> --lang en
flight-monitor notify <task_key> --provider telegram --webhook-url <https_url> --chat-id <id> --dry-run

# Run local Chrome CDP verification + optional L3 screenshots & WebP compression
.\fcli.ps1 verify-cdp --plan quotes.json --output extra.json --evidence-dir exports/evidence --verify-l3 --max-l3 6 --compress-evidence

# Run all 42 cross-platform unit & end-to-end test suites (Gemini App Edition)
uv run python -B -X utf8 -m unittest discover -s .agents/skills/flight-monitor/tests -p "test_*.py" -v
```

```text
gemini-app/                                   # Isolated Gemini App Edition (standalone workspace)
├── README.md                                 # English homepage for Gemini App Edition (this file)
├── README.zh-CN.md                           # Simplified Chinese homepage for Gemini App Edition
├── CHANGELOG.md                              # Gemini App Edition changelog
├── PRIVACY.md / SECURITY.md / CONTRIBUTING.md
├── LICENSE                                   # MIT License
├── pyproject.toml / uv.lock                  # PEP 621 package (3 deps, zero Playwright/Selenium)
├── fcli.ps1 / fcli.sh                        # Fast Windows & POSIX launchers
├── AGENTS.md                                 # Gemini App rules, Chrome CDP preflight & Hidden-City guard
├── flight_monitor/                           # Packaged CLI & MCP entrypoints
├── docs/
│   ├── assets/flight-monitor-logo.svg        # Brand mark
│   ├── pages/index.html                      # Local demo launcher
│   ├── images/en/ & docs/images/zh/          # Language-separated WebP visuals
│   ├── examples/                             # Sanitized EN & ZH sample .html & .xlsx files
│   └── workflow-spec.en.md                   # Detailed English architecture & rules guide (Gemini App Edition)
└── .agents/skills/flight-monitor/
    ├── SKILL.md                              # 5-stage Gemini App execution workflow
    ├── assets/                               # 405 airports, 54 baggage fees, 40+ passport & 199-country visa DBs
    ├── scripts/                              # CLI, cdp_verifier.py, evidence_compressor.py, unified v1.1 HTML workbench & MCP
    └── tests/                                # 42 unit & end-to-end test suites
```

*(Runtime folders `monitors/` and `exports/` are `.gitignore`d so personal searches, SQLite ledgers, dashboards, Excel files, and checkout screenshots always stay strictly on your machine.)*

</details>
