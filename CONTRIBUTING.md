# Contributing to Flight Monitor

Thank you for your interest in contributing to **Flight Monitor** (MIT License)!

Our contribution philosophy is simple: **AI-assisted, human-owned, lightweight, and zero bureaucracy (欢迎 AI 辅助、真人负责、轻量不折腾).**

Whether you are fixing an airline baggage fee, updating a visa rule, tightening a parser edge case, or improving documentation, we value clear, verified, privacy-respecting changes over heavy process.

---

## 1. Non-Goals & Project Guardrails

Before opening an issue or pull request, make sure your proposal respects Flight Monitor's core boundaries:

- **Strictly read-only (never books or pays)**: Never add automated booking, passenger form filling, passport-number collection, or payment submission.
- **Zero CAPTCHA or login-wall bypass**: Never add CAPTCHA solvers, anti-bot evasion, or automated retries on HTTP `401`/`403`/`429` or WAF challenges.
- **Deterministic core in Python scripts**: Pricing math (`Decimal`), official FX conversion, SQLite storage, ranking, and Excel/HTML/ICS generation belong in deterministic tested scripts under `.agents/skills/flight-monitor/scripts/` — never ad-hoc LLM arithmetic.
- **Minimal dependencies & fast startup**: Keep runtime dependencies tiny (currently 3: `openpyxl`, `pyyaml`, `tzdata`) and preserve lazy imports so `flight-monitor doctor` stays under `< 80 ms`.
- **Strict privacy**: Never commit `monitors/`, `exports/`, personal webhook URLs, local machine paths, or real booking records.

---

## 2. Local Development Setup

### Prerequisites
- **Python 3.11+**
- **[uv](https://docs.astral.sh/uv/)**
- Optional: `ffmpeg` (for WebP evidence compression)

### Common Commands

Run from the repository root:

```bash
# Install runtime environment
uv sync

# Environment & asset health check
./fcli.sh doctor          # macOS / Linux / Git Bash
.\fcli.ps1 doctor         # Windows PowerShell

# Run all 37 cross-platform unit & end-to-end test suites
uv run python -B -X utf8 -m unittest discover -s .agents/skills/flight-monitor/tests -p "test_*.py" -v

# Verify lockfile consistency
uv lock --check
```

---

## 3. AI-Assisted Contributions & Human Responsibility

AI coding tools (Antigravity, Codex, Claude Code, Cursor, etc.) are warmly welcomed here. Every PR must still be **owned and verified by a human contributor**:

1. **Understand what you submit**: Be ready to explain why the change is needed and how edge cases behave.
2. **Verify locally**: Run `doctor` and the full `unittest` suite before opening a PR. Keep pure-English `README.md` free of stray CJK characters (enforced by tests).
3. **Keep diffs focused**: One PR = one clear purpose. Avoid unrelated refactors.
4. **Add regression tests**: Every bug fix or engine behavior change should add targeted assertions in `.agents/skills/flight-monitor/tests/test_flight_monitor.py`.

---

## 4. Commit Conventions

We follow [Conventional Commits](https://www.conventionalcommits.org/):

- `feat:` New user-facing feature or engine capability
- `fix:` Bug fix or edge-case correction
- `docs:` Documentation, READMEs, or workflow rules
- `test:` Adding or strengthening automated tests
- `perf:` Performance or startup improvement
- `ci:` GitHub Actions workflow updates
- `chore:` Maintenance, lockfile sync, or release prep

## 5. Reporting Security Issues

Do **not** report security issues in public issues or PRs. Please follow [SECURITY.md](./SECURITY.md) and submit privately via GitHub Private Vulnerability Reporting.
