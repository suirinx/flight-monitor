# Security Policy

## Reporting a Vulnerability

If you discover a security vulnerability in **Flight Monitor**, please do **not** open a public GitHub issue with exploit details.

Instead, report it privately via **GitHub Private Vulnerability Reporting** (Security tab → *Report a vulnerability*) so it can be investigated and patched before public disclosure.

### Before Submitting Any Issue or Report
- **Never** attach real airline booking confirmations, PNR/ticket numbers, passport numbers, personal webhook URLs/tokens, or private `monitors/` SQLite databases to public issues or pull requests.
- Use synthetic route/quote fixtures when reproducing bugs.

## Core Security & Compliance Boundaries

- **Strictly Read-Only by Design**: Flight Monitor only searches fares, verifies pre-payment totals, records local SQLite price history, and exports offline reports. It never books tickets, submits passenger identity fields, enters payment information, or executes payments.
- **Zero CAPTCHA / Anti-Bot / Login-Wall Bypass**: Whenever an airline or OTA displays a CAPTCHA, Turnstile, WAF challenge, HTTP `403`/`429`, or mandatory login wall, Flight Monitor records the block honestly with **0 retries** and never attempts to solve, evade, or bypass it.
- **No Unapproved Code Self-Modification**: Upstream drift checks (`watch-upstream`) are strictly read-only. Detected API or page changes are reported to the user and never auto-patched without explicit confirmation.
- **Safe Outbound Webhooks (`notify`)**: Blocks non-HTTPS endpoints, prevents open HTTP redirects (`_NoRedirectHandler`), and strips local host paths and sensitive fields before sending optional notifications.
- **Zero-CDN Offline Reports**: Exported HTML dashboards embed all CSS/JS inline with no external script tags, trackers, or third-party CDN dependencies.
- **Safe Unidirectional Handoff**: `export-for-travel` outputs sanitized JSON only and never mutates external repositories.
