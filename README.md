<div align="center">

# ✈️ Flight Monitor

**Find the cheapest real flights on Earth — just tell your AI agent *"I want to travel."***

<p>
  <strong>English</strong> &nbsp;·&nbsp; <a href="README.zh-CN.md">简体中文</a> &nbsp;·&nbsp; <a href="https://suirinx.github.io/flight-monitor/"><strong>🌐 Live Interactive Demo ↗</strong></a>
</p>

<p>
  <a href="https://suirinx.github.io/flight-monitor/"><img alt="Live Demo" src="https://img.shields.io/badge/demo-live%20dashboard-0f766e?style=flat-square" /></a>
  <a href="https://github.com/suirinx/flight-monitor/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/suirinx/flight-monitor/actions/workflows/ci.yml/badge.svg" /></a>
  <a href="https://github.com/suirinx/flight-monitor/actions/workflows/canary.yml"><img alt="Live Canary" src="https://github.com/suirinx/flight-monitor/actions/workflows/canary.yml/badge.svg" /></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-10b981?style=flat-square" /></a>
  <img alt="Release" src="https://img.shields.io/badge/release-v1.2.0-2563eb?style=flat-square" />
  <img alt="Python" src="https://img.shields.io/badge/Python-3.11%2B-3776ab?style=flat-square&logo=python&logoColor=white" />
  <img alt="uvx Ready" src="https://img.shields.io/badge/install-uvx%20ready-0284c7?style=flat-square" />
  <img alt="MCP Ready" src="https://img.shields.io/badge/MCP-zero--dep%20stdio-7c3aed?style=flat-square" />
  <img alt="Read-Only Safe" src="https://img.shields.io/badge/safety-read--only%20%7C%20never%20books-16a34a?style=flat-square" />
</p>

<img src="docs/images/en/hero-workflow.webp" alt="Guided conversation intake, 39-hub return-first concurrent open-jaw search, flexible price calendar, and SQLite buy-timing advisor" width="100%" />

</div>

---

**Hunting for a genuinely cheap flight shouldn't steal your entire evening.**

Every traveler knows the pain: twenty browser tabs open, clickbait *"from \$199"* fares that double once you add a suitcase, messy exchange rates, and that sinking feeling when you realize a cheap layover quietly requires a transit visa.

**Flight Monitor** turns any **general AI agent** (ready out of the box as an **Antigravity** workspace skill, a **`uvx`-installable CLI**, or a **zero-dependency local MCP server**) into a calm, honest fare hunter built for one thing: **sweeping whole regions for the lowest real-world flights, catching hidden visa & baggage traps for your actual passport, and handing you an interactive HTML dashboard + verified Excel workbook you can decide from in 30 seconds.**

> 🛡️ **Strictly read-only**: Flight Monitor only searches, verifies live pre-payment checkout totals, tracks prices locally in SQLite, and exports clean reports. It **never** books tickets, asks for passport numbers, enters payment details, pays, or bypasses CAPTCHAs.

---

## 💬 Just Say *"I Want to Travel"* — Zero Commands Required

You never have to memorize flags or hand-edit YAML. Open this project in your AI agent and talk like you would to a travel-savvy friend:

1. **You say:** *"I want to visit Europe next February for a week — find me the cheapest flights!"*
2. **Your agent asks 7 quick questions in one turn** *(skip optional items for smart defaults)*:
   - **One-shot search or ongoing price-drop monitor?** *(Default: stateless one-shot search)*
   - **Departure, destination & optional nearby origin gateways?** Open-jaw OK *(e.g. fly into Madrid, fly home from Barcelona)*? Also check nearby intercontinental hubs *(e.g. `HKG/ICN/XMN/CAN` via rail/LCC — **defaults to OFF**)*?
   - **Date windows (with year)** & any hard arrival deadline?
   - **Passport nationality & valid visas you already hold?** *(Supports 40+ global passports & dual passports for accurate transit/ETA alerts — **never asks passport numbers**)*
   - **Do you need checked baggage calculated/included?** Plus stops & budget? *(Default if skipped: **No checked baggage** — bare-fare backpacker lowest price first, with optional Est. +20kg Bag comparison always one click away)*
   - **Check upstream flight APIs (Kiwi / Ryanair / Wizz Air) for updates first?** *(Optional — **defaults to No / skip** if unanswered; if a live search organically hits an API/site change, the agent still proactively notifies you and asks whether to update — never editing code without your approval)*
   - **Which search mode do you prefer?** *(Default if skipped: **① Hybrid / Rule B**)*:
     - **① Hybrid Mode (Rule B · Default)**: Keyless **39-hub regional sweep** (3-call Region Wide-Radar first, return-first priority, dynamic Top-16 round-trip pairing, exact multi-day date windows & intercontinental LCC pruning) + real Chrome Google Flights / Trip.com dual-source cross-check + L3 checkout verification.
     - **② Browser-Only Fallback (Rule A)**: Zero aggregator APIs — real Chrome loads **Google Flights Explore (Round-Trip + One-Way maps scanning 15–25 cities)**, deep-dives **Top 8–10 hubs** + Trip.com Top 6–8 + L3 checkout (~12–18 min) for independent verification.
     - **③ Dual-Compare (Rule A + B)**: Runs continuously in one pass and merges everything into **1 unified ledger** with a dedicated **Mode A vs Mode B Cross-Check** comparison block.
3. **How the Engine Hunts & Verifies Your Fares:**

| Stage | What happens automatically |
|---|---|
| **Stage 1 · Keyless 39-Hub Sweep** *(Hybrid / Dual)* | Sweeps **39 European hubs** (`EUROPE`, incl. `ORY/GVA/LTN`; `EUROPE_CORE` 16-hub alias) via Kiwi MCP (adaptive pacing & 403/429 circuit-breaker), Ryanair, and Wizz Air (auto-skipping intercontinental LCC pairs). Runs **3-call Region Radar → Return-First Inbound → Unmerged Outbound → Dynamic Top-16 Round-Trip** + **Smart DIY3**, queries every date in `--depart-end`/`--return-end` windows individually by default (`--per-day` ON), and archives every hit into `raw_search_records`. |
| **Stage 2 · Real Chrome Cross-Check** | Confirms Chrome remote debugging first so Google Flights & Trip.com are never skipped; opens exact-date links + RT/OW Explore radars, enforces **Branch-and-Bound Valid-vs-Valid multi-day fallback** (`H(other) < V_best`), aligns codeshares by physical flight (`FM870` ≈ `MU8640`), and flags extreme single-source drops (`≥35%` & `≥¥1,500` below peers) as **`⚠ Suspected Phantom Cache Fare`**. |
| **Stage 3 · L3 Pre-Payment Truth-Check** | Verifies top contenders right before passenger/payment entry (`BOOKING_CHECKED`), catches non-through transit baggage (`baggage_recheck_required`) for visa escalation, and saves compressed WebP proof screenshots. |

---

## 🖥️ Live Demo · Offline HTML Dashboard · Multi-Currency Excel · `.ics` Calendar

Try the interactive dashboard directly in your browser right now — zero install required:
**[🌐 Open Live Interactive Demo (GitHub Pages)](https://suirinx.github.io/flight-monitor/)** · **[Local HTML Sample](docs/examples/sample-flight-deals-en.html)** · **[Download Verified Excel Sample `.xlsx`](docs/examples/sample-flight-deals-en.xlsx)**

<p align="center">
  <img src="docs/images/en/html-dashboard.webp" alt="Zero-dependency single-file offline interactive HTML dashboard with live board tabs, L3 and baggage toggles, search, and price trend chart" width="100%" />
</p>

| Deliverable | Why travelers love opening it |
|---|---|
| **🌐 Single-File Offline HTML Dashboard** | Zero CDN, works offline in any browser: switch **Main TOP10 / Zero Transit-Visa TOP5 / Checked-Bag TOP5**, toggle **L3 Verified Only**, **Direct Airline Only**, or **Sort by Est. +20kg Bag**, search by airport/airline instantly, expand full segments, and inspect the interactive SVG price history chart. |
| **📊 Human-Readable Multi-Currency Excel** | Color-coded **Top Picks Overview** (`--display-currency CNY\|USD\|EUR\|GBP\|JPY...` while SQLite stays canonical `CNY`), transparent `Est. With 20kg Bag` columns, rank-ordered **Ticket & Segment Details**, a filterable **Full Search Archive** sheet keeping every searched flight, schedule & price (never truncated!), clickable booking links, and an embedded Excel **Price History LineChart** once `≥ 2` runs exist. |
| **📅 Standard `.ics` Calendar & Buy-Timing Advisor** | Export any top itinerary straight to Apple/Google/Outlook Calendar (`export-ics`, exact UTC times from airport IANA timezones + 24h & 3h check-in reminders), paired with SQLite + Price Insights + ±3-day flex-date **`BUY_NOW` / `BOOK_SOON` / `WATCH_WAIT`** advice. |

<p align="center">
  <img src="docs/images/en/excel-top-picks.webp" alt="Verified multi-sheet Excel Top Picks Overview with baggage estimates, visa alerts, and embedded historical LineChart" width="100%" />
</p>

---

## ✨ What Makes Flight Monitor Different

- **🌍 39-Hub Return-First Sweep, Dynamic Top-16 RT & Exact Multi-Day Windows (`PVG,SHA` → `EUROPE`)**: Built-in presets (`EUROPE` 39 hubs, `EUROPE_CORE` 16 hubs, `EUROPE_GATEWAYS`, `CN_HUBS`, `JP`, `UK`, `SE_ASIA`, `US_WEST`, `US_EAST`, `AU_NZ`, `MEDITERRANEAN`, `NORDIC`, `GULF`) run 3-call Region Wide-Radar first, prioritize return legs, keep multi-airport outbounds unmerged while smart-merging wide inbound/RT metros, dynamically pair Top-16 round-trip hubs, support exact `--depart-end`/`--return-end` multi-day windows (querying every date individually by default via `--per-day` + browser Branch-and-Bound Valid-vs-Valid fallback), and stitch **Smart DIY3** combos (*intercontinental gateway + Ryanair/Wizz Air hop*) with strict UTC & `--arrive-before` pruning.
- **🧳 Optional 54-Carrier Checked-Bag Pre-Screener + Multi-Currency Display**: Bare-fare backpackers always get exact bare-fare filtering (`--checked-bags 0` / `adults_hold_bags: [0]`) and raw `TICKET_TOTAL` first — with transparent `ESTIMATED` +1×20–23kg references across 54 carriers and instant `--display-currency` (`USD`, `EUR`, `GBP`, `JPY`, `HKD`, `SGD`, `AUD`, `CAD`, `CNY`) across Excel, HTML, and briefs.
- **🛂 40+ Global Passports & 199-Country Visa/ETA Safety Net**: Built-in visa & ETA rules covering **US, UK, Canada, Australia, Singapore, Hong Kong, Macao, Taiwan, Japan, South Korea, EU/Schengen + Ireland**, plus a 199-country default-closed **PRC passport** matrix (`405` commercial airports) — automatically flagging `ESTA`, `UK ETA`, `eTA`, `K-ETA`, `ETIAS`, airport swaps (`LHR→STN`), self-transfers, double-Schengen layovers, and foreign domestic hops.
- **🔔 Opt-In Pre-Task Check + Proactive Live-Search Drift Alerts**: Before starting a new task, the agent asks if you'd like a read-only check (`watch-upstream --check-github`) (**skipped by default if unanswered**); additionally, if any normal search organically detects an upstream change (Wizz Air version bump, Kiwi MCP schema error, Ryanair endpoint/schema change, or browser site change), it **proactively informs you and asks whether to update** — never changing a single line of code without your explicit confirmation.
- **🔌 Zero-Clone `uvx` + PyPI-Ready Packaging + Local Stdio MCP + Webhooks**: Run immediately via `uvx`, plug `flight-monitor-mcp` into any MCP-compatible AI agent in 10 seconds, export `.ics` flight calendars, and optionally send sanitized HTTPS price-drop alerts to **Telegram, Feishu, Discord, Bark, or Generic JSON**.
- **🪶 Lean & 100% Local-First**: Strictly **3** Python runtime dependencies (`openpyxl`, `pyyaml`, `tzdata`), `< 80 ms` lazy CLI startup, streaming read-only Excel verification, and WebP screenshot compression (`-93%–95%` disk).

---

## 🚀 Start in 60 Seconds

**Prerequisites:** Python **3.11+** and [uv](https://docs.astral.sh/uv/) *(optional: `ffmpeg` for WebP screenshot compression)*

### Option A — Zero-Clone Instant Run (`uvx`)

```bash
# Check environment, 405 airports, 54 baggage carriers & 40+ passport visa matrices
uvx --from git+https://github.com/suirinx/flight-monitor flight-monitor doctor

# Live 2-second zero-API-key flight search
uvx --from git+https://github.com/suirinx/flight-monitor flight-monitor search --from STN --to BCN --depart 2027-01-16 --providers ryanair,kiwi
```

### Option B — Clone as an AI Agent Workspace (Recommended for Antigravity)

```bash
git clone https://github.com/suirinx/flight-monitor.git
cd flight-monitor
uv sync

./fcli.sh doctor        # macOS / Linux / Git Bash
.\fcli.ps1 doctor       # Windows PowerShell
```

Open `flight-monitor` in your AI agent (such as **Antigravity**) and simply say:
> **"I want to travel — help me find the cheapest flights!"**

### 🔌 Connect as a Standard Local MCP Server *(Any MCP Client)*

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

---

## 🛠️ Power-User CLI, Tests & Repository Layout *(Optional)*

<details>
<summary><strong>Click to view full CLI commands, region sweep examples & repository structure</strong></summary>

```bash
# 39-hub return-first open-jaw + dynamic Top-16 round-trip + Smart DIY3 sweep (exact multi-day windows, bare-fare backpacker, arrival deadline)
flight-monitor search --from PVG,SHA --to EUROPE --depart 2027-02-05 --depart-end 2027-02-07 \
  --return 2027-02-11 --return-end 2027-02-13 --open-jaw --max-roundtrip-hubs 16 --smart-diy3 --checked-bags 0 \
  --arrive-before 2027-02-14T09:00:00 --arrive-tz Asia/Shanghai \
  --max-concurrency 6 --check-flex --output quotes.json

# Flexible multi-day price calendar scan
flight-monitor calendar --from BUD --to LTN --start 2027-01-15 --end 2027-02-15

# Stateless one-shot ranking + verified multi-currency Excel + offline HTML dashboard + .ics calendar
flight-monitor query --config cfg.yaml --input quotes.json \
  --export-excel-dir exports --export-html-dir exports --export-ics-dir exports \
  --lang en --display-currency USD

# Check upstream API schema & OSS flight-scraper updates (read-only; never modifies code automatically)
flight-monitor watch-upstream --check-github

# Recurring SQLite price monitor + HTML dashboard + .ics + buy-timing advice + sanitized HTTPS webhook
flight-monitor init <task_key> --config config.yaml
flight-monitor gate <task_key>
flight-monitor fx <task_key> --run-id <run_id> --live
flight-monitor ingest <task_key> --run-id <run_id> --input quotes.json --export-excel --export-html --export-ics --render-brief --lang en --display-currency USD
flight-monitor buy-advice <task_key> --lang en
flight-monitor notify <task_key> --provider telegram --webhook-url <https_url> --chat-id <id> --dry-run

# Run full cross-platform unit & end-to-end test suite
uv run python -B -X utf8 -m unittest discover -s .agents/skills/flight-monitor/tests -p "test_*.py" -v
```

```text
flight-monitor/
├── README.md                                 # Pure English homepage (this file)
├── README.zh-CN.md                           # Simplified Chinese homepage
├── LICENSE                                   # MIT License
├── pyproject.toml                            # PEP 621 wheel (flight-monitor & flight-monitor-mcp), 3 deps
├── fcli.ps1 / fcli.sh                        # Fast zero-overhead Windows & POSIX launchers
├── AGENTS.md                                 # Agent guardrails & safety rules
├── flight_monitor/                           # Packaged console-script & uvx entrypoints
├── .github/workflows/
│   ├── ci.yml                                # Cross-platform CI (Ubuntu 3.11/3.13 + Windows 3.13)
│   ├── canary.yml                            # Weekly read-only live probe (+ manual opt-in upstream-drift check)
│   ├── pages.yml                             # GitHub Pages live interactive dashboard deployment
│   └── publish-pypi.yml                      # PyPI OIDC Trusted Publishing on Release
├── docs/
│   ├── pages/index.html                      # GitHub Pages zero-CDN bilingual demo launcher
│   ├── images/en/ & docs/images/zh/          # Strictly language-separated WebP showcase visuals
│   ├── examples/                             # Sanitized EN & ZH sample .html dashboards & .xlsx workbooks
│   └── workflow-spec.en.md                   # Detailed English architecture & rules guide
└── .agents/skills/flight-monitor/
    ├── SKILL.md                              # 5-stage agent execution workflow
    ├── assets/                               # 405 airports, 54 baggage fees, 40+ passport & 199-country visa DBs, upstream baseline
    ├── scripts/                              # CLI, multi-airport & Smart DIY3 engine, HTML/Excel/ICS exporters & MCP server
    └── tests/                                # Comprehensive 31-suite unit & end-to-end tests
```

*(Runtime folders `monitors/` and `exports/` are `.gitignore`d so personal searches, SQLite ledgers, dashboards, Excels, and L3 screenshots always stay strictly on your machine.)*

</details>

---

## 📖 Documentation

- **Detailed Architecture & Operational Guide**: [docs/workflow-spec.en.md](docs/workflow-spec.en.md)
- **Agent Skill Execution Loop**: [.agents/skills/flight-monitor/SKILL.md](.agents/skills/flight-monitor/SKILL.md)
- **License**: [MIT License](LICENSE)
