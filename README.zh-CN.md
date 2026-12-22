<div align="center">

# ✈️ Flight Monitor — 智能最低价机票检索与监控助手

**告诉 AI 一句“我想去旅游”，自动帮你全网扫出真正买得到的最低价机票。**

<p>
  <a href="README.md">English</a> &nbsp;·&nbsp; <strong>简体中文</strong> &nbsp;·&nbsp; <a href="https://suirinx.github.io/flight-monitor/?lang=zh"><strong>🌐 在线交互看板体验 ↗</strong></a>
</p>

<p>
  <a href="https://suirinx.github.io/flight-monitor/?lang=zh"><img alt="在线体验看板" src="https://img.shields.io/badge/%E5%9C%A8%E7%BA%BF%E4%BD%93%E9%AA%8C-%E4%BA%A4%E4%BA%92%E7%9C%8B%E6%9D%BF-0f766e?style=flat-square" /></a>
  <a href="https://github.com/suirinx/flight-monitor/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/suirinx/flight-monitor/actions/workflows/ci.yml/badge.svg" /></a>
  <a href="https://github.com/suirinx/flight-monitor/actions/workflows/canary.yml"><img alt="Live Canary" src="https://github.com/suirinx/flight-monitor/actions/workflows/canary.yml/badge.svg" /></a>
  <a href="LICENSE"><img alt="MIT 开源协议" src="https://img.shields.io/badge/license-MIT-10b981?style=flat-square" /></a>
  <img alt="版本" src="https://img.shields.io/badge/release-v1.1.0-2563eb?style=flat-square" />
  <img alt="Python" src="https://img.shields.io/badge/Python-3.11%2B-3776ab?style=flat-square&logo=python&logoColor=white" />
  <img alt="支持 uvx 免克隆" src="https://img.shields.io/badge/%E5%AE%89%E8%A3%85-uvx%20%E5%85%8D%E5%85%8B%E9%9A%86-0284c7?style=flat-square" />
  <img alt="本地 MCP 服务" src="https://img.shields.io/badge/MCP-%E9%9B%B6%E4%BE%9D%E8%B5%96%E6%9C%AC%E5%9C%B0%E6%9C%8D%E5%8A%A1-7c3aed?style=flat-square" />
  <img alt="只查不订安全" src="https://img.shields.io/badge/%E5%AE%89%E5%85%A8-%E5%8F%AA%E6%9F%A5%E4%B8%8D%E8%AE%A2%20%7C%20%E4%B8%8D%E4%BB%98%E6%AC%BE-16a34a?style=flat-square" />
</p>

<img src="docs/images/zh/hero-workflow.webp" alt="开场引导反问对话、39城返程优先全欧并发秒查、低价日历与SQLite购票时机建议" width="100%" />

</div>

---

**买张真正便宜的机票，不该花掉你一整个晚上。**

你一定也经历过这些崩溃瞬间：同时开二十个标签页来回对比、点进“¥1999 起”的钓鱼裸票发现加上托运行李直接翻倍、汇率心算到眼花，或者好不容易拼出一个便宜中转，临出发才发现要办过境签。

**Flight Monitor** 面向各类**通用 AI Agent**（既可以作为 **Antigravity** 工作区 Skill 开箱即用，也支持 **`uvx` 免克隆直接运行**与**零依赖本地 MCP Server** 接入），只专注做好一件事：**按整片区域并发扫出真正买得到的最低价机票，按你的真实护照和签证把坑排干净，最后交给你一份打开 30 秒就能拍板的离线交互 HTML 看板和清晰多表 Excel——全程不用背任何命令。**

> 🛡️ **安全底线**：全程**只查不订、绝不索要护照号或证件号、不填付款信息、不付款、不绕过任何验证码**。

---

## 💬 怎么用？开口说一句“我想去旅游”就行

不用学命令、不用改配置文件。打开这个项目，像跟懂旅行的朋友聊天一样随口说一句：

1. **你随口说：** `我明年 2 月想去欧洲玩一周，帮我全网找最便宜的机票！`
2. **AI 在一轮精炼反问里帮你问齐 7 件事** *（选填项不回复自动走最省心的默认值）*：
   - **只查这一次，还是持续帮你盯降价？** *（默认仅查本次，无痕不留长期任务）*
   - **出发地、目的地与周边洲际门户？**是否接受**异地开口程** *（例如马德里进、巴塞罗那回）*？是否愿把出发端扩展至周边门户 *（如上海外附查 `HKG/ICN/XMN/CAN` 做高铁/廉航衔接——**不回复默认关闭**）*？
   - **出发与返程日期窗口（含年份）**，以及最晚落地时间？
   - **所持护照国家/地区 + 目前已有有效签证？** *（内置 40+ 国际护照 ETA 与中国 199 国细则，支持双护照——**绝不问护照号**）*
   - **是否需要计算托运行李额？**以及中转和预算偏好？ *（**不回复默认不需要行李额**——按极限背包客裸票最低价优先；如果临时想带箱子，随时一键切到“预估含 20kg 托运”参考列与“含托运行李最优 TOP5”）*
   - **是否需要先只读检查 Kiwi / Ryanair / Wizz Air 等接口有无更新？** *（**选填，不回复默认不检查直接开查**；若正常查票中顺带发现接口或页面变化，也会主动告知并询问是否要更新；无论何时发现变动均须你确认才改代码）*
   - **选择哪种查票模式？** *（**不回复默认选 ① 混合模式/规则 B**）*：
     - **① 混合模式（规则 B · 默认）**：零 Key **全欧 39 城海选**（3 次全区雷达置顶 + 优先探明返程 + 动态前 16 城往返 + 精确多日日期窗 + 跨洲廉航剪枝）+ 真实 Chrome 双源交叉认证 + L3 预订页终核；
     - **② 纯浏览器直查兜底（规则 A）**：不走零 Key 聚合接口，真实 Chrome 先用 **Google Flights Explore 往返+单程双图扫 15–25 城**，再深钻 **Top 8–10 枢纽** + Trip.com 压价前 6–8 城 + L3 终核（约 12–18 分钟），作为独立真实性兜底路径；
     - **③ 双模式对照互相检验（A+B）**：连续执行（不强等 20 分钟），合并输出 **1 份总账**，并在简报、Excel 与 HTML 看板专设「规则 A vs 规则 B 差异与交叉验真对照」。
3. **三阶段自动化查票与防坑闭环：**

| 阶段 | 自动完成的工作 |
|---|---|
| **阶段 1 · 零 Key 39 城返程优先海选** *（混合/双模式）* | `EUROPE` 覆盖 **39 城**（含 `ORY/GVA/LTN`，另留 `EUROPE_CORE` 16 城速查），通过 Kiwi MCP（自带自适应节流与 403/429 熔断器）、Ryanair 与 Wizz Air（跨洲自动跳过廉航空跑），按 **3 次全区雷达 → 优先探明 39 城返程 → 不合并双场去程 → 动态前 16 城往返 + Smart DIY3** 执行；多日窗默认 **`--per-day` 逐日独立查满配额**，全量写入无截断底表。 |
| **阶段 2 · 真实 Chrome 双源交叉认证** | 先通过 Chrome 远程调试“允许”握手门禁，稳查 Google Flights（精确日期 + Explore 往返/单程双地图）与 Trip.com，严守 **多日 Valid-vs-Valid 分支定界零漏查**（窗内任一未查日价格条起价 `<` 当前合规最低价必切去核查）；自动按物理航班对齐代码共享（如 `FM870` ≈ `MU8640`），单源异常偏低（`≥35%` 且 `≥¥1,500`）自动标红 **`⚠疑似幽灵缓存价`**。 |
| **阶段 3 · L3 预订页终核留证** | 仅对 TOP 方案、幽灵价预警与全部分票进入结算前一步核实真实含税总价与中转行李是否直挂（检出非直挂自动升级签证提醒），并压缩 WebP 截图存证（`BOOKING_CHECKED`）。 |

---

## 🖥️ 在线演示 · 离线交互 HTML 看板 · 多币种 Excel · `.ics` 日历

无需安装，直接在浏览器点开体验真实交互看板：
**[🌐 在线打开交互看板演示（GitHub Pages）](https://suirinx.github.io/flight-monitor/?lang=zh)** · **[本地中文 HTML 样例](docs/examples/sample-flight-deals-zh.html)** · **[下载中文多表 Excel 样例 `.xlsx`](docs/examples/sample-flight-deals-zh.xlsx)**

<p align="center">
  <img src="docs/images/zh/html-dashboard.webp" alt="零依赖单文件离线交互HTML看板：三榜单切换、L3实核与预估含托运排序、即时搜索与历史价格趋势图" width="100%" />
</p>

| 交付成品 | 为什么 30 秒就能拍板 |
|---|---|
| **🌐 单文件离线交互 HTML 看板** | 零外部 CDN、断网直接浏览器秒开：一键切换 **主榜 TOP10 / 零待核过境签 TOP5 / 含托运行李 TOP5**，支持 **仅看 L3 实核**、**仅看航司直出**、**按预估含托运总价排序**、机场/航司实时搜索、逐段时刻展开与交互式 SVG 价格走势图。 |
| **📊 人类可读多币种自动核验 Excel** | 首表 **`精选方案速览`** 三色分榜（支持 `--display-currency CNY\|USD\|EUR\|GBP\|JPY...` 切换展示币种，SQLite 底层恒存 `CNY`），附透明 **`预估含托运`** 参考列，次表 **`分票明细`** 按名次列清航班号、时刻、航程与购票链接，第三表 **`全量检索底表`** 完整归档本轮搜到的全部班次、行程与价格（带首行冻结与 AutoFilter，绝不截断！），满 2 轮自动内嵌 **价格走势折线图**。 |
| **📅 标准 `.ics` 航班日历 + 购票时机建议** | 一键导出标准 RFC 5545 `.ics` 文件直接导入苹果/谷歌/Outlook 日历（IANA 精确 UTC 时刻 + 起飞前 24h/3h 值机提醒），配合 SQLite 历史分位、Price Insights 与 ±3 天错峰提示给出 **`BUY_NOW` / `BOOK_SOON` / `WATCH_WAIT`** 建议。 |

<p align="center">
  <img src="docs/images/zh/excel-top-picks.webp" alt="自动核验多表Excel精选方案速览：托运加价估算、签证红绿标与内嵌历史价格走势图" width="100%" />
</p>

---

## ✨ 为什么值得用？

- **🌍 39 城返程优先海选 + 动态前 16 城往返 + 精确多日窗 + Smart DIY3**：内置 `EUROPE`（39 城）、`EUROPE_CORE`（16 城）、`EUROPE_GATEWAYS`、`CN_HUBS`、`JP`、`UK`、`SE_ASIA`、`US_WEST`、`US_EAST`、`AU_NZ`、`MEDITERRANEAN`、`NORDIC`、`GULF` 等大区预设；3 次全区雷达置顶、优先探明返程、去程双场分开不丢虹桥低价、返程与往返大区自动同城合并、动态前 16 城往返配对、精确 `--depart-end`/`--return-end` 默认 `--per-day` 逐日满配额防挤占（加浏览器 Valid-vs-Valid 多日零漏查），加 `--smart-diy3` 还能自动把跨洲门户与 Ryanair/Wizz Air 廉航拼成三票隐藏神价。
- **🧳 极限背包客精准筛价 + 多币种展示**：支持原生免托运筛价（`--checked-bags 0` / `adults_hold_bags: [0]`），默认主榜永远按裸票 `TICKET_TOTAL` 由低到高排；旁附 54 航司透明 `ESTIMATED` 20kg 托运参考价，并支持 `--display-currency` 一键以 `CNY`/`USD`/`EUR`/`GBP`/`JPY`/`HKD`/`SGD`/`AUD`/`CAD` 输出 Excel、HTML 与简报。
- **🛂 全球 40+ 国际护照 ETA + 中国 199 国签证防踩坑**：完整覆盖 **中国内地（199 国默认封闭细则）** 以及 **美、英、加、澳、新、港澳台、日、韩、欧盟申根 + 爱尔兰** 等 40+ 护照的免签与电子旅行许可规则（`ESTA` / `UK ETA` / `eTA` / `K-ETA` / `ETIAS`），自动揪出伦敦换场（`LHR→STN`）、自转入境、双申根中转与境外国内段陷阱。
- **🔔 查票前按需检查 + 查票中变动主动提醒（确认后才更新）**：重新发起任务前由 Agent 主动询问是否先只读检查上游接口变动（**不回复默认不检查**）；同时在正常查票过程中若顺带捕获到接口改版信号（如 Wizz Air 版本号升级、Kiwi MCP 参数报错、Ryanair 结构变动或页面改版），也会**主动向你报告并询问是否需要更新适配**——无论哪种方式，均**等你明确确认后才改代码，绝不擅自变更**。
- **🔌 支持 `uvx` 免克隆 + 标准本地 MCP + `.ics` 日历 + 多平台降价推送**：无需克隆即可用 `uvx` 体验，10 秒以 `flight-monitor-mcp` 接入任意 MCP 客户端，一键导出 `.ics` 日历提醒，并支持脱敏 HTTPS 降价推送（**Telegram / 飞书 / Discord / Bark / 通用 Webhook**）。
- **🪶 快、轻、100% 本地优先**：严格只装 **3 个** Python 核心依赖（`openpyxl`、`pyyaml`、`tzdata`），`< 80 ms` 懒加载启动，Excel 流式只读自检、L3 截图自动压 WebP（省磁盘 `93%–95%`）。

---

## 🚀 60 秒装好开用

**环境要求：** Python **3.11+** 与 [uv](https://docs.astral.sh/uv/) *（可选：安装 `ffmpeg` 用于 L3 截图 WebP 压缩）*

### 方式 A · 免克隆直接体验（`uvx`）

```bash
# 一键自检环境、405 机场库、54 航司托运库与全球多护照签证库
uvx --from git+https://github.com/suirinx/flight-monitor flight-monitor doctor

# 终端直接体验 2 秒零 API Key 实时秒查
uvx --from git+https://github.com/suirinx/flight-monitor flight-monitor search --from STN --to BCN --depart 2027-01-16 --providers ryanair,kiwi
```

### 方式 B · 克隆为 AI Agent 工作区（推荐搭配 Antigravity 使用）

```bash
git clone https://github.com/suirinx/flight-monitor.git
cd flight-monitor
uv sync

.\fcli.ps1 doctor       # Windows PowerShell
./fcli.sh doctor        # macOS / Linux / Git Bash
```

装好后，用你的 AI Agent（例如 **Antigravity**）打开 `flight-monitor` 文件夹，随口发一句：
> **“我想去旅游，帮我找最低价机票！”**

### 🔌 作为标准本地 MCP Server 接入 *（任意 MCP 客户端通用）*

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

## 🛠️ 进阶 CLI 命令、测试与目录结构 *（选读）*

<details>
<summary><strong>点击展开：全区开口程命令、测试套件与完整目录结构</strong></summary>

```powershell
# 上海双场 ⇄ 全欧 39 城返程优先开口程 + 动态前 16 城往返 + 精确多日窗 + Smart DIY3 三票海选（带最晚落地剪枝）
.\fcli.ps1 search --from PVG,SHA --to EUROPE --depart 2027-02-05 --depart-end 2027-02-07 `
  --return 2027-02-11 --return-end 2027-02-13 --open-jaw --max-roundtrip-hubs 16 --smart-diy3 --checked-bags 0 `
  --arrive-before 2027-02-14T09:00:00 --arrive-tz Asia/Shanghai `
  --max-concurrency 6 --check-flex --output quotes.json

# 弹性多日低价日历扫描（找出整个月哪几天最便宜）
.\fcli.ps1 calendar --from BUD --to LTN --start 2027-01-15 --end 2027-02-15

# 单次无痕排榜 + 同时导出多币种 Excel、离线交互 HTML 看板与标准 .ics 航班日历
.\fcli.ps1 query --config cfg.yaml --input quotes.json `
  --export-excel-dir exports --export-html-dir exports --export-ics-dir exports `
  --lang zh --display-currency CNY

# 只读检测上游接口（Google Flights/Kiwi/Ryanair/Wizz Air 与参考开源库）是否有更新（绝不擅自改代码）
.\fcli.ps1 watch-upstream --check-github

# 长期 SQLite 盯价 + 交互看板 + .ics 日历 + 购票时机建议 + 脱敏 HTTPS 降价推送
.\fcli.ps1 init <task_key> --config config.yaml
.\fcli.ps1 gate <task_key>
.\fcli.ps1 fx <task_key> --run-id <run_id> --live
.\fcli.ps1 ingest <task_key> --run-id <run_id> --input quotes.json --export-excel --export-html --export-ics --render-brief --lang zh --display-currency CNY
.\fcli.ps1 buy-advice <task_key> --lang zh
.\fcli.ps1 notify <task_key> --provider feishu --webhook-url <https_url> --dry-run

# 运行全套跨平台单元与端到端测试
uv run python -B -X utf8 -m unittest discover -s .agents/skills/flight-monitor/tests -p "test_*.py" -v
```

```text
flight-monitor/
├── README.md                                 # 纯英文首页
├── README.zh-CN.md                           # 纯简体中文首页（本文件）
├── LICENSE                                   # MIT 开源协议
├── pyproject.toml                            # PEP 621 打包配置（flight-monitor 与 flight-monitor-mcp，仅 3 依赖）
├── fcli.ps1 / fcli.sh                        # Windows 与 macOS/Linux 零开销快速启动器
├── AGENTS.md                                 # Agent 协作规则与安全红线
├── flight_monitor/                           # 可直接 uvx/pip 安装的命令与 MCP 入口包
├── .github/workflows/
│   ├── ci.yml                                # 跨平台自动化测试 CI（Ubuntu 3.11/3.13 + Windows 3.13）
│   ├── canary.yml                            # 每周只读线上票源健康巡检（+ 手动按需上游漂移检查）
│   ├── pages.yml                             # GitHub Pages 在线交互看板自动部署
│   └── publish-pypi.yml                      # PyPI OIDC 可信发布流水线
├── docs/
│   ├── pages/index.html                      # GitHub Pages 零 CDN 双语在线演示入口页
│   ├── images/zh/ & docs/images/en/          # 中英完全分离的高清 WebP 实景展示图
│   ├── examples/                             # 脱敏真实生成的中/英文交互 HTML 看板与多表 Excel 样例
│   └── 机票比价监控规则_Antigravity版_v1.0.md # 完整 13 节中文执行规范
└── .agents/skills/flight-monitor/
    ├── SKILL.md                              # 5 阶段 Agent 执行流程
    ├── assets/                               # 405 机场库、54 航司托运库、全球 40+ 多护照与 199 国签证库、上游接口基线
    ├── scripts/                              # CLI、多机场与 Smart DIY3 引擎、HTML/Excel/ICS 导出器与 MCP Server
    └── tests/                                # 全面 31 组单元与端到端测试套件
```

*（运行时生成的 `monitors/` 与 `exports/` 目录已加入 `.gitignore`，个人查票记录、SQLite 账本、HTML 看板、Excel 和 L3 核价截图永远留在你本机。）*

</details>

---

## 📖 文档索引

- **中文完整执行规范**: [docs/机票比价监控规则_Antigravity版_v1.0.md](docs/机票比价监控规则_Antigravity版_v1.0.md)
- **Agent 技能执行流程**: [.agents/skills/flight-monitor/SKILL.md](.agents/skills/flight-monitor/SKILL.md)
- **开源协议**: [MIT License](LICENSE)
