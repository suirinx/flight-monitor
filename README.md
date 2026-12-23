<div align="center">

# ✈️ Flight Monitor

**Tell your AI *"I want to travel."* Get real, bookable low fares — without the midnight tab fatigue.**

<p>
  <strong>English</strong> &nbsp;·&nbsp; <a href="README.zh-CN.md">简体中文</a> &nbsp;·&nbsp; <a href="https://suirinx.github.io/flight-monitor/"><strong>🌐 Live Interactive Demo ↗</strong></a> &nbsp;·&nbsp; <a href="https://github.com/suirinx/flight-monitor/releases/tag/v1.2.1"><strong>🎉 v1.2.1 Release ↗</strong></a>
</p>

<p>
  <a href="https://suirinx.github.io/flight-monitor/"><img alt="Live Demo" src="https://img.shields.io/badge/demo-live%20dashboard-0f766e?style=flat-square" /></a>
  <a href="https://github.com/suirinx/flight-monitor/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/suirinx/flight-monitor/actions/workflows/ci.yml/badge.svg" /></a>
  <a href="https://github.com/suirinx/flight-monitor/actions/workflows/canary.yml"><img alt="Live Canary" src="https://github.com/suirinx/flight-monitor/actions/workflows/canary.yml/badge.svg" /></a>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-10b981?style=flat-square" /></a>
  <a href="https://github.com/suirinx/flight-monitor/releases/tag/v1.2.1"><img alt="Release" src="https://img.shields.io/badge/release-v1.2.1-2563eb?style=flat-square" /></a>
  <img alt="Python" src="https://img.shields.io/badge/Python-3.11%2B-3776ab?style=flat-square&logo=python&logoColor=white" />
  <img alt="uvx Ready" src="https://img.shields.io/badge/install-uvx%20ready-0284c7?style=flat-square" />
  <img alt="MCP Ready" src="https://img.shields.io/badge/MCP-zero--dep%20stdio-7c3aed?style=flat-square" />
  <img alt="Read-Only Safe" src="https://img.shields.io/badge/safety-read--only%20%7C%20never%20books-16a34a?style=flat-square" />
</p>

<img src="docs/images/en/hero-workflow.webp" alt="Guided conversation intake, 39-hub bidirectional regional flight search, flexible price calendar, and SQLite buy-timing advisor" width="100%" />

</div>

---

## 👋 Why We Built This

**Finding a genuinely cheap flight shouldn't cost you an entire evening.**

If you've ever booked an international trip, you know the drill: twenty tabs open at midnight, clickbait *"from $199"* fares that double the moment you add a suitcase, messy exchange rates, and that sinking feeling when you realize a cheap layover quietly needs a transit visa.

**Flight Monitor** turns your AI agent (out of the box in **Antigravity**, via **`uvx`** in any terminal, or as a **local MCP server**) into a calm, honest travel-savvy friend. It sweeps whole regions for real bookable fares, cross-checks them in a real browser, flags visa and baggage traps for **your actual passport**, and hands you an offline HTML dashboard + clean Excel workbook you can decide from in 30 seconds.

> [!NOTE]
> 🛡️ **Strictly Read-Only by Design**: Flight Monitor searches fares, double-checks live pre-payment checkout totals, saves price history locally in SQLite, and exports readable reports. It **never** books tickets, asks for passport numbers, enters payment cards, pays, or bypasses CAPTCHAs.

---

## ✨ What's New in v1.2.1

A quick look at what just got sharper and steadier for everyday trip hunting — [read the full v1.2.1 release notes ↗](https://github.com/suirinx/flight-monitor/releases/tag/v1.2.1):

- **🛡️ Major Hubs Protected + Calmer Trip.com Checkout**: Wide regional Trip.com sweeps now guarantee all 16 core European hubs (`EUROPE_CORE`) and cap non-core LCC feeders sharing one long-haul trunk at `≤3` — while decoupling high-volume L1/L2 sweeps (`>24` queries) from L3 checkout (`Airline Direct → Kiwi → fresh/cooled Trip.com`) to avoid mid-run anti-bot sliders.
- **🚄 Expanded 8-Hub Shanghai Gateways with 1-Hour HSR Circle**: Opt-in `--expand-gateways` for Shanghai (`PVG`/`SHA`) now checks 8 nearby hubs (`HKG / ICN / XMN / CAN / PEK / PKX / HGH / NKG`), skipping pointless air-feeder calls on HSR-only `HGH`/`NKG`, competing rail vs. air on `PEK`/`PKX` against your arrival cutoff, and rendering up to 8 gateways cleanly with `[HSR]` rail tags.
- **📅 Pre-Encoded Short-Window All-Date Google Flights Links**: Short `2–4` day one-way and `≤9`-pair round-trip batches now pre-encode `google_flights_urls_by_date` (all landing directly on expanded `Cheapest`), alongside smarter `merge-quotes` gateway deduplication, non-unit coverage warnings (`NON_UNIT_PLANNED`), and automatic UTC completion timestamp refreshes.
- **🧭 Built-In & External Browser Driver Alignment**: Rules, prompts, and pre-flight gates now clearly align the primary built-in isolated `webview_browser` path (`BROWSER_HOST_FACTS`) with the external Chrome DevTools MCP fallback (`list_pages` + `Allow`).

---

## 💬 Talk to It Like a Friend — Zero Commands to Memorize

No flags to learn, no YAML to hand-edit. Open this repo in your AI agent and just say what's on your mind:

> **You:** *"I want to travel to Europe next February for about a week — find me the cheapest way to go!"*
>
> **Agent:** *"Got it! Before I start sweeping, tell me whatever you already know (skip anything and I'll use the smartest defaults): one-time search or ongoing price watch? Open-jaw okay? Exact dates or deadline? What passport & visas do you hold? Need a checked bag? Want me to check API health first, or jump straight into Hybrid search?"*

### Smart Defaults When You Just Want to Go Fast

| What the agent asks | If you skip it (smart default) |
|---|---|
| **One-shot search or ongoing price watch?** | One-time search — no background task left behind |
| **Cities, open-jaw & nearby gateways?** | Open-jaw supported *(e.g. fly into Madrid, home from Barcelona)*; extra nearby-hub combos stay **OFF** unless you opt in |
| **Date window (with year) & arrival deadline?** | Every day in your window is checked individually so cheaper dates never get crowded out |
| **Your passport & visas you already hold?** | Checks 40+ global passports & 199-country rules for transit/ETA warnings — **never asks for passport numbers** |
| **Need checked baggage?** | **No checked bag** — backpacker bare-fare lowest price first, with an instant *"Est. +20kg Bag"* view one click away |
| **Check flight APIs for updates first?** | **Skipped** so you start faster; if a live search organically spots a site/API change, the agent tells you and asks before touching any code |
| **Which search mode?** | **Hybrid Mode (Default)** — fast 39-hub sweep + real Chrome cross-check + pre-payment proof |

### Three Search Modes, One Honest Pipeline

| Mode | Best when you want… | How it works |
|---|---|---|
| **① Hybrid *(Default)*** | Speed + full regional coverage + verified prices | Keyless **39-hub sweep** → real Chrome cross-check on **Google Flights & Trip.com** → live pre-payment checkout proof for top picks |
| **② Browser-Only** | An independent second opinion without aggregator APIs | Real Chrome scans **Google Flights Explore** (15–25 cities), deep-dives the **Top 8–10 hubs** + Trip.com, and verifies top contenders (~12–18 min) |
| **③ Dual-Compare** | Both paths compared side by side | Runs both in one continuous pass, merges everything into **1 unified ledger**, and highlights every difference between Mode A and Mode B |

Behind the scenes, every top pick goes through **3 honesty checks**:
1. **Wide Sweep** — Searches up to **39 European hubs** (plus built-in presets for Japan, UK, SE Asia, US, Australia/NZ, Gulf & more) across Kiwi, Ryanair, and Wizz Air, including optional **Smart DIY3** (*major hub + low-cost European hop*) combos.
2. **Real Chrome Cross-Check** — Confirms Chrome remote debugging before starting so nothing gets silently skipped, merges codeshare twins (like `FM870` ≈ `MU8640`) into one clean seat, and flags suspiciously cheap single-source outliers as **`⚠ Suspected Phantom Cache Fare`**.
3. **Pre-Payment Truth-Check (L3)** — Walks top picks right up to the step *before* passenger/payment entry, verifies the real total and whether transit bags transfer through, and saves compressed WebP screenshots as proof.

---

## 🖥️ Try the Live Demo & See What You Get

Open a real exported report right in your browser — nothing to install:
**[🌐 Live Interactive Demo (GitHub Pages)](https://suirinx.github.io/flight-monitor/)** · **[Local HTML Sample](docs/examples/sample-flight-deals-en.html)** · **[Verified Excel Sample `.xlsx`](docs/examples/sample-flight-deals-en.xlsx)**

<p align="center">
  <img src="docs/images/en/html-dashboard.webp" alt="Zero-dependency single-file offline interactive HTML dashboard with live board tabs, L3 and baggage toggles, search, and price trend chart" width="100%" />
</p>

| What lands in your folder | Why you can decide in 30 seconds |
|---|---|
| **🌐 Single-File Offline HTML Dashboard** | Zero external scripts, works offline in any browser. Flip between **Main TOP10**, **Zero Transit-Visa TOP5**, **Checked-Bag TOP5**, and **Best by Airport TOP10**; filter to **L3 Verified** or **Direct Airline**; sort by **Est. +20kg Bag**; expand every flight segment and browse the price trend chart. |
| **📊 Readable Multi-Currency Excel** | Color-coded **Top Picks Overview** in your chosen currency (`CNY`, `USD`, `EUR`, `GBP`, `JPY`, and more), side-by-side `Est. With 20kg Bag` estimates, rank-ordered **Ticket & Segment Details**, a filterable **Full Search Archive** keeping every flight found (never truncated!), clickable links, and an auto-generated **Price History Chart** once you have `≥ 2` runs. |
| **📅 `.ics` Calendar & Buy-Timing Advisor** | Drop any winning itinerary straight into Apple, Google, or Outlook Calendar (accurate local/UTC airport times + 24h & 3h check-in reminders), backed by SQLite history and ±3-day flex scans for calm **`BUY_NOW` / `BOOK_SOON` / `WATCH_WAIT`** guidance. |

<p align="center">
  <img src="docs/images/en/excel-top-picks.webp" alt="Verified multi-sheet Excel Top Picks Overview with baggage estimates, visa alerts, and embedded historical LineChart" width="100%" />
</p>

---

## 🌟 Why Travelers & Builders Like It

- **🌍 Whole-Region Hunting, Zero Tunnel Vision**: Built-in region pools (`EUROPE` 39 hubs, `EUROPE_CORE` 16 hubs, `CN_HUBS`, `JP`, `UK`, `SE_ASIA`, `US_WEST`, `US_EAST`, `AU_NZ`, `MEDITERRANEAN`, `NORDIC`, `GULF`) search every date in your window separately and even stitch **Smart DIY3** intercontinental + European low-cost combos within your arrival deadline.
- **🧳 Honest Bare Fares, Clear Baggage Math**: Backpackers always see the true lowest bare fare first — while travelers with luggage get transparent `+20kg` estimates across **54 airlines** and instant currency switching (`USD`, `EUR`, `GBP`, `JPY`, `HKD`, `SGD`, `AUD`, `CAD`, `CNY`).
- **🛂 Real Passport & 199-Country Visa Safety Net**: Built-in rules for **40+ global passports** (US, UK, Canada, Australia, Singapore, Hong Kong, Macao, Taiwan, Japan, South Korea, EU/Schengen, Ireland) plus a default-closed **199-country PRC passport** database across `405` airports — automatically catching `ESTA`, `UK ETA`, `eTA`, `K-ETA`, `ETIAS`, airport transfers (`LHR→STN`), self-transfers, double-Schengen layovers, and foreign domestic legs.
- **🔔 Polite Upstream Monitoring**: Never slows you down unless you ask, yet still alerts you if a live search encounters an API or website change — and **never modifies code without your explicit say-so**.
- **🔌 Fits Your Existing Workflow**: Run zero-clone with `uvx`, plug `flight-monitor-mcp` into any MCP client in 10 seconds, export `.ics` files, and optionally push sanitized price-drop alerts to **Telegram, Feishu, Discord, Bark, or custom Webhooks**.
- **🪶 Light, Fast & 100% Local-First**: Just **3** Python runtime dependencies (`openpyxl`, `pyyaml`, `tzdata`), `< 80 ms` CLI startup, WebP screenshot compression (`-93%–95%` disk), and every personal search stays strictly on your own machine.

---

## 🚀 Start in 60 Seconds

**Requirements:** Python **3.11+** and [uv](https://docs.astral.sh/uv/) *(optional: `ffmpeg` for WebP screenshot compression)*

### Option A — Instant Run Without Cloning (`uvx`)

```bash
# Verify your environment, 405 airports, 54 baggage carriers & 40+ passport visa rules
uvx --from git+https://github.com/suirinx/flight-monitor flight-monitor doctor

# Try a live 2-second zero-API-key flight search
uvx --from git+https://github.com/suirinx/flight-monitor flight-monitor search --from STN --to BCN --depart 2027-01-16 --providers ryanair,kiwi
```

### Option B — Clone as an AI Agent Workspace *(Recommended for Antigravity)*

```bash
git clone https://github.com/suirinx/flight-monitor.git
cd flight-monitor
uv sync

./fcli.sh doctor        # macOS / Linux / Git Bash
.\fcli.ps1 doctor       # Windows PowerShell
```

Open `flight-monitor` in your AI agent (such as **Antigravity**) and simply say:
> **"I want to travel — help me find the cheapest flights!"**

### Option C — Connect as a Local MCP Server *(Any MCP Client)*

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

## 🛠️ Power-User CLI, Tests & Project Layout *(Optional)*

<details>
<summary><strong>Click to expand CLI recipes, test command, and repository map</strong></summary>

```bash
# 39-hub bidirectional open-jaw + dynamic Top-16 round-trip + Smart DIY3 sweep (optional nearby gateways & arrival cutoff)
flight-monitor search --from PVG,SHA --to EUROPE --depart 2027-02-05 --depart-end 2027-02-07 \
  --return 2027-02-11 --return-end 2027-02-13 --open-jaw --max-roundtrip-hubs 16 --smart-diy3 \
  --expand-gateways --checked-bags 0 --arrive-before 2027-02-14T09:00:00 --arrive-tz Asia/Shanghai \
  --max-concurrency 6 --check-flex --output quotes.json

# Flexible multi-day price calendar scan
flight-monitor calendar --from BUD --to LTN --start 2027-01-15 --end 2027-02-15

# One-shot ranking + verified multi-currency Excel + offline HTML dashboard + .ics calendar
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

# Run all 35 cross-platform unit & end-to-end test suites
uv run python -B -X utf8 -m unittest discover -s .agents/skills/flight-monitor/tests -p "test_*.py" -v
```

```text
flight-monitor/
├── README.md                                 # English homepage (this file)
├── README.zh-CN.md                           # Simplified Chinese homepage
├── LICENSE                                   # MIT License
├── pyproject.toml                            # PEP 621 package (flight-monitor & flight-monitor-mcp, 3 deps)
├── fcli.ps1 / fcli.sh                        # Fast Windows & POSIX launchers
├── AGENTS.md                                 # Agent guardrails & safety rules
├── flight_monitor/                           # Packaged CLI & MCP entrypoints for uvx / pip
├── .github/workflows/
│   ├── ci.yml                                # Cross-platform CI (Ubuntu 3.11/3.13 + Windows 3.13)
│   ├── canary.yml                            # Weekly read-only live probe (+ manual drift check)
│   ├── pages.yml                             # GitHub Pages live dashboard deployment
│   └── publish-pypi.yml                      # PyPI OIDC Trusted Publishing on Release
├── docs/
│   ├── pages/index.html                      # GitHub Pages zero-CDN bilingual demo launcher
│   ├── images/en/ & docs/images/zh/          # Language-separated WebP visuals
│   ├── examples/                             # Sanitized EN & ZH sample .html & .xlsx files
│   └── workflow-spec.en.md                   # Detailed English architecture & rules guide
└── .agents/skills/flight-monitor/
    ├── SKILL.md                              # 5-stage agent execution workflow
    ├── assets/                               # 405 airports, 54 baggage fees, 40+ passport & 199-country visa DBs
    ├── scripts/                              # CLI, regional & Smart DIY3 engine, HTML/Excel/ICS exporters & MCP server
    └── tests/                                # 36 comprehensive unit & end-to-end test suites
```

*(Runtime folders `monitors/` and `exports/` are `.gitignore`d so personal searches, SQLite ledgers, dashboards, Excels, and checkout proof screenshots always stay strictly on your machine.)*

</details>

---

## 📖 Documentation & License

- **Detailed Architecture & Operational Guide**: [docs/workflow-spec.en.md](docs/workflow-spec.en.md)
- **Agent Skill Workflow**: [.agents/skills/flight-monitor/SKILL.md](.agents/skills/flight-monitor/SKILL.md)
- **Release Notes**: [v1.2.1 Changelog](https://github.com/suirinx/flight-monitor/releases/tag/v1.2.1)
- **License**: [MIT License](LICENSE)
