<div align="center">

<img src="./docs/assets/flight-monitor-logo.svg" alt="Flight Monitor" width="80" height="80" />

# Flight Monitor

Find genuinely cheap flights across whole regions — with baggage, layover and visa rules checked in one place.

[![Release](https://img.shields.io/github/v/release/suirinx/flight-monitor?style=flat-square&color=0f766e&label=Release)](https://github.com/suirinx/flight-monitor/releases/latest)
[![CI](https://img.shields.io/github/actions/workflow/status/suirinx/flight-monitor/ci.yml?branch=main&style=flat-square&label=CI)](https://github.com/suirinx/flight-monitor/actions/workflows/ci.yml)
[![Live Demo](https://img.shields.io/badge/Demo-Interactive%20Dashboard-0284c7?style=flat-square)](https://suirinx.github.io/flight-monitor/)
[![License: MIT](https://img.shields.io/badge/License-MIT-10b981?style=flat-square)](./LICENSE)
[![Read-Only · Local-First](https://img.shields.io/badge/Privacy-Read--Only%20%C2%B7%20Local--First-0f172a?style=flat-square)](./PRIVACY.md)

**[Downloads](#downloads-and-setup) · [Live Demo](https://suirinx.github.io/flight-monitor/) · [What’s new](./CHANGELOG.md) · [简体中文](./README.zh-CN.md)**

<img src="./docs/images/en/html-dashboard.webp" alt="Flight Monitor offline deal dashboard" width="100%" />

</div>

## Is that lowest ticket still cheap after bags, layovers, and visas?

The cheapest fare in a search list can double once you add a checked bag, jump in price right before checkout, or route you through an airport that quietly requires a transit visa. **Flight Monitor** searches across whole regions, checks real checkout prices in a live browser, and flags baggage fees and visa requirements for **your actual passport** before you buy.

> Strictly read-only and local-first by design: Flight Monitor **never books tickets, never asks for passport numbers or payment cards, never pays, and never bypasses CAPTCHAs**. Your searches and price history stay on your own computer.

### Start with one sentence — or open the live demo first

1. **[Open the live demo](https://suirinx.github.io/flight-monitor/)** (nothing to install): explore the offline interactive webpage you get after every search — switch between **Top Picks**, **Hassle-Free Transit**, **Checked-Bag Included**, and **Best by Airport**, inspect flight timelines and same-flight prices across booking sites, compare up to 3 options side by side, or download the [sample Excel workbook](./docs/examples/sample-flight-deals-en.xlsx).
2. **Ask naturally in your AI assistant**: open your downloaded folder in your AI tool and simply say *"I want to travel to Europe next February — help me find the cheapest flights."* It asks a few short, optional questions about dates, destinations, your passport and existing visas, and whether you need checked baggage (skip anything to use sensible defaults).
3. **Decide in 30 seconds**: it sweeps across whole regions (such as nearly 40 European hubs across every date in your window), cross-checks live prices on **Google Flights** and **Trip.com** in a real browser, walks top picks right up to the step before payment with screenshots as proof, and hands you a single-file **offline webpage**, a **multi-sheet Excel workbook**, and a ready-to-import **`.ics` calendar file**.

One-way trips, round trips, **different arrival/departure cities** (*fly into Madrid, home from Barcelona*), **nearby rail-hub departures**, and **separate-ticket combos** are all calculated end-to-end. Built-in baggage estimates for 54 airlines and visa rules for 40+ passports (plus 199 destinations for PRC passports) automatically catch airport swaps, self-transfer bag rechecks, electronic travel authorizations, and risky "hidden-city" throwaway tickets that prohibit checked luggage. Want to watch a route over time? You can also keep a local price history with calm **Buy Now / Book Soon / Wait** guidance and optional scheduled checks (schedules start disabled until you turn them on yourself).

### What you get after a search

<table>
  <tr>
    <td align="center" width="50%"><img src="./docs/images/en/hero-workflow.webp" alt="Natural conversation intake and whole-region search" /><br /><sub>Natural conversation &amp; whole-region search</sub></td>
    <td align="center" width="50%"><img src="./docs/images/en/excel-top-picks.webp" alt="Multi-currency Excel workbook with baggage, visa alerts, and price chart" /><br /><sub>Multi-currency Excel, visa alerts &amp; price chart</sub></td>
  </tr>
</table>

- **Offline deal webpage** ([Live Demo ↗](https://suirinx.github.io/flight-monitor/) · [Local sample](./docs/examples/sample-flight-deals-en.html)): one self-contained file that opens even without internet. Filter by board, date, stops, checked bags, or hide throwaway fares on the left; inspect timelines, multi-site price comparisons, baggage/visa notes, direct verification links, and 3-way side-by-side comparisons on the right.
- **Multi-sheet Excel workbook** ([Sample `.xlsx`](./docs/examples/sample-flight-deals-en.xlsx)): color-coded summary in `CNY`, `USD`, `EUR`, `GBP`, `JPY`, and more, full segment details, every searched flight preserved for filtering, and an embedded price-trend chart once you track 2+ runs.
- **Flight calendar & drop alerts**: standard `.ics` calendar events in accurate airport timezones with 24h and 3h check-in reminders, plus optional sanitized Telegram, Feishu, Discord, or Bark alerts for ongoing price watches.

## Downloads and setup

Pick the standalone bundle built for your AI tool — each `.zip` is packaged separately with only the files your tool needs, ready to unzip and use with no Git required.

| Bundle | AI Tool | Notes |
| :--- | :--- | :--- |
| **[Antigravity Bundle (.zip)](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-antigravity.zip)** *(~395 KB)* | **Google Antigravity** | Ready out of the box with built-in browser price checks, checkout screenshots, scheduled alerts, and sidebar file preview |
| **[Gemini App Bundle (.zip)](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-gemini-app.zip)** *(~430 KB)* | **Gemini App** | Built specifically for Gemini App; works alongside a separate local Chrome window for live price checks — see [Gemini App Guide](./gemini-app/README.md) |

> Both bundles and verification checksums are available on the [releases page](https://github.com/suirinx/flight-monitor/releases/latest).

### Get started in 3 steps

Requires **Python 3.11+** and **[uv](https://docs.astral.sh/uv/)** *(only 3 lightweight dependencies; optional `ffmpeg` to compress saved screenshots)*:

1. Download and unzip the `.zip` bundle for your AI tool above.
2. Open a terminal inside the unzipped folder and run the one-time setup and self-check:
   ```bash
   cd flight-monitor-antigravity
   uv sync

   ./fcli.sh doctor        # macOS / Linux / Git Bash
   .\fcli.ps1 doctor       # Windows PowerShell
   ```
3. Open that folder in **Google Antigravity** (or **Gemini App**, after opening a separate Chrome window as shown in the [Gemini App Guide](./gemini-app/README.md)) and say: *"I want to travel — help me find the cheapest flights."*

You can also try it directly from the command line or connect it to any MCP-compatible AI client (commands are tucked into the developer section below).

## Before you book

Flight Monitor compares fares across independent sources, merges duplicate codeshare listings for the same physical flight, flags unusually cheap single-site outliers as possible stale fares, and checks top picks right up to the step before payment with screenshots saved as proof.

Live airfares and seat availability can still change by the minute. Flight Monitor always stops before passenger details, passport numbers, or payment — click the direct airline or booking-site link to review fare and baggage rules yourself before purchasing. If a website shows a CAPTCHA or login wall, Flight Monitor stops cleanly and reports the gap honestly without bypassing it. Upstream API checks are strictly read-only and never change code without your approval.

## Open source and privacy

Flight Monitor uses the [MIT license](./LICENSE). Read the [privacy guide](./PRIVACY.md), [security policy](./SECURITY.md), [changelog](./CHANGELOG.md), and [detailed workflow specification](./docs/workflow-spec.en.md), or [contribute](./CONTRIBUTING.md).

<details>
<summary>Developer &amp; power-user reference (CLI, MCP, Git sparse-checkout &amp; tests)</summary>

### Try via CLI (`uvx`) or connect as a local MCP server

```bash
# Check environment and built-in airport, baggage, and visa databases
uvx --from git+https://github.com/suirinx/flight-monitor flight-monitor doctor

# Run a quick keyless flight search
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

### Git sparse-checkout & local bundle build

```bash
# Antigravity Edition only (excludes gemini-app/)
git clone --filter=blob:none --no-checkout https://github.com/suirinx/flight-monitor.git flight-monitor-antigravity
cd flight-monitor-antigravity && git sparse-checkout init --no-cone && git sparse-checkout set '/*' '!/gemini-app/' && git checkout

# Gemini App Edition only (downloads only gemini-app/)
git clone --filter=blob:none --sparse https://github.com/suirinx/flight-monitor.git flight-monitor-gemini
cd flight-monitor-gemini && git sparse-checkout set gemini-app

# Build & smoke-verify both isolated Release zip bundles locally
uv run python -B -X utf8 .github/scripts/build_release_zips.py --out-dir dist --verify
```

### Common CLI recipes & test suites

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

# Run test suites for both editions
uv run python -B -X utf8 -m unittest discover -s .agents/skills/flight-monitor/tests -p "test_*.py" -v
cd gemini-app && uv run python -B -X utf8 -m unittest discover -s .agents/skills/flight-monitor/tests -p "test_*.py" -v
```

### Repository layout

```text
flight-monitor/                               # Google Antigravity Edition (default root)
├── README.md / README.zh-CN.md               # English & Simplified Chinese homepages
├── CHANGELOG.md                              # Bilingual release history
├── PRIVACY.md / SECURITY.md / CONTRIBUTING.md / LICENSE
├── pyproject.toml / uv.lock                  # PEP 621 package (3 runtime deps)
├── fcli.ps1 / fcli.sh                        # Windows & POSIX launchers
├── AGENTS.md                                 # Antigravity guardrails & safety rules
├── flight_monitor/                           # CLI & MCP entrypoints
├── .github/                                  # CI, bundle packaging & GitHub Pages workflows
├── docs/                                     # Logo, visuals, live demo page, samples & full specs
├── .agents/skills/flight-monitor/            # Core scripts, airport/baggage/visa DBs & tests
└── gemini-app/                               # Isolated Gemini App Edition
```

*(Runtime folders `monitors/` and `exports/` are `.gitignore`d so personal searches, ledgers, and screenshots always stay strictly on your machine.)*

</details>
