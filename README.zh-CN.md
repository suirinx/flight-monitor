<div align="center">

# ✈️ Flight Monitor

**跟 AI 说一句“我想去旅游”，帮你把真正买得到的低价机票清清楚楚摆到眼前。**

<p>
  <a href="README.md">English</a> &nbsp;·&nbsp; <strong>简体中文</strong> &nbsp;·&nbsp; <a href="https://suirinx.github.io/flight-monitor/?lang=zh"><strong>🌐 在线交互看板体验 ↗</strong></a> &nbsp;·&nbsp; <a href="https://github.com/suirinx/flight-monitor/releases/tag/v1.2.1"><strong>🎉 v1.2.1 更新说明 ↗</strong></a>
</p>

<p>
  <a href="https://suirinx.github.io/flight-monitor/?lang=zh"><img alt="在线体验看板" src="https://img.shields.io/badge/%E5%9C%A8%E7%BA%BF%E4%BD%93%E9%AA%8C-%E4%BA%A4%E4%BA%92%E7%9C%8B%E6%9D%BF-0f766e?style=flat-square" /></a>
  <a href="https://github.com/suirinx/flight-monitor/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/suirinx/flight-monitor/actions/workflows/ci.yml/badge.svg" /></a>
  <a href="https://github.com/suirinx/flight-monitor/actions/workflows/canary.yml"><img alt="Live Canary" src="https://github.com/suirinx/flight-monitor/actions/workflows/canary.yml/badge.svg" /></a>
  <a href="LICENSE"><img alt="MIT 开源协议" src="https://img.shields.io/badge/license-MIT-10b981?style=flat-square" /></a>
  <a href="https://github.com/suirinx/flight-monitor/releases/tag/v1.2.1"><img alt="版本" src="https://img.shields.io/badge/release-v1.2.1-2563eb?style=flat-square" /></a>
  <img alt="Python" src="https://img.shields.io/badge/Python-3.11%2B-3776ab?style=flat-square&logo=python&logoColor=white" />
  <img alt="支持 uvx 免克隆" src="https://img.shields.io/badge/%E5%AE%89%E8%A3%85-uvx%20%E5%85%8D%E5%85%8B%E9%9A%86-0284c7?style=flat-square" />
  <img alt="本地 MCP 服务" src="https://img.shields.io/badge/MCP-%E9%9B%B6%E4%BE%9D%E8%B5%96%E6%9C%AC%E5%9C%B0%E6%9C%8D%E5%8A%A1-7c3aed?style=flat-square" />
  <img alt="只查不订安全" src="https://img.shields.io/badge/%E5%AE%89%E5%85%A8-%E5%8F%AA%E6%9F%A5%E4%B8%8D%E8%AE%A2%20%7C%20%E4%B8%8D%E4%BB%98%E6%AC%BE-16a34a?style=flat-square" />
</p>

<img src="docs/images/zh/hero-workflow.webp" alt="开场引导反问对话、39城双向大区并发秒查、低价日历与SQLite购票时机建议" width="100%" />

</div>

---

## 👋 为什么做这个项目

**买张真正便宜的机票，不该熬掉你一整个晚上。**

只要自己买过几次国际机票，这些崩溃瞬间你一定熟：半夜开着二十个标签页来回切、点进“¥1,999 起”的钓鱼裸票发现加上托运直接翻倍、汇率心算到眼花，或者好不容易拼出一张超低价中转票，临出发才发现那趟中转悄悄要办过境签。

**Flight Monitor** 把你的 AI Agent（既可在 **Antigravity** 里开箱即用，也支持终端 **`uvx`** 免克隆运行，或接入任意 **本地 MCP 客户端**）变成一位冷静、靠谱、懂机票规则的朋友。它会帮你整片区域并发扫价、用真实浏览器交叉核实、按**你的真实护照和签证**把坑提前标出来，最后交给你一份打开 30 秒就能拍板的离线 HTML 看板和清晰多表 Excel。

> [!NOTE]
> 🛡️ **安全底线写死在设计里**：全程**只查价、只核验结算前真实总价、只在本机 SQLite 记录走势与导出报告**。绝不下单、绝不索要护照号或证件号、不填银行卡、不付款、不绕过任何验证码。

---

## ✨ v1.2.1 新变化

先看这版最直接省心的几个稳态与零遗漏升级——[查看完整 v1.2.1 双语发布说明 ↗](https://github.com/suirinx/flight-monitor/releases/tag/v1.2.1)：

- **🛡️ 核心枢纽保底 + Trip.com 扫价与结账解耦**：大区 Trip.com 核价强制保底 16 座欧洲核心洲际枢纽（`EUROPE_CORE`），并把共享同一跨洲主干线的非核心廉航接驳上限压在 `≤3` 城；同时将高量 L1/L2 扫价（`>24` 次）与 L3 结账解耦，终核优先走 **航司官网 → Kiwi 原生短链 → 全新/冷却后的 Trip.com 会话**，大幅降低滑块拦截。
- **🚄 上海周边门户扩至 8 城（含 1 小时高铁圈）**：主动开启 `--expand-gateways` 后，上海（`PVG`/`SHA`）现已覆盖 `HKG / ICN / XMN / CAN / PEK / PKX / HGH / NKG` 8 城；其中 `HGH`/`NKG` 跳过无效航空短驳直接走高铁参考估算，`PEK`/`PKX` 自动做高铁 vs 航空比价择优并严格校验最晚落地截止，简报/Excel/HTML 同步支持 8 城展示与 `[高铁]`/`[HSR]` 标牌。
- **📅 短日期窗 Google Flights 逐日预编码直链 + 合并体检**：`2–4` 天单程及 `≤9` 组合短往返窗口自动预生成全日期 `google_flights_urls_by_date`（直达展开态 `Cheapest`）；`merge-quotes` 同步升级门户择优去重合并、非单位覆盖聚合行预警（`NON_UNIT_PLANNED`）及成稿 UTC 时间自动刷新（支持 `--keep-base-timestamp`）。
- **🧭 内置与外接浏览器驱动口径全仓统一**：全面对齐内置隔离 `webview_browser`（直验页面加载、`BROWSER_HOST_FACTS` 核验）与外接 Chrome DevTools MCP（`list_pages` + `Allow`）双路径规范，告别执行口径冲突。

---

## 💬 像跟朋友聊天一样用，不用背任何命令

不用学参数、不用手改配置。用 AI Agent 打开这个项目，想到什么直接说就行：

> **你：** `我明年 2 月想去欧洲玩一周，帮我找找最便宜的飞法！`
>
> **AI：** `没问题！开查前我先一次性确认几件小事（不想填的直接跳过，我按最省心的默认值来）：只查这次还是持续盯降价？接受异地开口程吗？具体日期窗口和最晚落地时间？你拿什么护照、手头已有哪国签证？要不要算托运行李？需要先检查下接口有没有变动，还是直接走默认的混合查票？`

### 不想细答？直接跳过，默认值已经帮你选好了

| AI 会顺口问你的 7 件事 | 跳过不答时的默认做法 |
|---|---|
| **只查这一次，还是长期帮你盯降价？** | 只查本次，不留长期后台任务 |
| **出发/目的地、异地开口与周边门户？** | 支持异地开口程 *（如马德里进、巴塞罗那回）*；周边洲际门户衔接默认**关闭**，你点头才开 |
| **日期窗口（含年份）与最晚落地时间？** | 窗口内每一天都会单独查满配额，低价日不会被别的日期挤掉 |
| **所持护照与目前已有有效签证？** | 自动按 40+ 国际护照与中国 199 国细则提示过境/入境风险——**绝不问护照号** |
| **是否需要计算托运行李额？** | **不算托运**——按极限背包客裸票最低价优先，随时可一键切到“预估含 20kg 托运”视图 |
| **要先只读检查下机票接口更新吗？** | **默认跳过**直接开查；如果正常查票途中顺带撞见接口或页面改版，依然会主动告诉你并等你确认 |
| **选哪种查票模式？** | **混合模式（默认）**——零 Key 39 城快扫 + 真实 Chrome 双源交叉认证 + 预订页实核 |

### 三种查票模式，同一套诚实核验流程

| 模式 | 适合什么场景 | 怎么跑 |
|---|---|---|
| **① 混合模式 *（默认）*** | 既要扫得全、又要核得准 | 零 Key **39 城并发海选** → 真实 Chrome 交叉核查 **Google Flights & Trip.com** → TOP 方案进预订页核价留证 |
| **② 纯浏览器直查** | 不走聚合接口，想独立走一遍真实网页核实 | 真实 Chrome 扫 **Google Flights Explore**（15–25 城），深钻 **Top 8–10 枢纽** + Trip.com 并做预订页终核（约 12–18 分钟） |
| **③ 双模式对照** | 想把两条路径放一起互相检验 | 一次连跑完，合并进 **1 份总账**，并在简报、Excel 与 HTML 看板里直接标出两条路径的差异 |

不管哪种模式，最终入榜的方案都会过这 **3 道诚实关**：
1. **广域海选**：覆盖 **39 座欧洲枢纽**（内置日、英、东南亚、美西/美东、澳新、中东等大区池），并发查 Kiwi、Ryanair、Wizz Air，还支持 **Smart DIY3**（*洲际大门户 + 欧洲廉航短驳*）拼出隐藏低价。
2. **真实 Chrome 交叉核查**：开查前先确认浏览器远程调试连通，不让任何平台静默掉队；自动把代码共享同航班（如 `FM870` ≈ `MU8640`）合为同一席位；如果某单源价格低得离谱，会自动标红提醒 **`⚠ 疑似幽灵缓存价`**。
3. **预订页终核留证（L3）**：把最终入围方案一路点到填写乘客/付款的前一步，确认真实含税总价与中转行李是否直挂，并保存压缩后的 WebP 截图存证。

---

## 🖥️ 在线体验，看看最终拿到什么

不用装任何东西，点开下面链接直接在浏览器里感受一下真实成品：
**[🌐 在线打开交互看板演示（GitHub Pages）](https://suirinx.github.io/flight-monitor/?lang=zh)** · **[本地中文 HTML 样例](docs/examples/sample-flight-deals-zh.html)** · **[下载中文多表 Excel 样例 `.xlsx`](docs/examples/sample-flight-deals-zh.xlsx)**

<p align="center">
  <img src="docs/images/zh/html-dashboard.webp" alt="零依赖单文件离线交互HTML看板：四榜单切换、L3实核与预估含托运排序、即时搜索与历史价格趋势图" width="100%" />
</p>

| 交到你手上的成品 | 为什么 30 秒就能拍板 |
|---|---|
| **🌐 单文件离线交互 HTML 看板** | 不依赖任何外部 CDN，断网也能浏览器秒开。一键切换 **主榜 TOP10 / 零待核过境签 TOP5 / 含托运行李 TOP5 / 分机场最优速览 TOP10**；可筛选 **仅看 L3 实核** 或 **仅看航司直出**，支持按 **预估含托运总价** 重排、关键词秒搜、展开每段时刻与查看走势图。 |
| **📊 人类可读多币种自动核验 Excel** | 首表 **`精选方案速览`** 分色排版，支持切换 `CNY / USD / EUR / GBP / JPY` 等展示币种，旁附透明 **`预估含托运`** 列；次表 **`分票明细`** 按名次列清航班与直达链接；第三表 **`全量检索底表`** 把本轮扫到的所有班次完整存档带筛选（绝不截断！）；跑满 2 轮自动内嵌 **价格走势折线图**。 |
| **📅 标准 `.ics` 日历 + 购票时机建议** | 一键导出标准 `.ics` 航班日历导入苹果 / 谷歌 / Outlook（精准换算机场时区 + 起飞前 24h / 3h 值机提醒），配合本地历史走势与 ±3 天错峰扫描，给出冷静的 **`BUY_NOW` / `BOOK_SOON` / `WATCH_WAIT`** 建议。 |

<p align="center">
  <img src="docs/images/zh/excel-top-picks.webp" alt="自动核验多表Excel精选方案速览：托运加价估算、签证红绿标与内嵌历史价格走势图" width="100%" />
</p>

---

## 🌟 用过就回不去的几个细节

- **🌍 整片区域一起扫，不再盲人摸象**：内置 `EUROPE`（39 城）、`EUROPE_CORE`（16 城）、`CN_HUBS`、`JP`、`UK`、`SE_ASIA`、`US_WEST`、`US_EAST`、`AU_NZ`、`MEDITERRANEAN`、`NORDIC`、`GULF` 等区域池；多日窗口逐日查满配额，还能用 **Smart DIY3** 在截止时间前自动拼出“大门户 + 欧洲廉航”的隐藏神价。
- **🧳 裸票与托运行李清清楚楚，绝不混为一谈**：默认永远把真正便宜的背包客裸票放最前；如果你临时要带箱子，内置 **54 家航司**的 `+20kg` 托运估算参考和多币种一键切换（`CNY / USD / EUR / GBP / JPY / HKD / SGD / AUD / CAD`）随时够用。
- **🛂 按你的真实护照排坑，覆盖 199 国细则**：内置 **40+ 国际护照**（美、英、加、澳、新、港澳台、日、韩、欧盟申根与爱尔兰）及默认封闭的 **中国内地护照 199 国细则**（涵盖 `405` 座机场），自动揪出 `ESTA / UK ETA / eTA / K-ETA / ETIAS`、伦敦换场（`LHR→STN`）、自转入境、双申根中转与境外国内段陷阱。
- **🔔 懂分寸的上游变动提醒**：不主动拖慢你的查票速度；如果正常查票过程中顺带发现了接口或网页改版，会主动向你说明并询问是否更新——**没经你点头，一行代码都不会动**。
- **🔌 怎么顺手怎么接**：免克隆直接 `uvx` 跑，10 秒用 `flight-monitor-mcp` 接入任意 MCP 客户端，还能导出 `.ics` 日历或通过脱敏 HTTPS 给 **Telegram / 飞书 / Discord / Bark / 通用 Webhook** 推降价提醒。
- **🪶 轻量、极速、100% 留在你本机**：只装 **3 个** Python 核心依赖（`openpyxl`、`pyyaml`、`tzdata`），`< 80 ms` 启动，L3 截图自动压成 WebP（省磁盘 `93%–95%`），所有个人记录只在本地流转。

---

## 🚀 60 秒跑起来

**环境要求：** Python **3.11+** 与 [uv](https://docs.astral.sh/uv/) *（可选：安装 `ffmpeg` 用于 L3 截图 WebP 压缩）*

### 方式 A · 免克隆直接体验（`uvx`）

```bash
# 一键自检环境、405 座机场库、54 家航司托运库与全球多护照签证库
uvx --from git+https://github.com/suirinx/flight-monitor flight-monitor doctor

# 终端直接体验 2 秒零 API Key 实时查票
uvx --from git+https://github.com/suirinx/flight-monitor flight-monitor search --from STN --to BCN --depart 2027-01-16 --providers ryanair,kiwi
```

### 方式 B · 克隆为 AI Agent 工作区 *（推荐搭配 Antigravity）*

```bash
git clone https://github.com/suirinx/flight-monitor.git
cd flight-monitor
uv sync

.\fcli.ps1 doctor       # Windows PowerShell
./fcli.sh doctor        # macOS / Linux / Git Bash
```

用你的 AI Agent（例如 **Antigravity**）打开 `flight-monitor` 文件夹，随口发一句：
> **“我想去旅游，帮我找最低价机票！”**

### 方式 C · 作为标准本地 MCP Server 接入 *（任意 MCP 客户端通用）*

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

## 🛠️ 进阶命令、测试与目录结构 *（选读）*

<details>
<summary><strong>点击展开：常用 CLI 示例、测试套件与完整目录结构</strong></summary>

```powershell
# 上海双场 ⇄ 全欧 39 城双向大区开口程 + 动态前 16 城往返 + Smart DIY3（可选周边洲际门户与最晚落地剪枝）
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

# 运行全部 35 组跨平台单元与端到端测试
uv run python -B -X utf8 -m unittest discover -s .agents/skills/flight-monitor/tests -p "test_*.py" -v
```

```text
flight-monitor/
├── README.md                                 # 英文首页
├── README.zh-CN.md                           # 简体中文首页（本文件）
├── LICENSE                                   # MIT 开源协议
├── pyproject.toml                            # PEP 621 打包配置（flight-monitor 与 flight-monitor-mcp，仅 3 依赖）
├── fcli.ps1 / fcli.sh                        # Windows 与 macOS/Linux 快速启动器
├── AGENTS.md                                 # Agent 协作规则与安全红线
├── flight_monitor/                           # 可直接 uvx / pip 安装的命令与 MCP 入口包
├── .github/workflows/
│   ├── ci.yml                                # 跨平台自动化测试 CI（Ubuntu 3.11/3.13 + Windows 3.13）
│   ├── canary.yml                            # 每周只读线上票源健康巡检（+ 手动按需上游漂移检查）
│   ├── pages.yml                             # GitHub Pages 在线交互看板自动部署
│   └── publish-pypi.yml                      # PyPI OIDC 可信发布流水线
├── docs/
│   ├── pages/index.html                      # GitHub Pages 零 CDN 双语在线演示入口页
│   ├── images/zh/ & docs/images/en/          # 中英分离的高清 WebP 实景展示图
│   ├── examples/                             # 脱敏真实生成的中/英文交互 HTML 看板与多表 Excel 样例
│   └── 机票比价监控规则_Antigravity版_v1.0.md # 完整中文执行规范
└── .agents/skills/flight-monitor/
    ├── SKILL.md                              # 5 阶段 Agent 执行流程
    ├── assets/                               # 405 机场库、54 航司托运库、全球 40+ 多护照与 199 国签证库
    ├── scripts/                              # CLI、大区与 Smart DIY3 引擎、HTML/Excel/ICS 导出器与 MCP Server
    └── tests/                                # 36 组单元与端到端测试套件
```

*（运行时生成的 `monitors/` 与 `exports/` 目录已加入 `.gitignore`，个人查票记录、SQLite 账本、HTML 看板、Excel 和 L3 核价截图永远留在你本机。）*

</details>

---

## 📖 延伸文档与开源协议

- **完整中文执行规范**: [docs/机票比价监控规则_Antigravity版_v1.0.md](docs/机票比价监控规则_Antigravity版_v1.0.md)
- **Agent 技能执行流程**: [.agents/skills/flight-monitor/SKILL.md](.agents/skills/flight-monitor/SKILL.md)
- **版本更新记录**: [v1.2.1 双语发布说明](https://github.com/suirinx/flight-monitor/releases/tag/v1.2.1)
- **开源协议**: [MIT License](LICENSE)
