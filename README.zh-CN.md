<div align="center">

<img src="./docs/assets/flight-monitor-logo.svg" alt="Flight Monitor" width="80" height="80" />

# AI 机票比价助手

在整片区域里找出真正买得到的低价机票，付款前替你核清托运、转机与签证。

[![Antigravity 版](https://img.shields.io/github/v/release/suirinx/flight-monitor?style=flat-square&color=0f766e&label=Antigravity%20%E7%89%88)](https://github.com/suirinx/flight-monitor/releases/latest)
[![Gemini App 版](https://img.shields.io/badge/Gemini%20App%20%E7%89%88-gemini--app%2F-1d4ed8?style=flat-square)](./gemini-app/README.zh-CN.md)
[![CI](https://img.shields.io/github/actions/workflow/status/suirinx/flight-monitor/ci.yml?branch=main&style=flat-square&label=CI)](https://github.com/suirinx/flight-monitor/actions/workflows/ci.yml)
[![在线演示](https://img.shields.io/badge/%E5%9C%A8%E7%BA%BF%E4%BD%93%E9%AA%8C-%E4%BA%A4%E4%BA%92%E7%9C%8B%E6%9D%BF-0284c7?style=flat-square)](https://suirinx.github.io/flight-monitor/?lang=zh)
[![MIT 许可](https://img.shields.io/badge/%E8%AE%B8%E5%8F%AF-MIT-10b981?style=flat-square)](./LICENSE)
[![只查不订安全](https://img.shields.io/badge/%E5%AE%89%E5%85%A8-%E5%8F%AA%E6%9F%A5%E4%B8%8D%E8%AE%A2%20%C2%B7%20%E6%9C%AC%E5%9C%B0%E4%BC%98%E5%85%88-0f172a?style=flat-square)](./PRIVACY.md)

**[选择适用版本](#选择适用版本各-agent-独立隔离) · [在线体验](https://suirinx.github.io/flight-monitor/?lang=zh) · [快速开始](#快速开始) · [更新记录](./CHANGELOG.md) · [English](./README.md)**

<img src="./docs/images/zh/html-dashboard.webp" alt="Flight Monitor 离线交互机票看板" width="100%" />

</div>

## 选择适用版本（各 Agent 独立隔离）

本仓库针对不同 AI Agent / 软件分别维护**独立隔离的版本目录**（类似 iOS 与 Android，互不干扰，后续还将持续适配更多 Agent），请按你使用的工具选择对应目录：

| 版本 | 适用工具 | 所在目录 | 浏览器双源核价方式 | 专属特性与测试 |
| :--- | :--- | :--- | :--- | :--- |
| **Antigravity 适用版** *（`v1.2.3` · 默认根目录）* | **Google Antigravity**（同时支持免克隆 `uvx` CLI 与本地 MCP 服务） | 仓库根目录（`.`） | 内置隔离 `webview_browser` / `browser` 子代理（双路错峰并发）+ 可选 Chrome DevTools MCP | Rev 26 分栏比价工作台（含「全部检索」5 榜、深青登机牌与 3 方案对比）、Sidecar `<automation-card>`、File Preview 侧栏预览、`uvx`/Wheel 发行（`38` 组测试） |
| **Gemini App 适用版** | **Gemini App**（以及不带 Antigravity 内置浏览器的本地终端 + Chrome AI 工作流） | [`gemini-app/`](./gemini-app/README.zh-CN.md) | 零依赖本机 Chrome CDP 核验器（`cdp_verifier.py` / `verify-cdp`，严格仅连本机回环 `127.0.0.1` / `::1`） | 内置 `verify-cdp` 与 `evidence_compressor.py`、`--depart-after` 三层最早出发时刻拦截、`--gf-currency auto` 防 `"Oops"` 回退、甩尾/弃程票（Hidden-City）审计剥离、`flight-monitor-fare-viewer-v2`（`42` 组测试） |

> **严格隔离说明**：各 Agent 版本各自拥有独立的规则、脚本、测试与样例，互不干扰。使用 **Google Antigravity** 请直接打开仓库根目录；使用 **Gemini App** 请直接进入并打开独立目录 **[`gemini-app/`](./gemini-app/README.zh-CN.md)**；后续新增其他 Agent 版本也将按同样方式独立目录隔离。

## 那张看似超低的机票，加上托运、转机和签证，还真的便宜吗？

搜索列表里“¥2,499 起”的裸票，点进去加上行李可能直接翻倍，或者到结账页才发现是过期缓存价，甚至在中转地悄悄卡一道过境签。**Flight Monitor** 会帮你整片区域并发扫价、用真实浏览器核清付款前总价，并按**你的真实护照与签证**把托运和转机坑提前标出来——半夜不用再开二十个标签页，30 秒就能看懂怎么买最划算。

> 从设计上严格只读、本地优先：绝不下单、绝不索要护照号或银行卡、不付款、不绕过任何验证码，所有查票记录和 SQLite 历史只留在你自己的电脑里。

### 说一句“我想去旅游”，或者先打开在线演示看看

1. **[直接打开在线交互看板](https://suirinx.github.io/flight-monitor/?lang=zh)**（免安装）：左侧航班列表、右侧登机牌式行程详情，支持 **主榜 TOP10 / 零待核过境签 TOP5 / 含托运行李 TOP5 / 分机场最优 TOP10 / 全部检索** 五榜切换，点任意航班看纵向时间轴，最多 3 条并排对比，或下载查看 [中文多表 Excel 样例](./docs/examples/sample-flight-deals-zh.xlsx)。
2. **像聊天一样告诉 AI 你想去哪**——在 **Antigravity** 打开本仓库（或把 `flight-monitor-mcp` 接入任意 MCP 客户端），随口说一句*“我明年 2 月想去欧洲玩一周，帮我找最便宜的飞法”*。AI 只会顺口确认几件小事（跳过不答就用最省心的默认值），随后对窗口内每一天并发扫完最多 **39 座欧洲枢纽**（同时内置日、英、东南亚、美西/美东、澳新与中东区域池），用真实浏览器在 **Google Flights** 与 **Trip.com** 交叉核价，并把入围方案一路核到付款前一步。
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
| **单文件离线比价工作台** | 零外部 CDN，断网秒开。左列表右详情：出发日最低价横条、含 **全部检索** 在内的五榜切换、筛选（**L3 实核** / **航司直出** / 中转次数 / 含托运）、按 **预估含托运** 或 **抵达余量** 排序、飞行与中转占比条、3 方案并排对比、价格走势与手机端底部抽屉。 | [在线体验 ↗](https://suirinx.github.io/flight-monitor/?lang=zh) · [本地中文 HTML](./docs/examples/sample-flight-deals-zh.html) |
| **多币种自动核验 Excel** | 分色排版 **`精选方案速览`**（支持 `CNY / USD / EUR / GBP / JPY` 切换）、按名次展开 **`分票明细`**、永不截断的 **`全量检索底表`**，跑满 2 轮自动内嵌 **价格走势折线图**。 | [中文 `.xlsx` 样例](./docs/examples/sample-flight-deals-zh.xlsx) |
| **`.ics` 航班日历与长期盯价** | 精准换算机场时区并带 24h / 3h 值机提醒的 `.ics` 日历、本地 SQLite 价格曲线、±3 天错峰扫描，以及可选的 **飞书 / Telegram / Discord / Bark** 脱敏降价提醒。 | 每次 `query` 与 `ingest` 一键生成 |

## 快速开始

环境要求：**Python 3.11+** 与 **[uv](https://docs.astral.sh/uv/)** *（仅 3 个核心依赖，`< 80 ms` 启动；可选安装 `ffmpeg` 压缩 L3 截图）*。

| 使用方式 | 适合谁 | 上手方式 |
| :--- | :--- | :--- |
| **免克隆体验（`uvx`）** | 30 秒先跑一次真实查票看看效果 | 直接在终端运行 `uvx` |
| **Google Antigravity 工作区 *（推荐 · 根目录）*** | 使用 **Antigravity**，需要内置浏览器双源核价、L3 截图存证与侧栏预览 | `git clone` + `uv sync`，用 **Antigravity** 打开仓库根目录 |
| **Gemini App 工作区 *（[`gemini-app/`](./gemini-app/README.zh-CN.md)）*** | 使用 **Gemini App**，配合本机 Chrome CDP（`verify-cdp`）与甩尾票审计 | `git clone`，进入 `gemini-app/` 后 `uv sync`，在 **Gemini App** 打开 `gemini-app/` |
| **本地 MCP 服务** | 接入任意兼容 MCP 的 AI 客户端 | 一段 JSON 配置 `flight-monitor-mcp` |

**免克隆直接体验（`uvx`）：**

```bash
# 一键自检环境、405 座机场库、54 家航司托运库与全球多护照签证库
uvx --from git+https://github.com/suirinx/flight-monitor flight-monitor doctor

# 终端直接体验 2 秒零 API Key 实时查票
uvx --from git+https://github.com/suirinx/flight-monitor flight-monitor search --from STN --to BCN --depart 2027-01-16 --providers ryanair,kiwi
```

**克隆为 AI Agent 工作区（推荐搭配 Antigravity）：**

```bash
git clone https://github.com/suirinx/flight-monitor.git
cd flight-monitor
uv sync

.\fcli.ps1 doctor       # Windows PowerShell
./fcli.sh doctor        # macOS / Linux / Git Bash
```

用 **Antigravity** 打开 `flight-monitor` 文件夹，随口发一句：*“我想去旅游，帮我找最低价机票！”*

**作为标准本地 MCP 服务接入：**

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

## 出票之前

Flight Monitor 会在多个独立票源间交叉核价、自动合并代码共享物理同机（如 `FM870` ≈ `MU8640`）、把离谱的单源低价标红为疑似幽灵缓存价，并把入围方案核实到付款前页面、保存压缩 WebP 截图留证。

实时机票库存仍可能随时变动。Flight Monitor 会严格停在填写乘客信息、证件号与付款之前——你只需点开核验好的航司官网或平台直达链接，自行核对退改签条款并完成下单。如果网页弹出验证码或要求强制登录，工具会如实停下、绝不绕过并如实说明缺口；上游接口变动检测默认仅只读汇报，未经你明确确认绝不自动修改代码。

## 开源与隐私

项目采用 [MIT 许可](./LICENSE)。查看[隐私与数据边界](./PRIVACY.md)、[安全政策](./SECURITY.md)、[更新记录](./CHANGELOG.md)、[完整中文执行规范](./docs/机票比价监控规则_Antigravity版_v1.0.md)，或[参与贡献](./CONTRIBUTING.md)。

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

# 运行 Antigravity 版全部 38 组跨平台单元与端到端测试
uv run python -B -X utf8 -m unittest discover -s .agents/skills/flight-monitor/tests -p "test_*.py" -v

# 运行独立隔离的 Gemini App 版全部 42 组测试
cd gemini-app; uv run python -B -X utf8 -m unittest discover -s .agents/skills/flight-monitor/tests -p "test_*.py" -v
```

```text
flight-monitor/                               # Google Antigravity 适用版（v1.2.3，默认根目录）
├── README.md                                 # 英文首页
├── README.zh-CN.md                           # 简体中文首页（本文件）
├── CHANGELOG.md                              # 双语版本更新记录
├── PRIVACY.md / SECURITY.md / CONTRIBUTING.md
├── LICENSE                                   # MIT 开源协议
├── pyproject.toml / uv.lock                  # PEP 621 打包配置（flight-monitor 与 flight-monitor-mcp，仅 3 依赖）
├── fcli.ps1 / fcli.sh                        # Windows 与 macOS/Linux 快速启动器
├── AGENTS.md                                 # Antigravity 版协作规则与安全红线
├── flight_monitor/                           # 可直接 uvx / pip 安装的命令与 MCP 入口包
├── .github/workflows/                        # CI（同时验证双版本）、线上巡检、GitHub Pages 与 PyPI 发布流水线
├── docs/
│   ├── assets/flight-monitor-logo.svg        # 品牌矢量图标
│   ├── pages/index.html                      # GitHub Pages 零 CDN 双语在线演示入口页
│   ├── images/zh/ & docs/images/en/          # 中英分离的高清 WebP 实景展示图
│   ├── examples/                             # 脱敏真实生成的中/英文交互 HTML 看板与多表 Excel 样例
│   └── 机票比价监控规则_Antigravity版_v1.0.md # 完整中文执行规范（Antigravity 版）
├── .agents/skills/flight-monitor/
│   ├── SKILL.md                              # 5 阶段 Antigravity 执行流程
│   ├── assets/                               # 405 机场库、54 航司托运库、全球 40+ 多护照与 199 国签证库
│   ├── scripts/                              # CLI、大区与 Smart DIY3 引擎、HTML/Excel/ICS 导出器与 MCP Server
│   └── tests/                                # 38 组单元与端到端测试套件
└── gemini-app/                               # Gemini App 适用版（独立隔离目录，42 组测试）
    ├── README.md / README.zh-CN.md           # Gemini App 适用版中英文首页
    ├── AGENTS.md                             # Gemini App 适用版规则与本机 Chrome CDP 前置门禁
    ├── fcli.ps1 / fcli.sh / pyproject.toml   # 独立启动器与依赖锁文件
    ├── docs/                                 # Gemini App 版中英文规范与样例
    └── .agents/skills/flight-monitor/        # 含 cdp_verifier.py、evidence_compressor.py 与 Fare Viewer v2
```

*（运行时生成的 `monitors/` 与 `exports/` 目录已加入 `.gitignore`，个人查票记录、SQLite 账本、HTML 看板、Excel 和 L3 核价截图永远留在你本机。）*

</details>
