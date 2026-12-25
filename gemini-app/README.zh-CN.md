<div align="center">

<img src="./docs/assets/flight-monitor-logo.svg" alt="Flight Monitor" width="80" height="80" />

# Flight Monitor · Gemini App 适用版

专为 **Gemini App** 打造的离线优先 AI 机票比价工作流——通过本机 Chrome CDP 实核票价、托运、转机、签证与甩尾票风险。

[![下载 Gemini App 专用包](https://img.shields.io/badge/%E4%B8%8B%E8%BD%BD%20Gemini%20App%20%E4%B8%93%E7%94%A8%E5%8C%85-.zip%20%E7%BA%A6%20430KB-1d4ed8?style=flat-square)](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-gemini-app.zip)
[![Antigravity 适用版](https://img.shields.io/badge/Antigravity%20%E9%80%82%E7%94%A8%E7%89%88-%E5%89%8D%E5%BE%80%E4%B8%BB%E9%A1%B5-0f766e?style=flat-square)](../README.zh-CN.md)
[![MIT 许可](https://img.shields.io/badge/%E8%AE%B8%E5%8F%AF-MIT-10b981?style=flat-square)](./LICENSE)
[![只查不订安全](https://img.shields.io/badge/%E5%AE%89%E5%85%A8-%E5%8F%AA%E6%9F%A5%E4%B8%8D%E8%AE%A2%20%C2%B7%20%E6%9C%AC%E5%9C%B0%E4%BC%98%E5%85%88-0f172a?style=flat-square)](./PRIVACY.md)

**[直接下载专用包 ⬇](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-gemini-app.zip) · [Gemini App 版特性](#gemini-app-适用版有何不同) · [快速开始](#快速开始) · [更新记录](./CHANGELOG.md) · [返回主页](../README.zh-CN.md) · [English](./README.md)**

<img src="./docs/images/zh/html-dashboard.webp" alt="Flight Monitor 离线交互机票看板" width="100%" />

</div>

## Gemini App 适用版有何不同？

> **适用工具**：本独立目录 `gemini-app/` 专门面向 **Gemini App**（以及不带 Antigravity 内置 `webview_browser` 子代理的本地终端 + Chrome 工作流），与仓库根目录的 **[Google Antigravity 适用版](../README.zh-CN.md)** 严格隔离、互不干扰。

- **零依赖本机 Chrome CDP 双源核价器（`cdp_verifier.py` / `verify-cdp`）**：纯 Python 标准库实现（无需 Playwright / Selenium），严格仅连接本机回环地址（`127.0.0.1` / `[::1]` 自动回退），隔离标签页完成 Google Flights & Trip.com 卡片级双源核价、L3 付款前截图存证与 `evidence_compressor.py` WebP 压缩，遇 CAPTCHA 或登录墙立即熔断。
- **甩尾/弃程票（Hidden-City）强制审计**：自动识别单源离群低价（较他源低 `>45%` 且差价 `≥¥1,500`）与 Kiwi/L3 检出的甩尾票（`hidden_city: true`），强制剥离免费托运资格以防污染「含托运行李 TOP5」，并在 HTML 看板打红色 `甩尾禁托运` 徽章与一键隐藏开关。
- **最早出发时刻三层拦截（`--depart-after`）与 Google Flights 防 `"Oops"` 币种回退**：在 `search`、`verify-cdp`、`merge-quotes` 三层同步拦截早班机；默认 `--gf-currency auto` 并自动附带无 `&curr=` 的 `url_fallback` 兜底链接。
- **双版本统一离线分栏 HTML 比价工作台（`flight-monitor-workbench-v1.1`）**：严格离线 CSP 单文件看板，融合双版本全部优势——日期丝带、六榜单（含 **全部检索** `search_archive` 与 **暂不推荐/超标** 淘汰透视）、同班多平台比价折叠、红色 `甩尾禁托运` 徽章与隐藏开关、飞行/中转占比条、交互式历史价格走势图、最多 3 方案并排对比、登机牌时间轴，以及一键直达 Google Flights（含无币种兜底）/ Trip.com 的「浏览器双源待核直链面板」。

## 那张看似超低的机票，加上托运、转机和签证，还真的便宜吗？

搜索列表里“¥2,499 起”的裸票，点进去加上行李可能直接翻倍，或者到结账页才发现是过期缓存价，甚至在中转地悄悄卡一道过境签。**Flight Monitor** 会帮你整片区域并发扫价、用真实浏览器核清付款前总价，并按**你的真实护照与签证**把托运和转机坑提前标出来——半夜不用再开二十个标签页，30 秒就能看懂怎么买最划算。

> 从设计上严格只读、本地优先：绝不下单、绝不索要护照号或银行卡、不付款、不绕过任何验证码，所有查票记录和 SQLite 历史只留在你自己的电脑里。

### 说一句“我想去旅游”，或者先打开在线演示看看

1. **[直接打开在线交互看板](https://suirinx.github.io/flight-monitor/?lang=zh)**（免安装），体验 **主榜 TOP10 / 零待核过境签 TOP5 / 含托运行李 TOP5 / 分机场最优速览 TOP10** 四榜切换、按**预估含 20kg 托运**重排，或下载查看 [中文多表 Excel 样例](./docs/examples/sample-flight-deals-zh.xlsx)。
2. **在 Gemini App 里像聊天一样说想去哪**——打开本仓库内的 `gemini-app/` 目录，随口说一句*“我明年 2 月想去欧洲玩一周，帮我找最便宜的飞法”*。查票前会自动提示你启动独立调试端口的本机 Chrome（`--remote-debugging-port=9222`），随后并发扫完最多 **39 座欧洲枢纽**，通过 `verify-cdp` 核验 **Google Flights** 与 **Trip.com** 并对高危低价执行 L3 结算页存证。
3. **30 秒离线拍板**：拿到一份断网也能秒开的零依赖交互 HTML 看板、一份多币种自动核验 Excel（附全量检索底表与历史走势图）、一份标准 `.ics` 航班日历，以及冷静的 **`BUY_NOW` / `BOOK_SOON` / `WATCH_WAIT`** 购票时机建议。

每次查票都原生支持**异地开口程**（*马德里进、巴塞罗那回*）、可选的 **Smart DIY3**（*洲际大门户 + 欧洲廉航短驳*）及周边高铁/洲际门户衔接，内置 **54 家航司 `+20kg` 托运估算**与覆盖 `405` 座机场的 **40+ 国际护照及中国内地护照 199 国签证细则**——自动揪出 `ESTA`、`UK ETA`、伦敦换场（`LHR→STN`）、自转入境与双申根中转陷阱。你可以自由选择**混合模式** *（默认：零 Key 快扫 + 真实浏览器交叉认证 + 预订页实核）*、**纯浏览器直查** *（不走聚合接口的独立路径）* 或**双模式对照** *（两条路径合并进一份总账互相检验）*。

### 看看一次查票会交给你什么

<table>
  <tr>
    <td align="center" width="50%"><img src="./docs/images/zh/hero-workflow.webp" alt="开场引导对话与大区并发海选" /><br /><sub>零门槛对话与整片区域并发扫价</sub></td>
    <td align="center" width="50%"><img src="./docs/images/zh/excel-top-picks.webp" alt="自动核验多表Excel与历史走势图" /><br /><sub>多币种 Excel、签证红绿标与走势图</sub></td>
  </tr>
</table>

| 交到你手上的成品 | 为什么 30 秒就能拍板 | 样例 |
| :--- | :--- | :--- |
| **双版本统一离线 HTML 看板** | 零外部 CDN，断网秒开。支持含 **全部检索** 与 **暂不推荐/超标** 的六榜切换、同班多平台报价对比、浏览器待核直链面板、隐藏甩尾票、筛选 **L3 实核/航司直出**、按 **预估含托运/抵达余量** 排序与走势图浏览。 | [在线体验 ↗](https://suirinx.github.io/flight-monitor/?lang=zh) · [本地中文 HTML](./docs/examples/sample-flight-deals-zh.html) |
| **多币种自动核验 Excel** | 分色排版 **`精选方案速览`**（支持 `CNY / USD / EUR / GBP / JPY` 切换）、按名次展开 **`分票明细`**、永不截断的 **`全量检索底表`**，跑满 2 轮自动内嵌 **价格走势折线图**。 | [中文 `.xlsx` 样例](./docs/examples/sample-flight-deals-zh.xlsx) |
| **`.ics` 航班日历与长期盯价** | 精准换算机场时区并带 24h / 3h 值机提醒的 `.ics` 日历、本地 SQLite 价格曲线、±3 天错峰扫描，以及可选的 **飞书 / Telegram / Discord / Bark** 脱敏降价提醒。 | 每次 `query` 与 `ingest` 一键生成 |

## 快速开始

环境要求：**Python 3.11+** 与 **[uv](https://docs.astral.sh/uv/)** *（仅 3 个核心依赖，`< 80 ms` 启动；可选安装 `ffmpeg` 压缩 L3 截图）*。

| 使用方式 | 适合谁 | 上手方式（零多余下载） |
| :--- | :--- | :--- |
| **下载 Gemini App 专用包 *（推荐 · 免 Git）*** | 在 **Gemini App** 中使用，只下载本版本必需文件（不含 Antigravity 目录与测试文件） | 点击下载 **[`flight-monitor-gemini-app.zip`](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-gemini-app.zip)** → 解压 → `uv sync` → 用 **Gemini App** 打开 |
| **本机 Chrome CDP 核价（`verify-cdp`）** | 无需安装 Playwright，直接连本机隔离 Chrome 做双源核价与 L3 截图 | 启动 `--remote-debugging-port=9222` 隔离 Chrome 后执行 `.\fcli.ps1 verify-cdp` |
| **本地 MCP 服务** | 接入任意兼容 MCP 的客户端 | 指向解压目录内的 `flight-monitor-mcp` |

**1. 直接下载并初始化（无需 `git clone` 全仓库）：**

1. 点击下载 **[`flight-monitor-gemini-app.zip`](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-gemini-app.zip)**（仅约 430 KB，不含 Antigravity 版与开发测试文件）并解压。
2. 在解压后的 `flight-monitor-gemini-app/` 文件夹内运行：

```bash
cd flight-monitor-gemini-app
uv sync

.\fcli.ps1 doctor       # Windows PowerShell
./fcli.sh doctor        # macOS / Linux / Git Bash
```

**2. 启动独立调试端口的本机 Chrome（不碰日常标签页与个人配置）：**

```powershell
# Windows PowerShell
& "C:\Program Files\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --user-data-dir="$env:TEMP\flight-monitor-chrome-cdp"

# 探活本机回环 CDP 连通性
.\fcli.ps1 verify-cdp --probe-only
```

3. 在 **Gemini App** 中打开 `flight-monitor-gemini-app/` 文件夹，随口发一句：*“我想去旅游，帮我找最低价机票！”*

*（如果你使用的是 **Google Antigravity**，请直接下载 **[`flight-monitor-antigravity.zip`](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-antigravity.zip)** 或前往 [主项目页](../README.zh-CN.md)。）*

## 出票之前

Flight Monitor 会在多个独立票源间交叉核价、自动合并代码共享物理同机（如 `FM870` ≈ `MU8640`）、把离谱的单源低价标红为疑似幽灵缓存价，并把入围方案核实到付款前页面、保存压缩 WebP 截图留证。

实时机票库存仍可能随时变动。Flight Monitor 会严格停在填写乘客信息、证件号与付款之前——你只需点开核验好的航司官网或平台直达链接，自行核对退改签条款并完成下单。如果网页弹出验证码或要求强制登录，工具会如实停下、绝不绕过并如实说明缺口；上游接口变动检测默认仅只读汇报，未经你明确确认绝不自动修改代码。

## 开源与隐私

项目采用 [MIT 许可](./LICENSE)。查看[隐私与数据边界](./PRIVACY.md)、[安全政策](./SECURITY.md)、[更新记录](./CHANGELOG.md)、[完整中文执行规范（Gemini App 版）](./docs/机票比价监控规则_GeminiApp版_v1.0.md)，或[参与贡献](./CONTRIBUTING.md)。

<details>
<summary>进阶 CLI 命令、测试套件与目录结构</summary>

```powershell
# 上海双场 ⇄ 全欧 39 城双向大区开口程 + 动态前 16 城往返 + Smart DIY3
.\fcli.ps1 search --from PVG,SHA --to EUROPE --depart 2027-02-05 --depart-end 2027-02-07 `
  --return 2027-02-11 --return-end 2027-02-13 --open-jaw --max-roundtrip-hubs 16 --smart-diy3 `
  --expand-gateways --checked-bags 0 --arrive-before 2027-02-14T09:00:00 --arrive-tz Asia/Shanghai `
  --max-concurrency 6 --check-flex --output quotes.json

# 弹性多日低价日历扫描（找出整个月哪几天最便宜）
.\fcli.ps1 calendar --from BUD --to LTN --start 2027-01-15 --end 2027-02-15

# 单次无痕排榜 + 同时导出多币种 Excel、离线交互 HTML 看板与标准 .ics 航班日历
.\fcli.ps1 query --config cfg.yaml --input quotes.json `
  --export-excel-dir exports --export-html-dir exports --export-ics-dir exports `
  --lang zh --display-currency CNY

# 只读检测上游接口与参考开源库是否有更新（绝不擅自改代码）
.\fcli.ps1 watch-upstream --check-github

# 长期 SQLite 盯价 + 交互看板 + .ics 日历 + 购票时机建议 + 脱敏 HTTPS 降价推送
.\fcli.ps1 init <task_key> --config config.yaml
.\fcli.ps1 gate <task_key>
.\fcli.ps1 fx <task_key> --run-id <run_id> --live
.\fcli.ps1 ingest <task_key> --run-id <run_id> --input quotes.json --export-excel --export-html --export-ics --render-brief --lang zh --display-currency CNY
.\fcli.ps1 buy-advice <task_key> --lang zh
.\fcli.ps1 notify <task_key> --provider feishu --webhook-url <https_url> --dry-run

# 执行本机 Chrome CDP 双源核价 + 可选 L3 终核截图与 WebP 压缩
.\fcli.ps1 verify-cdp --plan quotes.json --output extra.json --evidence-dir exports/evidence --verify-l3 --max-l3 6 --compress-evidence

# 运行 Gemini App 版全部 42 组跨平台单元与端到端测试
uv run python -B -X utf8 -m unittest discover -s .agents/skills/flight-monitor/tests -p "test_*.py" -v
```

```text
gemini-app/                                  # Gemini App 适用版（独立隔离工作区）
├── README.md                                 # 英文首页（Gemini App 版）
├── README.zh-CN.md                           # 简体中文首页（本文件）
├── CHANGELOG.md                              # Gemini App 版更新记录
├── PRIVACY.md / SECURITY.md / CONTRIBUTING.md
├── LICENSE                                   # MIT 开源协议
├── pyproject.toml / uv.lock                  # PEP 621 打包配置（仅 3 依赖，零 Playwright）
├── fcli.ps1 / fcli.sh                        # Windows 与 macOS/Linux 快速启动器
├── AGENTS.md                                 # Gemini App 版协作规则、Chrome CDP 前置门禁与甩尾票红线
├── flight_monitor/                           # 命令与 MCP 入口包
├── docs/
│   ├── assets/flight-monitor-logo.svg        # 品牌矢量图标
│   ├── pages/index.html                      # 本地演示入口页
│   ├── images/zh/ & docs/images/en/          # 中英分离的 WebP 展示图
│   ├── examples/                             # 脱敏中/英文交互 HTML 看板与多表 Excel 样例
│   └── 机票比价监控规则_GeminiApp版_v1.0.md   # 完整中文执行规范（Gemini App 版）
└── .agents/skills/flight-monitor/
    ├── SKILL.md                              # 5 阶段 Gemini App 执行流程
    ├── assets/                               # 405 机场库、54 航司托运库、全球 40+ 多护照与 199 国签证库
    ├── scripts/                              # CLI、cdp_verifier.py、evidence_compressor.py、统一 v1.1 HTML 工作台与 MCP
    └── tests/                                # 42 组单元与端到端测试套件
```

*（运行时生成的 `monitors/` 与 `exports/` 目录已加入 `.gitignore`，个人查票记录、SQLite 账本、HTML 看板、Excel 和 L3 核价截图永远留在你本机。）*

</details>
