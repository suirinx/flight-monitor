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

> 本压缩包**只包含 Google Antigravity 适用版**，解压即用，不含其他工具的多余文件。
> 如果你使用的是 **Gemini App**，请前往 [发布页](https://github.com/suirinx/flight-monitor/releases/latest) 下载 `flight-monitor-gemini-app.zip`。

## 三步开始使用

提前准备好 **Python 3.11+** 与 **[uv](https://docs.astral.sh/uv/)**（只需 3 个轻量依赖；如需自动压缩截图，可额外安装 `ffmpeg`）：

```bash
# 1. 进入解压后的文件夹并完成一次初始化
cd flight-monitor-antigravity
uv sync

# 2. 运行一键自检
.\fcli.ps1 doctor       # Windows PowerShell
./fcli.sh doctor        # macOS / Linux / Git Bash
```

3. 用 **Google Antigravity** 打开这个文件夹，像聊天一样发一句：**“我想去旅游，帮我找最低价机票”**。
   - 助手会先用一轮简单问题确认出发地、日期、护照与已有签证、要不要带托运行李（不想答的跳过即可，会自动使用省心默认值）。
   - 随后自动扫完整个区域的热门机场，用 Antigravity 内置浏览器核对 **Google Flights** 与 **Trip.com** 实时价格并把靠前方案核到付款前一步截图留底，最后交给你一份离线比价网页、一份多表 Excel 与 `.ics` 手机航班日历。

## 安全与隐私

- 严格只查不订：绝不代订、不索要护照号或银行卡、不付款，也不绕过验证码；所有查询记录与历史价格只留在你自己的电脑里。
- 详细说明见 `PRIVACY.md`、`SECURITY.md` 以及 `docs/` 中的完整规范。
"""

ANTIGRAVITY_README_EN = r"""# Flight Monitor — Google Antigravity Bundle

> This archive contains **only the Google Antigravity Edition**, ready to unzip and use with no extra files from other tools.
> Using **Gemini App** instead? Download `flight-monitor-gemini-app.zip` from [GitHub Releases](https://github.com/suirinx/flight-monitor/releases/latest).

## Get Started in 3 Steps

Requires **Python 3.11+** and **[uv](https://docs.astral.sh/uv/)** (only 3 lightweight dependencies; optional `ffmpeg` to compress saved screenshots):

```bash
# 1. Enter this unzipped folder and run one-time setup
cd flight-monitor-antigravity
uv sync

# 2. Run the quick self-check
./fcli.sh doctor        # macOS / Linux / Git Bash
.\fcli.ps1 doctor       # Windows PowerShell
```

3. Open this folder in **Google Antigravity** and say: *"I want to travel — help me find the cheapest flights."*
   - It asks a few short, optional questions about dates, destinations, your passport/visas, and checked bags, then sweeps whole regions, verifies live prices on **Google Flights** and **Trip.com** in Antigravity's built-in browser up to the step before payment, and gives you a single-file offline deal webpage, a multi-sheet Excel workbook, and an `.ics` calendar file.

## Safety & Privacy

- Strictly read-only & local-first: never books tickets, never asks for passport numbers or payment cards, never pays, and never bypasses CAPTCHAs.
- See `PRIVACY.md`, `SECURITY.md`, and the full guides inside `docs/` for details.
"""

GEMINI_README_ZH = r"""# AI 机票比价助手 · Gemini App 专用包

> 本压缩包**只包含 Gemini App 适用版**，解压即用，不含其他工具的多余文件。
> 如果你使用的是 **Google Antigravity**，请前往 [发布页](https://github.com/suirinx/flight-monitor/releases/latest) 下载 `flight-monitor-antigravity.zip`。

## 四步开始使用

提前准备好 **Python 3.11+**、**[uv](https://docs.astral.sh/uv/)** 与本机 **Chrome 浏览器**（仅需 3 个轻量依赖；如需自动压缩截图，可额外安装 `ffmpeg`）：

```bash
# 1. 进入解压后的文件夹并完成一次初始化
cd flight-monitor-gemini-app
uv sync

# 2. 运行一键自检
.\fcli.ps1 doctor       # Windows PowerShell
./fcli.sh doctor        # macOS / Linux / Git Bash
```

3. **打开一个独立的 Chrome 核价窗口**（只用于查票，不影响你平时的网页和账号）：

```powershell
# Windows PowerShell
& "C:\Program Files\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --user-data-dir="$env:TEMP\flight-monitor-chrome-cdp"

# 确认连接正常
.\fcli.ps1 verify-cdp --probe-only
```

4. 在 **Gemini App** 中打开这个文件夹，像聊天一样发一句：**“我想去旅游，帮我找最低价机票”**。
   - 助手会自动扫完整个区域的热门机场，通过这个独立的 Chrome 窗口核对 **Google Flights** 与 **Trip.com** 实时价格并截图留底，自动提醒弃程/甩尾票与签证行李风险，最后交给你一份离线比价网页、一份多表 Excel 与 `.ics` 手机航班日历。

## 安全与隐私

- 严格只查不订：绝不代订、不索要护照号或银行卡、不付款，也不绕过验证码；所有查询记录与历史价格只留在你自己的电脑里。
- 详细说明见 `PRIVACY.md`、`SECURITY.md` 以及 `docs/` 中的完整规范。
"""

GEMINI_README_EN = r"""# Flight Monitor — Gemini App Bundle

> This archive contains **only the Gemini App Edition**, ready to unzip and use with no extra files from other tools.
> Using **Google Antigravity** instead? Download `flight-monitor-antigravity.zip` from [GitHub Releases](https://github.com/suirinx/flight-monitor/releases/latest).

## Get Started in 4 Steps

Requires **Python 3.11+**, **[uv](https://docs.astral.sh/uv/)**, and local **Google Chrome** (only 3 lightweight dependencies; optional `ffmpeg` to compress saved screenshots):

```bash
# 1. Enter this unzipped folder and run one-time setup
cd flight-monitor-gemini-app
uv sync

# 2. Run the quick self-check
./fcli.sh doctor        # macOS / Linux / Git Bash
.\fcli.ps1 doctor       # Windows PowerShell
```

3. **Open a separate local Chrome window** for price checks (leaves your daily tabs and profile untouched):

```powershell
# Windows PowerShell
& "C:\Program Files\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --user-data-dir="$env:TEMP\flight-monitor-chrome-cdp"

# Confirm the connection
.\fcli.ps1 verify-cdp --probe-only
```

4. Open this folder in **Gemini App** and say: *"I want to travel — help me find the cheapest flights."*

## Safety & Privacy

- Strictly read-only & local-first: never books tickets, never asks for passport numbers or payment cards, never pays, and never bypasses CAPTCHAs.
- See `PRIVACY.md`, `SECURITY.md`, and the full guides inside `docs/` for details.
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
    ("HOST_USER_PATH", re.compile(r"(?:[A-Za-z]:[/\\]Users[/\\][^/\\\s\"'`]+|/Users/[^/\s\"'`]+|/home/[^/\s\"'`]+)", re.I)),
    ("HOST_WORKSPACE_PATH", re.compile(r"(?:[A-Za-z]:[/\\](?:gemini-workspace|onedrive)\b|[/\\]onedrive[/\\]|gemini-workspace[/\\])", re.I)),
    ("SECRET", re.compile(r"(sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]{20,}|tvly-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|-----BEGIN\s+[A-Z ]*PRIVATE KEY-----)")),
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
    refs_dir = skill_dir / "references"
    if refs_dir.is_dir():
        for rf in sorted(refs_dir.glob("*.md")):
            items.append((f".agents/skills/flight-monitor/references/{rf.name}", rf))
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
