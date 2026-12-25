<div align="center">

<img src="./docs/assets/flight-monitor-logo.svg" alt="Flight Monitor" width="80" height="80" />

# Flight Monitor — AI Flight Finder

Find genuinely cheap flights across whole regions — verified live before you book.

[![Download Antigravity Bundle](https://img.shields.io/badge/Antigravity%20Bundle-Download%20.zip-0f766e?style=flat-square)](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-antigravity.zip)
[![Download Gemini App Bundle](https://img.shields.io/badge/Gemini%20App%20Bundle-Download%20.zip-1d4ed8?style=flat-square)](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-gemini-app.zip)
[![Release](https://img.shields.io/github/v/release/suirinx/flight-monitor?style=flat-square&color=0f766e&label=Release)](https://github.com/suirinx/flight-monitor/releases/latest)
[![CI](https://img.shields.io/github/actions/workflow/status/suirinx/flight-monitor/ci.yml?branch=main&style=flat-square&label=CI)](https://github.com/suirinx/flight-monitor/actions/workflows/ci.yml)
[![Live Demo](https://img.shields.io/badge/Demo-Interactive%20Dashboard-0284c7?style=flat-square)](https://suirinx.github.io/flight-monitor/)
[![License: MIT](https://img.shields.io/badge/License-MIT-10b981?style=flat-square)](./LICENSE)
[![Read-Only: Never Books](https://img.shields.io/badge/Safety-Read--Only%20%C2%B7%20Never%20Books-0f172a?style=flat-square)](./PRIVACY.md)

**[Download Your Edition](#choose-your-edition) · [Live Demo](https://suirinx.github.io/flight-monitor/) · [Get started](#get-started) · [What’s new](./CHANGELOG.md) · [简体中文](./README.zh-CN.md)**

<img src="./docs/images/en/html-dashboard.webp" alt="Flight Monitor interactive offline deal dashboard" width="100%" />

</div>

## Choose your edition

Flight Monitor publishes **separate, slim standalone Release bundles** for each AI agent (like iOS vs Android, with more agent editions to follow) — download ONLY the files for your tool, with zero extra agent folders, CI workflows, tests, or marketing images:

| Your AI Tool | Direct Standalone Download *(Recommended · No Git)* | What's Inside | Guide |
| :--- | :--- | :--- | :--- |
| **Google Antigravity** | **[Download Antigravity Bundle (.zip) ⬇](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-antigravity.zip)** *(~395 KB)* | Built-in isolated browser verification, L3 proof, `--depart-after` 3-layer earliest-departure guard, `--gf-currency auto` anti-`"Oops"` fallback, unified v1.1 offline HTML workbench, Sidecar `<automation-card>` & File Preview sidebar | See [Get started](#get-started) |
| **Gemini App** | **[Download Gemini App Bundle (.zip) ⬇](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-gemini-app.zip)** *(~430 KB)* | Zero-dependency local Chrome CDP verifier (`verify-cdp`), `--depart-after` 3-layer earliest-departure guard, `--gf-currency auto` fallback, Hidden-City throwaway-ticket audit, unified v1.1 offline HTML workbench | [Gemini App Guide →](./gemini-app/README.md) |

> **Zero-bloat guarantee**: Each Release `.zip` is strictly isolated and contains only the runtime scripts, static airport/baggage/visa databases, and rules for that single agent. See [GitHub Releases](https://github.com/suirinx/flight-monitor/releases/latest) for both bundles and `SHA256SUMS.txt`.

## Is that low fare still cheap once you check bags, transfers, and visas?

A teaser fare can double the moment you add a checked bag, turn out to be a stale ghost price at checkout, or route you through a layover that quietly requires a transit visa. **Flight Monitor** sweeps whole regions for real bookable flights, verifies the live pre-payment total in a real browser, and flags baggage fees and visa rules for **your actual passport** — so you can decide in 30 seconds instead of juggling twenty tabs at midnight.

> Strictly read-only and local-first by design: Flight Monitor never books tickets, never asks for passport numbers or payment cards, never bypasses CAPTCHAs, and keeps your searches and SQLite history strictly on your own machine.

### Start with one sentence — or explore the live demo first

1. **[Open the live interactive demo](https://suirinx.github.io/flight-monitor/)** in your browser (nothing to install): explore the unified v1.1 split-pane workbench shared by both editions — with **Main TOP10**, **Zero Transit-Visa TOP5**, **Checked-Bag TOP5**, **Best by Airport TOP10**, **All Searched**, and **Held / Excluded** boards, click any flight for its boarding-pass timeline, **same-flight multi-seller quote comparison**, and **Browser Cross-Check Direct Links**, compare up to 3 side by side, or inspect the [sample Excel workbook](./docs/examples/sample-flight-deals-en.xlsx).
2. **Talk naturally in your AI agent** — open this workspace in **Antigravity** (or connect `flight-monitor-mcp` to any MCP client) and simply say *"I want to travel to Europe next February — find me the cheapest way to go."* It asks a few short, optional questions (skip anything to use smart defaults), sweeps up to **39 European hubs** (plus built-in presets for Japan, UK, SE Asia, US, Australia/NZ, and the Gulf) across every date in your window, cross-checks **Google Flights** and **Trip.com** in a real browser, and walks top picks right up to the step before payment.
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
| **Unified Offline HTML Workbench** | Single file, zero CDN, works offline (identical across Antigravity & Gemini App). Left list, right boarding-pass inspector: departure-date price strip, 6 boards incl. **All Searched** & **Held / Excluded**, filters (**L3 Verified**, **Direct Airline**, hide Hidden-City, stops, checked bag), sorting by **Est. +20kg Bag** or **Cutoff Buffer**, flight-vs-layover time bars, **multi-seller quote comparison**, **Browser Cross-Check Direct Links**, 3-way compare, price trends, and a phone-friendly bottom sheet. | [Live Demo ↗](https://suirinx.github.io/flight-monitor/) · [Local HTML](./docs/examples/sample-flight-deals-en.html) |
| **Verified Multi-Currency Excel** | Color-coded **Top Picks Overview** in `CNY`, `USD`, `EUR`, `GBP`, `JPY`, etc., rank-ordered **Ticket Details**, an untruncated **Full Search Archive**, and an embedded **Price History Chart** (`≥ 2` runs). | [Sample `.xlsx`](./docs/examples/sample-flight-deals-en.xlsx) |
| **Calendar `.ics` & Price Watch** | Accurate airport-timezone `.ics` events with 24h & 3h check-in reminders, SQLite price-drop history, ±3-day flex scans, and optional sanitized **Telegram / Feishu / Discord / Bark** alerts. | Built into every `query` & `ingest` run |

## Get started

Requires **Python 3.11+** and **[uv](https://docs.astral.sh/uv/)** *(3 tiny runtime dependencies, `< 80 ms` startup; optional `ffmpeg` for WebP screenshot compression)*.

| Method | Best for | Setup *(Zero Extra Files)* |
| :--- | :--- | :--- |
| **Google Antigravity Bundle *(Recommended)*** | Using **Antigravity** with built-in browser cross-checks, L3 proof & File Preview sidebar | Download **[`flight-monitor-antigravity.zip`](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-antigravity.zip)** → unzip → `uv sync` → open in **Antigravity** |
| **Gemini App Bundle *(Recommended)*** | Using **Gemini App** with local Chrome CDP (`verify-cdp`) & Hidden-City audit | Download **[`flight-monitor-gemini-app.zip`](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-gemini-app.zip)** → unzip → `uv sync` → open in **Gemini App** |
| **Instant CLI run (`uvx`)** | Trying a live search in 30 seconds without downloading anything | Run one `uvx` command directly in your terminal |
| **Local MCP Server** | Plugging flight search & buy-timing tools into any MCP client | Paste one JSON block using `flight-monitor-mcp` |

**1. Google Antigravity users (Antigravity files only — no Gemini App clutter):**

1. Download **[`flight-monitor-antigravity.zip`](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-antigravity.zip)** and unzip it.
2. Initialize dependencies and run the self-check inside `flight-monitor-antigravity/`:
   ```bash
   cd flight-monitor-antigravity
   uv sync

   ./fcli.sh doctor        # macOS / Linux / Git Bash
   .\fcli.ps1 doctor       # Windows PowerShell
   ```
3. Open `flight-monitor-antigravity` in **Google Antigravity** and say: *"I want to travel — help me find the cheapest flights!"*

**2. Gemini App users (Gemini App files only — no Antigravity clutter):**

1. Download **[`flight-monitor-gemini-app.zip`](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-gemini-app.zip)** and unzip it.
2. Run `uv sync` and `./fcli.sh doctor` (or `.\fcli.ps1 doctor`) inside `flight-monitor-gemini-app/`, then follow the [Gemini App Guide](./gemini-app/README.md) to launch an isolated Chrome CDP window and open the folder in **Gemini App**.

**3. Try via CLI (`uvx`) or connect as a local MCP server:**

```bash
# Check environment, 405 airports, 54 baggage carriers & 40+ passport visa rules
uvx --from git+https://github.com/suirinx/flight-monitor flight-monitor doctor

# Run a 2-second zero-API-key flight search
uvx --from git+https://github.com/suirinx/flight-monitor flight-monitor search --from STN --to BCN --depart 2027-01-16 --providers ryanair,kiwi
```

```json
{
  "mcpServers": {
    "flight-monitor": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/suirinx/flight-monitor", "flight-monitor-mcp"]
    }
  }
}
```

## Before you book

Flight Monitor cross-checks fares across independent sources, merges codeshare twins (like `FM870` ≈ `MU8640`), flags suspicious single-source discounts as suspected phantom cache fares, and verifies top picks on live pre-payment checkout pages with compressed WebP screenshots as proof.

Live airfares can still shift by the minute. Flight Monitor stops strictly before passenger, passport, or payment fields — you click the direct airline or OTA link to review fare rules and complete booking yourself. If a site shows a CAPTCHA or forces a login wall, Flight Monitor stops respectfully without bypassing it and reports the gap honestly. Upstream API checks are read-only and never change code without your explicit approval.

## Open source and privacy

Flight Monitor uses the [MIT license](./LICENSE). Read the [privacy guide](./PRIVACY.md), [security policy](./SECURITY.md), [changelog](./CHANGELOG.md), and [detailed workflow specification](./docs/workflow-spec.en.md), or [contribute](./CONTRIBUTING.md).

<details>
<summary>Developer sparse-checkout, power-user CLI recipes, test suite &amp; repository layout</summary>

```bash
# Developers who prefer Git without downloading the other edition can use sparse-checkout:
# Antigravity Edition only (excludes gemini-app/)
git clone --filter=blob:none --no-checkout https://github.com/suirinx/flight-monitor.git flight-monitor-antigravity
cd flight-monitor-antigravity && git sparse-checkout init --no-cone && git sparse-checkout set '/*' '!/gemini-app/' && git checkout

# Gemini App Edition only (downloads only gemini-app/)
git clone --filter=blob:none --sparse https://github.com/suirinx/flight-monitor.git flight-monitor-gemini
cd flight-monitor-gemini && git sparse-checkout set gemini-app

# Build & smoke-verify both isolated Release zip bundles locally
uv run python -B -X utf8 .github/scripts/build_release_zips.py --out-dir dist --verify
```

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

# Run all 39 cross-platform unit & end-to-end test suites (Antigravity Edition)
uv run python -B -X utf8 -m unittest discover -s .agents/skills/flight-monitor/tests -p "test_*.py" -v

# Run all 42 test suites for the isolated Gemini App Edition
cd gemini-app && uv run python -B -X utf8 -m unittest discover -s .agents/skills/flight-monitor/tests -p "test_*.py" -v
```

```text
flight-monitor/                               # Antigravity Edition (v1.1.0, default root)
├── README.md                                 # English homepage (this file)
├── README.zh-CN.md                           # Simplified Chinese homepage
├── CHANGELOG.md                              # Bilingual release history
├── PRIVACY.md / SECURITY.md / CONTRIBUTING.md
├── LICENSE                                   # MIT License
├── pyproject.toml / uv.lock                  # PEP 621 package (flight-monitor & flight-monitor-mcp, 3 deps)
├── fcli.ps1 / fcli.sh                        # Fast Windows & POSIX launchers
├── AGENTS.md                                 # Antigravity Edition guardrails & safety rules
├── flight_monitor/                           # Packaged CLI & MCP entrypoints for uvx / pip
├── .github/workflows/                        # CI (tests both editions), canary, GitHub Pages & PyPI workflows
├── docs/
│   ├── assets/flight-monitor-logo.svg        # Brand mark
│   ├── pages/index.html                      # GitHub Pages zero-CDN bilingual demo launcher
│   ├── images/en/ & docs/images/zh/          # Language-separated WebP visuals
│   ├── examples/                             # Sanitized EN & ZH sample .html & .xlsx files
│   └── workflow-spec.en.md                   # Detailed English architecture & rules guide (Antigravity Edition)
├── .agents/skills/flight-monitor/
│   ├── SKILL.md                              # 5-stage Antigravity execution workflow
│   ├── assets/                               # 405 airports, 54 baggage fees, 40+ passport & 199-country visa DBs
│   ├── scripts/                              # CLI, regional & Smart DIY3 engine, HTML/Excel/ICS exporters & MCP server
│   └── tests/                                # 39 unit & end-to-end test suites
└── gemini-app/                               # Isolated Gemini App Edition (standalone directory, 42 test suites)
    ├── README.md / README.zh-CN.md           # Gemini App Edition guides (EN / ZH)
    ├── AGENTS.md                             # Gemini App Edition rules & Chrome CDP preflight
    ├── fcli.ps1 / fcli.sh / pyproject.toml   # Independent launchers & lockfile
    ├── docs/                                 # Gemini App workflow specs & sample outputs
    └── .agents/skills/flight-monitor/        # Includes cdp_verifier.py, evidence_compressor.py & unified v1.1 HTML workbench
```

*(Runtime folders `monitors/` and `exports/` are `.gitignore`d so personal searches, SQLite ledgers, dashboards, Excel files, and checkout screenshots always stay strictly on your machine.)*

</details>
