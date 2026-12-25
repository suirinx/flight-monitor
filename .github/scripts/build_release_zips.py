"""Build strictly isolated, slim end-user Release zip packages for each AI Agent edition.

Outputs (in --out-dir, default `dist/`):
  - flight-monitor-antigravity.zip   (Google Antigravity Edition ONLY — zero gemini-app / CI / tests / marketing images)
  - flight-monitor-gemini-app.zip    (Gemini App Edition ONLY — zero Antigravity root / CI / tests / marketing images)
  - SHA256SUMS.txt

Each archive unzips cleanly into a single self-contained folder ready for `uv sync` and opening
directly in its target AI tool, with zero extraneous files from other agent editions.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zipfile

FIXED_ZIP_TIME = (2026, 12, 25, 0, 0, 0)

COMMON_ROOT_FILES = (
    "AGENTS.md",
    "CHANGELOG.md",
    "LICENSE",
    "PRIVACY.md",
    "SECURITY.md",
    ".gitignore",
    "fcli.ps1",
    "fcli.sh",
    "pyproject.toml",
    "uv.lock",
)

ANTIGRAVITY_README_ZH = r"""# AI 机票比价助手 · Google Antigravity 专用包

> 本压缩包**仅包含 Google Antigravity 适用版**（已移除其他 Agent 版本、CI、测试与营销图，解压即用，绝无多余文件）。
> 如果你使用的是 **Gemini App**，请前往 [Releases](https://github.com/suirinx/flight-monitor/releases/latest) 下载 `flight-monitor-gemini-app.zip`。

## 3 步快速上手

前置要求：**Python 3.11+** 与 **[uv](https://docs.astral.sh/uv/)**（仅 3 个轻量依赖；可选安装 `ffmpeg` 自动压缩 L3 截图）。

```bash
# 1. 进入解压后的目录并安装依赖
cd flight-monitor-antigravity
uv sync

# 2. 运行一键自检（确认 405 座机场、54 家航司托运库、199 国签证库就绪）
.\fcli.ps1 doctor       # Windows PowerShell
./fcli.sh doctor        # macOS / Linux / Git Bash
```

3. 用 **Google Antigravity** 打开本文件夹，直接对 AI 说一句：**“我想去旅游，帮我找最低价机票”**。
   - AI 会自动用一轮简短引导反问确认日期、目的地、护照/已有签证与是否含托运行李（跳过即用省心默认值）。
   - 自动并发扫完最多 39 座枢纽（内置 `--depart-after` 三层早班拦截与 `--gf-currency auto` 防 `"Oops"` 兜底直链），调用 Antigravity 内置隔离浏览器交叉核价并走到付款前一步截图留证，最后交付统一版离线分栏 HTML 比价工作台（含「全部检索」、同班多平台比价、淘汰透视、走势图与待核直链面板）、多表 Excel 与 `.ics` 日历。

## 包含文件

- `AGENTS.md` / `.agents/skills/flight-monitor/SKILL.md` — Antigravity 协作规则与 5 阶段执行流程
- `.agents/skills/flight-monitor/scripts/` — CLI、多源搜索引擎、离线分栏 HTML 工作台、Excel/ICS 导出与 MCP Server
- `.agents/skills/flight-monitor/assets/` — 405 机场、54 航司托运、全球 40+ 护照与 199 国签证静态库
- `docs/机票比价监控规则_Antigravity版_v1.0.md` / `docs/workflow-spec.en.md` — 完整中英文规范

> 严格只查不订、不填护照号/银行卡、不付款、不绕过验证码；所有检索与账本数据仅留在你本机。详见 `PRIVACY.md` 与 `SECURITY.md`。
"""

ANTIGRAVITY_README_EN = r"""# Flight Monitor — Google Antigravity Standalone Bundle

> This archive contains **ONLY the Google Antigravity Edition** (other agent editions, CI workflows, test suites, and marketing assets are excluded).
> Using **Gemini App** instead? Download `flight-monitor-gemini-app.zip` from [GitHub Releases](https://github.com/suirinx/flight-monitor/releases/latest).

## 3-Step Quick Start

Requires **Python 3.11+** and **[uv](https://docs.astral.sh/uv/)** (3 tiny runtime dependencies; optional `ffmpeg` for WebP screenshot compression).

```bash
# 1. Enter this unzipped folder and install dependencies
cd flight-monitor-antigravity
uv sync

# 2. Run the environment self-check
./fcli.sh doctor        # macOS / Linux / Git Bash
.\fcli.ps1 doctor       # Windows PowerShell
```

3. Open this folder in **Google Antigravity** and say: *"I want to travel — help me find the cheapest flights."*
   - Antigravity guides you through optional questions, sweeps whole regions (with `--depart-after` 3-layer earliest-departure pruning and `--gf-currency auto` + `url_fallback` anti-`"Oops"` links), cross-checks Google Flights & Trip.com with its built-in isolated browser, captures pre-payment L3 proof, and generates the unified v1.1 offline split-pane HTML workbench (with All Searched, multi-seller comparison, Held/Excluded audit, price trends & quick-verify links), verified Excel workbook, and `.ics` calendar.

## Documentation & Safety

- Full workflow specs: `docs/workflow-spec.en.md` & `docs/机票比价监控规则_Antigravity版_v1.0.md`
- Strictly read-only & local-first: never books tickets, never asks for passport numbers or payment cards, never bypasses CAPTCHAs. See `PRIVACY.md` and `SECURITY.md`.
"""

GEMINI_README_ZH = r"""# AI 机票比价助手 · Gemini App 专用包

> 本压缩包**仅包含 Gemini App 适用版**（内置零依赖本机 Chrome CDP 核验器 `verify-cdp`、甩尾票审计与双版本统一的 v1.1 离线 HTML 比价工作台；已移除 Antigravity 版、CI、测试与营销图，解压即用，绝无多余文件）。
> 如果你使用的是 **Google Antigravity**，请前往 [Releases](https://github.com/suirinx/flight-monitor/releases/latest) 下载 `flight-monitor-antigravity.zip`。

## 3 步快速上手

前置要求：**Python 3.11+**、**[uv](https://docs.astral.sh/uv/)** 与本机 **Chrome / Edge 浏览器**（无需 Playwright 或 Selenium；可选安装 `ffmpeg` 自动压缩截图）。

```bash
# 1. 进入解压后的目录并安装依赖
cd flight-monitor-gemini-app
uv sync

# 2. 运行一键自检
.\fcli.ps1 doctor       # Windows PowerShell
./fcli.sh doctor        # macOS / Linux / Git Bash
```

3. **启动独立调试端口的本机 Chrome（不碰日常标签页）**：

```powershell
# Windows PowerShell
& "C:\Program Files\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --user-data-dir="$env:TEMP\flight-monitor-chrome-cdp"

# 探活本机回环 CDP 连通性（严格仅连 127.0.0.1 / ::1）
.\fcli.ps1 verify-cdp --probe-only
```

4. 在 **Gemini App** 中打开本文件夹，直接说一句：**“我想去旅游，帮我找最低价机票”**。
   - 自动完成全区海选、通过 `verify-cdp` 做 Google Flights & Trip.com 双源交叉核价与 L3 截图存证、拦截早班（`--depart-after`）、审计甩尾/弃程票，并输出双版本统一的 v1.1 离线分栏 HTML 比价工作台（含「全部检索」、同班多平台比价、走势图与浏览器待核直链面板）、多表 Excel 与 `.ics` 日历。

## 包含文件

- `AGENTS.md` / `.agents/skills/flight-monitor/SKILL.md` — Gemini App 协作规则、Chrome CDP 前置门禁与甩尾票红线
- `.agents/skills/flight-monitor/scripts/` — 含 `cdp_verifier.py`、`evidence_compressor.py`、统一版 v1.1 离线 HTML 工作台、Excel/ICS 导出与 MCP Server
- `.agents/skills/flight-monitor/assets/` — 405 机场、54 航司托运、全球 40+ 护照与 199 国签证静态库
- `docs/机票比价监控规则_GeminiApp版_v1.0.md` / `docs/workflow-spec.en.md` — 完整中英文规范

> 严格只查不订、不填护照号/银行卡、不付款、不绕过验证码；所有检索与账本数据仅留在你本机。详见 `PRIVACY.md` 与 `SECURITY.md`。
"""

GEMINI_README_EN = r"""# Flight Monitor — Gemini App Standalone Bundle

> This archive contains **ONLY the Gemini App Edition** (with zero-dependency local Chrome CDP `verify-cdp`, Hidden-City throwaway-ticket audit, `--depart-after` 3-layer guard, and the unified v1.1 offline HTML workbench; Antigravity files, CI workflows, test suites, and marketing images are excluded).
> Using **Google Antigravity** instead? Download `flight-monitor-antigravity.zip` from [GitHub Releases](https://github.com/suirinx/flight-monitor/releases/latest).

## 3-Step Quick Start

Requires **Python 3.11+**, **[uv](https://docs.astral.sh/uv/)**, and local **Chrome / Edge** (zero Playwright/Selenium needed; optional `ffmpeg` for WebP compression).

```bash
# 1. Enter this unzipped folder and install dependencies
cd flight-monitor-gemini-app
uv sync

# 2. Run the environment self-check
./fcli.sh doctor        # macOS / Linux / Git Bash
.\fcli.ps1 doctor       # Windows PowerShell
```

3. **Launch an isolated local Chrome CDP window (leaves daily tabs untouched)**:

```powershell
# Windows PowerShell
& "C:\Program Files\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --user-data-dir="$env:TEMP\flight-monitor-chrome-cdp"

# Verify loopback CDP connectivity (strictly 127.0.0.1 / ::1)
.\fcli.ps1 verify-cdp --probe-only
```

4. Open this folder in **Gemini App** and say: *"I want to travel — help me find the cheapest flights."*

## Documentation & Safety

- Full workflow specs: `docs/workflow-spec.en.md` & `docs/机票比价监控规则_GeminiApp版_v1.0.md`
- Strictly read-only & local-first: never books tickets, never asks for passport numbers or payment cards, never bypasses CAPTCHAs. See `PRIVACY.md` and `SECURITY.md`.
"""

FORBIDDEN_PATHS = (
    "/.github/",
    "/tests/",
    "/docs/images/",
    "/docs/examples/",
    "/docs/pages/",
    "/monitors/",
    "/exports/",
    "/__pycache__/",
    "/.venv/",
    "/dist/",
)

PRIVACY_PATTERNS = (
    ("USER_13396", re.compile(r"13396")),
    ("HOST_PATH", re.compile(r"(/users/|\\users\\|d:\\antigravity|d:/antigravity|gemini-workspace|onedrive|835f79c2)", re.I)),
    ("SECRET", re.compile(r"(sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{20,}|-----BEGIN\s+[A-Z ]*PRIVATE KEY-----)")),
)


def _write_bytes_to_zip(zf: zipfile.ZipFile, arcname: str, data: bytes, *, executable: bool = False) -> None:
    zi = zipfile.ZipInfo(arcname, date_time=FIXED_ZIP_TIME)
    zi.compress_type = zipfile.ZIP_DEFLATED
    zi.external_attr = (0o755 if executable else 0o644) << 16
    zf.writestr(zi, data)


def _collect_edition_files(src_root: Path, cn_spec_name: str) -> list[tuple[str, Path]]:
    items: list[tuple[str, Path]] = []
    for name in COMMON_ROOT_FILES:
        p = src_root / name
        if not p.is_file():
            raise FileNotFoundError(f"Missing required root file: {p}")
        items.append((name, p))

    for pyf in sorted((src_root / "flight_monitor").glob("*.py")):
        items.append((f"flight_monitor/{pyf.name}", pyf))

    skill_dir = src_root / ".agents" / "skills" / "flight-monitor"
    items.append((".agents/skills/flight-monitor/SKILL.md", skill_dir / "SKILL.md"))
    for af in sorted((skill_dir / "assets").iterdir()):
        if af.is_file():
            items.append((f".agents/skills/flight-monitor/assets/{af.name}", af))
    for sf in sorted((skill_dir / "scripts").glob("*.py")):
        items.append((f".agents/skills/flight-monitor/scripts/{sf.name}", sf))

    for doc_name in (cn_spec_name, "workflow-spec.en.md"):
        dp = src_root / "docs" / doc_name
        if not dp.is_file():
            raise FileNotFoundError(f"Missing required doc: {dp}")
        items.append((f"docs/{doc_name}", dp))

    return items


def build_edition_zip(
    *,
    src_root: Path,
    out_zip: Path,
    folder_name: str,
    cn_spec_name: str,
    readme_zh: str,
    readme_en: str,
    forbidden_substrings: tuple[str, ...],
) -> tuple[int, int, str]:
    entries = _collect_edition_files(src_root, cn_spec_name)
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        _write_bytes_to_zip(zf, f"{folder_name}/README.zh-CN.md", readme_zh.encode("utf-8"))
        _write_bytes_to_zip(zf, f"{folder_name}/README.md", readme_en.encode("utf-8"))
        for rel, fp in entries:
            data = fp.read_bytes()
            txt = data.decode("utf-8", errors="ignore")
            for pname, rx in PRIVACY_PATTERNS:
                if rx.search(txt):
                    raise RuntimeError(f"Privacy leak [{pname}] detected in {fp}")
            arc = f"{folder_name}/{rel}"
            for bad in FORBIDDEN_PATHS:
                if bad in arc:
                    raise RuntimeError(f"Forbidden path {bad} in {arc}")
            for bad_sub in forbidden_substrings:
                if bad_sub in arc:
                    raise RuntimeError(f"Cross-edition leak {bad_sub} in {arc}")
            _write_bytes_to_zip(zf, arc, data, executable=(rel == "fcli.sh"))

    sha256 = hashlib.sha256(out_zip.read_bytes()).hexdigest()
    return len(entries) + 2, out_zip.stat().st_size, sha256


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build isolated end-user Release zip packages for Antigravity & Gemini App.")
    ap.add_argument("--repo-root", default=str(Path(__file__).resolve().parents[2]))
    ap.add_argument("--out-dir", default="dist")
    ap.add_argument("--verify", action="store_true", help="Unzip both bundles into a temp dir and smoke-test CLI doctor")
    args = ap.parse_args(argv)

    repo_root = Path(args.repo_root).resolve()
    out_dir = Path(args.out_dir)
    if not out_dir.is_absolute():
        out_dir = repo_root / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    agy_zip = out_dir / "flight-monitor-antigravity.zip"
    gem_zip = out_dir / "flight-monitor-gemini-app.zip"

    agy_cnt, agy_sz, agy_sha = build_edition_zip(
        src_root=repo_root,
        out_zip=agy_zip,
        folder_name="flight-monitor-antigravity",
        cn_spec_name="机票比价监控规则_Antigravity版_v1.0.md",
        readme_zh=ANTIGRAVITY_README_ZH,
        readme_en=ANTIGRAVITY_README_EN,
        forbidden_substrings=("gemini-app", "cdp_verifier.py", "GeminiApp版"),
    )
    gem_cnt, gem_sz, gem_sha = build_edition_zip(
        src_root=repo_root / "gemini-app",
        out_zip=gem_zip,
        folder_name="flight-monitor-gemini-app",
        cn_spec_name="机票比价监控规则_GeminiApp版_v1.0.md",
        readme_zh=GEMINI_README_ZH,
        readme_en=GEMINI_README_EN,
        forbidden_substrings=("Antigravity版",),
    )

    sums_path = out_dir / "SHA256SUMS.txt"
    sums_path.write_text(
        f"{agy_sha}  {agy_zip.name}\n{gem_sha}  {gem_zip.name}\n",
        encoding="ascii",
    )
    print(f"BUILT {agy_zip.name}: files={agy_cnt}, bytes={agy_sz}, sha256={agy_sha[:16]}...")
    print(f"BUILT {gem_zip.name}: files={gem_cnt}, bytes={gem_sz}, sha256={gem_sha[:16]}...")
    print(f"WROTE {sums_path.name}")

    if args.verify:
        with tempfile.TemporaryDirectory() as td_str:
            td = Path(td_str)
            for zp, folder, extra_cmd in (
                (agy_zip, "flight-monitor-antigravity", ["search", "--search-mode", "browser_only", "--from", "PVG", "--to", "MAD", "--depart", "2027-02-05"]),
                (gem_zip, "flight-monitor-gemini-app", ["verify-cdp", "--help"]),
            ):
                ex = td / f"unpacked_{folder}"
                with zipfile.ZipFile(zp) as zf:
                    zf.extractall(ex)
                work = ex / folder
                cli = work / ".agents" / "skills" / "flight-monitor" / "scripts" / "flight_cli.py"
                r1 = subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(cli), "doctor"],
                    cwd=str(work), capture_output=True, text=True, encoding="utf-8",
                )
                if r1.returncode != 0 or json.loads(r1.stdout).get("status") != "OK":
                    raise RuntimeError(f"doctor failed for {zp.name}: rc={r1.returncode} out={r1.stdout} err={r1.stderr}")
                r2 = subprocess.run(
                    [sys.executable, "-B", "-X", "utf8", str(cli), *extra_cmd],
                    cwd=str(work), capture_output=True, text=True, encoding="utf-8",
                )
                if r2.returncode != 0:
                    raise RuntimeError(f"smoke {extra_cmd[0]} failed for {zp.name}: {r2.stderr}")
                print(f"VERIFIED {zp.name}: doctor=OK, {extra_cmd[0]}=OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
