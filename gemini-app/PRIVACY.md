# Privacy & Data Boundaries

**Flight Monitor** is designed as a **local-first, strictly read-only** flight search and price-tracking toolkit with zero telemetry, zero analytics, and no developer-operated backend server.

## 1. Local Storage & Runtime Artifacts

All personal searches, price histories, exported reports, and L3 checkout verification screenshots stay on your own machine inside `.gitignore`d runtime folders (`monitors/` and `exports/`).

| Data | Location / Format | Protection Boundary |
| :--- | :--- | :--- |
| Ongoing price-watch ledgers | `monitors/<task_key>/ledger.sqlite` (SQLite 3, 11 tables) | Local only; `.gitignore`d; never uploaded automatically |
| Task configs & query snapshots | `monitors/<task_key>/config.yaml` & `runs/*.json` | Local only; stores route/date preferences and passport/visa **country codes** only — never passport numbers |
| L3 checkout proof screenshots | `monitors/<task_key>/evidence/*.webp` or `exports/` | Captured strictly *before* passenger/ID/payment entry; compressed locally with `ffmpeg` |
| Exported reports | `exports/*.html`, `exports/*.xlsx`, `exports/*.ics` | Zero-CDN offline files; you choose whether to share them |

### What Flight Monitor Never Collects or Enters
- **Never** asks for or stores passport numbers, national IDs, full legal names, phone numbers, email addresses, credit cards, CVVs, or payment passwords.
- **Never** submits bookings, creates passenger records, or initiates payments.
- **Never** reads or uploads private browser profiles, cookies, or saved passwords to external servers.

## 2. Outbound Network Connections

Flight Monitor has no central server of its own. Depending on which features you run, it connects directly from your machine to:

- **Zero-API-key flight discovery (`search` / `calendar`)**: Sends only route airports, travel dates, cabin, passenger counts, baggage count, and currency to public flight endpoints (Kiwi MCP, Ryanair, Wizz Air, and optional Google Flights RPC). No personal identity data is sent.
- **Official exchange rates (`fx --live`)**: Fetches public reference rates from CFETS / BOC / ECB (with Frankfurter fallback).
- **Browser cross-checking & L3 checkout verification**: Runs locally in an isolated browser session (or your explicitly approved Chrome DevTools session) to inspect public fare pages and stops strictly before passenger/ID/payment fields. Stops immediately if a site presents a CAPTCHA or login wall — never bypasses either.
- **Optional upstream health checks (`watch-upstream`)**: Runs only when you explicitly request it; performs read-only probes against configured flight endpoints and public GitHub release metadata.
- **Optional price-drop alerts (`notify`)**: Disabled by default. Only sends sanitized summary payloads (route, date window, price delta, currency — never local file paths, PNR/booking references, or credentials) to an HTTPS webhook URL you explicitly provide.

## 3. Sharing Exports or Bug Reports

If you share an exported HTML dashboard, Excel workbook, or bug report publicly:
- Review any custom route notes first and keep personal travel confirmations, PNRs, and local machine paths out of public issues.
- Shipped repository examples under `docs/examples/` use synthetic, privacy-verified data enforced by automated unit tests.
