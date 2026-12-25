<div align="center">

<img src="./docs/assets/flight-monitor-logo.svg" alt="Flight Monitor" width="80" height="80" />

# AI 机票比价助手

在整片区域里找出真正买得到的低价机票，付款前替你核清托运、转机与签证。

[![下载 Antigravity 专用包](https://img.shields.io/badge/Antigravity%20%E4%B8%93%E7%94%A8%E5%8C%85-%E7%82%B9%E5%87%BB%E4%B8%8B%E8%BD%BD%20.zip-0f766e?style=flat-square)](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-antigravity.zip)
[![下载 Gemini App 专用包](https://img.shields.io/badge/Gemini%20App%20%E4%B8%93%E7%94%A8%E5%8C%85-%E7%82%B9%E5%87%BB%E4%B8%8B%E8%BD%BD%20.zip-1d4ed8?style=flat-square)](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-gemini-app.zip)
[![版本](https://img.shields.io/github/v/release/suirinx/flight-monitor?style=flat-square&color=0f766e&label=Release)](https://github.com/suirinx/flight-monitor/releases/latest)
[![CI](https://img.shields.io/github/actions/workflow/status/suirinx/flight-monitor/ci.yml?branch=main&style=flat-square&label=CI)](https://github.com/suirinx/flight-monitor/actions/workflows/ci.yml)
[![在线演示](https://img.shields.io/badge/%E5%9C%A8%E7%BA%BF%E4%BD%93%E9%AA%8C-%E4%BA%A4%E4%BA%92%E7%9C%8B%E6%9D%BF-0284c7?style=flat-square)](https://suirinx.github.io/flight-monitor/?lang=zh)
[![MIT 许可](https://img.shields.io/badge/%E8%AE%B8%E5%8F%AF-MIT-10b981?style=flat-square)](./LICENSE)
[![只查不订安全](https://img.shields.io/badge/%E5%AE%89%E5%85%A8-%E5%8F%AA%E6%9F%A5%E4%B8%8D%E8%AE%A2%20%C2%B7%20%E6%9C%AC%E5%9C%B0%E4%BC%98%E5%85%88-0f172a?style=flat-square)](./PRIVACY.md)

**[下载对应版本](#选择适用版本按工具独立下载零多余文件) · [在线体验](https://suirinx.github.io/flight-monitor/?lang=zh) · [快速开始](#快速开始) · [更新记录](./CHANGELOG.md) · [English](./README.md)**

<img src="./docs/images/zh/html-dashboard.webp" alt="Flight Monitor 离线交互机票看板" width="100%" />

</div>

## 选择适用版本（按工具独立下载，零多余文件）

本仓库针对不同 AI Agent 分别打成**独立的精简 Release 压缩包**（类似 iOS 与 Android，只含你所用工具的必需文件，不包含其他 Agent 目录、CI 或开发测试文件，解压即用，后续还将持续适配更多 Agent）：

| 你使用的工具 | 直接下载专用包（推荐 · 免 Git） | 仅包含核心能力 | 详细说明 |
| :--- | :--- | :--- | :--- |
| **Google Antigravity** | **[下载 Antigravity 专用包 (.zip) ⬇](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-antigravity.zip)** *（约 395 KB）* | 内置隔离浏览器双源核价、L3 截图存证、`--depart-after` 三层早班拦截、`--gf-currency auto` 防 `"Oops"` 回退、双版本统一离线 HTML 工作台、Sidecar 定时任务与 File Preview 侧栏 | 见下方 [快速开始](#快速开始) |
| **Gemini App** | **[下载 Gemini App 专用包 (.zip) ⬇](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-gemini-app.zip)** *（约 430 KB）* | 零依赖本机 Chrome CDP 双源核价（`verify-cdp`）、`--depart-after` 三层早班拦截、`--gf-currency auto` 回退、甩尾/弃程票审计剥离、双版本统一离线 HTML 工作台 | [Gemini App 专页 →](./gemini-app/README.zh-CN.md) |

> **零冗余承诺**：两个 Release 压缩包完全分离，下载任意一个都**不会**夹带另一个 Agent 版本、开发测试或仓库营销图。全部发行包与 SHA256 校验值见 [GitHub Releases](https://github.com/suirinx/flight-monitor/releases/latest)。

## 那张看似超低的机票，加上托运、转机和签证，还真的便宜吗？

搜索列表里“¥2,499 起”的裸票，点进去加上行李可能直接翻倍，或者到结账页才发现是过期缓存价，甚至在中转地悄悄卡一道过境签。**Flight Monitor** 会帮你整片区域并发扫价、用真实浏览器核清付款前总价，并按**你的真实护照与签证**把托运和转机坑提前标出来——半夜不用再开二十个标签页，30 秒就能看懂怎么买最划算。

> 从设计上严格只读、本地优先：绝不下单、绝不索要护照号或银行卡、不付款、不绕过任何验证码，所有查票记录和 SQLite 历史只留在你自己的电脑里。

### 说一句“我想去旅游”，或者先打开在线演示看看

1. **[直接打开在线交互看板](https://suirinx.github.io/flight-monitor/?lang=zh)**（免安装）：双版本统一的零依赖分栏比价工作台——左侧支持 **主榜 TOP10 / 零待核过境签 TOP5 / 含托运行李 TOP5 / 分机场最优 TOP10 / 全部检索 / 暂不推荐与超标** 六榜切换，点任意航班看右侧登机牌纵向时间轴、**同班多平台报价对比**与**浏览器双源待核直链**，最多 3 条并排对比，或下载查看 [中文多表 Excel 样例](./docs/examples/sample-flight-deals-zh.xlsx)。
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
| **双版本统一离线比价工作台** | 零外部 CDN，断网秒开（Antigravity 与 Gemini App 完全统一）。左列表右详情：出发日最低价横条、含 **全部检索** 与 **暂不推荐/超标** 的六榜切换、筛选（**L3 实核** / **航司直出** / 隐藏甩尾票 / 中转 / 含托运）、按 **预估含托运** 或 **抵达余量** 排序、飞行与中转占比条、**同班多平台比价折叠**、**浏览器待核直链面板**、3 方案并排对比、价格走势与手机端底部抽屉。 | [在线体验 ↗](https://suirinx.github.io/flight-monitor/?lang=zh) · [本地中文 HTML](./docs/examples/sample-flight-deals-zh.html) |
| **多币种自动核验 Excel** | 分色排版 **`精选方案速览`**（支持 `CNY / USD / EUR / GBP / JPY` 切换）、按名次展开 **`分票明细`**、永不截断的 **`全量检索底表`**，跑满 2 轮自动内嵌 **价格走势折线图**。 | [中文 `.xlsx` 样例](./docs/examples/sample-flight-deals-zh.xlsx) |
| **`.ics` 航班日历与长期盯价** | 精准换算机场时区并带 24h / 3h 值机提醒的 `.ics` 日历、本地 SQLite 价格曲线、±3 天错峰扫描，以及可选的 **飞书 / Telegram / Discord / Bark** 脱敏降价提醒。 | 每次 `query` 与 `ingest` 一键生成 |

## 快速开始

环境要求：**Python 3.11+** 与 **[uv](https://docs.astral.sh/uv/)** *（仅 3 个核心依赖，`< 80 ms` 启动；可选安装 `ffmpeg` 压缩 L3 截图）*。

| 使用方式 | 适合谁 | 上手方式（零多余下载） |
| :--- | :--- | :--- |
| **Google Antigravity 专用包 *（推荐）*** | 使用 **Antigravity**，需要内置浏览器双源核价、L3 截图存证与侧栏预览 | 点击下载 **[`flight-monitor-antigravity.zip`](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-antigravity.zip)** → 解压 → `uv sync` → 用 **Antigravity** 打开 |
| **Gemini App 专用包 *（推荐）*** | 使用 **Gemini App**，配合本机 Chrome CDP（`verify-cdp`）与甩尾票审计 | 点击下载 **[`flight-monitor-gemini-app.zip`](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-gemini-app.zip)** → 解压 → `uv sync` → 用 **Gemini App** 打开 |
| **免下载命令行体验（`uvx`）** | 30 秒在终端直接试跑一次真实查票 | 直接运行下方 `uvx` 命令，无需下载压缩包 |
| **本地 MCP 服务** | 接入任意兼容 MCP 的 AI 客户端 | 粘贴下方 1 段 JSON 配置 `flight-monitor-mcp` |

**1. Google Antigravity 用户（解压即用，不含 Gemini App 文件）：**

1. 下载 **[`flight-monitor-antigravity.zip`](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-antigravity.zip)** 并解压到本地目录。
2. 在解压后的 `flight-monitor-antigravity/` 文件夹运行初始化与自检：
   ```bash
   cd flight-monitor-antigravity
   uv sync

   .\fcli.ps1 doctor       # Windows PowerShell
   ./fcli.sh doctor        # macOS / Linux / Git Bash
   ```
3. 用 **Google Antigravity** 打开该文件夹，随口发一句：*“我想去旅游，帮我找最低价机票！”*

**2. Gemini App 用户（解压即用，不含 Antigravity 文件）：**

1. 下载 **[`flight-monitor-gemini-app.zip`](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-gemini-app.zip)** 并解压到本地目录。
2. 在解压后的 `flight-monitor-gemini-app/` 文件夹运行 `uv sync` 与 `.\fcli.ps1 doctor`（macOS/Linux 用 `./fcli.sh doctor`），然后按 [Gemini App 使用说明](./gemini-app/README.zh-CN.md) 启动独立本机 Chrome 调试端口并打开文件夹即可。

**3. 命令行免下载体验（`uvx`）或接入本地 MCP 服务：**

```bash
# 一键自检环境、405 座机场库、54 家航司托运库与全球多护照签证库
uvx --from git+https://github.com/suirinx/flight-monitor flight-monitor doctor

# 终端直接体验 2 秒零 API Key 实时查票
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

## 出票之前

Flight Monitor 会在多个独立票源间交叉核价、自动合并代码共享物理同机（如 `FM870` ≈ `MU8640`）、把离谱的单源低价标红为疑似幽灵缓存价，并把入围方案核实到付款前页面、保存压缩 WebP 截图留证。

实时机票库存仍可能随时变动。Flight Monitor 会严格停在填写乘客信息、证件号与付款之前——你只需点开核验好的航司官网或平台直达链接，自行核对退改签条款并完成下单。如果网页弹出验证码或要求强制登录，工具会如实停下、绝不绕过并如实说明缺口；上游接口变动检测默认仅只读汇报，未经你明确确认绝不自动修改代码。

## 开源与隐私

项目采用 [MIT 许可](./LICENSE)。查看[隐私与数据边界](./PRIVACY.md)、[安全政策](./SECURITY.md)、[更新记录](./CHANGELOG.md)、[完整中文执行规范](./docs/机票比价监控规则_Antigravity版_v1.0.md)，或[参与贡献](./CONTRIBUTING.md)。

<details>
<summary>开发者按需 Git 拉取、进阶 CLI 命令、测试套件与目录结构</summary>

```bash
# 如偏好 Git 更新而非下载压缩包，可用稀疏检出只拉所需版本（不下载多余目录）：
# 仅拉取 Antigravity 版（排除 gemini-app/）
git clone --filter=blob:none --no-checkout https://github.com/suirinx/flight-monitor.git flight-monitor-antigravity
cd flight-monitor-antigravity && git sparse-checkout init --no-cone && git sparse-checkout set '/*' '!/gemini-app/' && git checkout

# 仅拉取 Gemini App 版（只下载 gemini-app/）
git clone --filter=blob:none --sparse https://github.com/suirinx/flight-monitor.git flight-monitor-gemini
cd flight-monitor-gemini && git sparse-checkout set gemini-app

# 本地重新构建两个独立的 Release 压缩包并自动自检
uv run python -B -X utf8 .github/scripts/build_release_zips.py --out-dir dist --verify
```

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

# 运行 Antigravity 版全部 39 组跨平台单元与端到端测试
uv run python -B -X utf8 -m unittest discover -s .agents/skills/flight-monitor/tests -p "test_*.py" -v

# 运行独立隔离的 Gemini App 版全部 42 组测试
cd gemini-app; uv run python -B -X utf8 -m unittest discover -s .agents/skills/flight-monitor/tests -p "test_*.py" -v
```

```text
flight-monitor/                               # Google Antigravity 适用版（v1.1.0，默认根目录）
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
│   └── tests/                                # 39 组单元与端到端测试套件
└── gemini-app/                               # Gemini App 适用版（独立隔离目录，42 组测试）
    ├── README.md / README.zh-CN.md           # Gemini App 适用版中英文首页
    ├── AGENTS.md                             # Gemini App 适用版规则与本机 Chrome CDP 前置门禁
    ├── fcli.ps1 / fcli.sh / pyproject.toml   # 独立启动器与依赖锁文件
    ├── docs/                                 # Gemini App 版中英文规范与样例
    └── .agents/skills/flight-monitor/        # 含 cdp_verifier.py、evidence_compressor.py 与双版本统一 HTML 工作台
```

*（运行时生成的 `monitors/` 与 `exports/` 目录已加入 `.gitignore`，个人查票记录、SQLite 账本、HTML 看板、Excel 和 L3 核价截图永远留在你本机。）*

</details>
