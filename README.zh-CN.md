<div align="center">

<img src="./docs/assets/flight-monitor-logo.svg" alt="AI 机票比价助手 · Flight Monitor" width="80" height="80" />

# AI 机票比价助手 · Flight Monitor

把全网便宜机票、托运行李、转机时间和签证提醒放在一起看。

[![版本](https://img.shields.io/github/v/release/suirinx/flight-monitor?style=flat-square&color=0f766e&label=%E7%89%88%E6%9C%AC)](https://github.com/suirinx/flight-monitor/releases/latest)
[![CI](https://img.shields.io/github/actions/workflow/status/suirinx/flight-monitor/ci.yml?branch=main&style=flat-square&label=CI)](https://github.com/suirinx/flight-monitor/actions/workflows/ci.yml)
[![在线体验](https://img.shields.io/badge/%E5%9C%A8%E7%BA%BF%E4%BD%93%E9%AA%8C-%E6%AF%94%E4%BB%B7%E7%9C%8B%E6%9D%BF-0284c7?style=flat-square)](https://suirinx.github.io/flight-monitor/?lang=zh)
[![MIT 许可](https://img.shields.io/badge/%E8%AE%B8%E5%8F%AF-MIT-10b981?style=flat-square)](./LICENSE)
[![只查不订 · 本地优先](https://img.shields.io/badge/%E9%9A%90%E7%A7%81-%E5%8F%AA%E6%9F%A5%E4%B8%8D%E8%AE%A2%20%C2%B7%20%E6%9C%AC%E5%9C%B0%E4%BC%98%E5%85%88-0f172a?style=flat-square)](./PRIVACY.md)

**[下载使用](#下载与使用) · [在线体验](https://suirinx.github.io/flight-monitor/?lang=zh) · [更新记录](./CHANGELOG.md) · [English](./README.md)**

<img src="./docs/images/zh/html-dashboard.webp" alt="AI 机票比价助手离线看板" width="100%" />

</div>

## 那张标价最低的机票，最后真的最划算吗？

搜索列表里看着最便宜的机票，点进去加上托运行李可能立刻翻倍，或者走到付款前才发现早就涨价，甚至在中转机场悄悄卡一道过境签。**AI 机票比价助手**会替你把整片区域的机票扫一遍，用真实浏览器点到付款前核对最终价格，再结合你手里的护照和签证，把行李加价与转机坑提前标明白。

> 本工具仅用于查价、核对和整理，**绝不代订、不索要护照号或银行卡、不付款，也不绕过验证码**；所有查票记录和历史价格只留在你自己的电脑里。

### 说一句“我想去旅游”，或者先打开在线演示看看

1. **[直接打开在线演示](https://suirinx.github.io/flight-monitor/?lang=zh)**（免安装）：提前看看查完票交到你手上的离线比价网页——可以一键切换「主榜」「免折腾过境签」「含托运行李」「按机场看最低」等视角，点任意航班查看飞行时间轴和同一班飞机在不同平台的价格对比，最多把 3 套方案并排对比；也可以下载[示例 Excel](./docs/examples/sample-flight-deals-zh.xlsx) 看看。
2. **像聊天一样告诉 AI 你想去哪**：在你的 AI 工具里打开文件夹，直接说一句*“我明年 2 月想去欧洲玩一周，帮我找最便宜的飞法”*。AI 只会用一轮简短问题确认出发地、大概日期、护照与已有签证、要不要带托运行李（不想答的跳过就行，会自动用最省心的默认方式）。
3. **30 秒看懂怎么买最省**：AI 会先并发扫完整个区域的城市和日期（例如欧洲近 40 座热门机场），再用真实浏览器到 **Google Flights** 与 **Trip.com** 核实实时价格，把最靠前的方案点到付款前一步截图留底，最后交给你一份断网也能打开的**比价网页**、一份**多表 Excel** 和可直接导入手机的 **`.ics` 航班日历**。

无论是单程、往返、**不同城市进出**（比如马德里进、巴塞罗那回），还是**周边城市坐高铁出发**、**分段拼票**，都会把完整总价算清楚。内置 54 家常见航司的托运行李加价参考，以及 40 多种护照与中国内地护照的 199 国签证规则——像英国电子旅行许可、伦敦换机场、自行转机重托行李，或者不能托运行李的“弃程/甩尾票”，都会提前用醒目标签提醒你。如果想长期蹲降价，也可以按航线记录本地价格走势、获取「建议入手 / 近期留意 / 继续观望」参考，或开启定时盯价（定时任务默认关闭，需要你亲自确认才会运行）。

### 一次查票你会拿到什么

<table>
  <tr>
    <td align="center" width="50%"><img src="./docs/images/zh/hero-workflow.webp" alt="零门槛对话与整片区域并发扫价" /><br /><sub>像聊天一样提需求，整片区域一次扫完</sub></td>
    <td align="center" width="50%"><img src="./docs/images/zh/excel-top-picks.webp" alt="多币种 Excel 总表与历史走势图" /><br /><sub>多币种 Excel、托运与签证提醒、价格走势图</sub></td>
  </tr>
</table>

- **离线比价网页**（[在线体验 ↗](https://suirinx.github.io/flight-monitor/?lang=zh) · [本地样例](./docs/examples/sample-flight-deals-zh.html)）：单个文件断网也能直接打开。左边按榜单、日期、中转次数、是否含托运或隐藏甩尾票快速筛选，右边看飞行与候机时间轴、同班多平台比价、签证和行李提醒，还能一键跳去 Google Flights / Trip.com 自己再看一眼，或挑 3 套方案并排对比。
- **多表 Excel 总账**（[示例 `.xlsx`](./docs/examples/sample-flight-deals-zh.xlsx)）：首页「精选方案速览」支持人民币、美元、欧元、英镑、日元等币种显示，附逐段明细、完整保留的「全量检索底表」，以及连续追踪 2 轮以上自动生成的价格走势折线图。
- **手机航班日历与降价提醒**：自动导出带准确机场时区、起飞前 24 小时与 3 小时值机提醒的 `.ics` 日历；开启长期盯价时，还可选配飞书、Telegram、Discord 或 Bark 接收脱敏降价提醒。

## 下载与使用

按你平时使用的 AI 工具，**直接下载对应的精简压缩包即可**——两个版本完全分开打包，只包含你所用工具需要的文件，解压就能用，不需要懂 Git。

| 版本 | 适用工具 | 说明 |
| :--- | :--- | :--- |
| **[Antigravity 专用包 (.zip)](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-antigravity.zip)** *（约 395 KB）* | **Google Antigravity** | 开箱即用，直接配合 Antigravity 内置浏览器自动核价、截图留底、定时盯价与侧栏预览 |
| **[Gemini App 专用包 (.zip)](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-gemini-app.zip)** *（约 430 KB）* | **Gemini App** | 专为 Gemini App 准备，配合电脑上独立打开的 Chrome 窗口自动核价，详见 [Gemini App 说明](./gemini-app/README.zh-CN.md) |

> 全部发行包与校验清单可在 [发布页](https://github.com/suirinx/flight-monitor/releases/latest) 查看。

### 三步开始使用

提前准备好 **Python 3.11+** 和 **[uv](https://docs.astral.sh/uv/)**（只需安装 3 个轻量依赖；如需自动压缩截图，可额外安装 `ffmpeg`）：

1. 下载上面对应的 `.zip` 压缩包并解压到本地文件夹；
2. 在解压后的文件夹里运行一次初始化和自检：
   ```bash
   cd flight-monitor-antigravity
   uv sync

   .\fcli.ps1 doctor       # Windows PowerShell
   ./fcli.sh doctor        # macOS / Linux / Git Bash
   ```
3. 用 **Google Antigravity**（或 **Gemini App**，需先按[专页说明](./gemini-app/README.zh-CN.md)打开一个独立 Chrome 窗口）打开这个文件夹，发一句：**“我想去旅游，帮我找最低价机票”**。

也支持直接在终端通过命令行体验，或接入其他兼容 MCP 的 AI 客户端（具体命令见文末折叠区）。

## 买票之前

助手会交叉核对多个平台的价格、合并同一架飞机的重复报价、提醒低得不合理的“疑似过期低价”，并把靠前的方案核实到付款前页面、保存截图留底。

机票余票和价格随时可能波动。助手会严格停在填写姓名、证件号和付款之前——最后请点开给出的航司官网或平台直达链接，自行核对退改签与行李规则后完成购票。如果网站弹出验证码或要求登录，助手会如实停下并说明缺口，绝不强行绕过；上游接口变动检查也只做汇报，未经你同意不会自动改代码。

## 开源与隐私

项目采用 [MIT 许可](./LICENSE)。查看[隐私说明](./PRIVACY.md)、[安全政策](./SECURITY.md)、[更新记录](./CHANGELOG.md)、[完整执行规范](./docs/机票比价监控规则_Antigravity版_v1.0.md)，或[参与贡献](./CONTRIBUTING.md)。

<details>
<summary>开发者与进阶用法（命令行、MCP 接入、按需 Git 拉取与目录结构）</summary>

### 命令行免下载体验（`uvx`）与本地 MCP 服务

```bash
# 一键自检环境与内置机场/行李/签证库
uvx --from git+https://github.com/suirinx/flight-monitor flight-monitor doctor

# 终端直接试跑一次实时查票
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

### 按需 Git 拉取与本地打包

```bash
# 仅拉取 Antigravity 版（排除 gemini-app/）
git clone --filter=blob:none --no-checkout https://github.com/suirinx/flight-monitor.git flight-monitor-antigravity
cd flight-monitor-antigravity && git sparse-checkout init --no-cone && git sparse-checkout set '/*' '!/gemini-app/' && git checkout

# 仅拉取 Gemini App 版（只下载 gemini-app/）
git clone --filter=blob:none --sparse https://github.com/suirinx/flight-monitor.git flight-monitor-gemini
cd flight-monitor-gemini && git sparse-checkout set gemini-app

# 本地重新构建两个独立发行包并自动自检
uv run python -B -X utf8 .github/scripts/build_release_zips.py --out-dir dist --verify
```

### 常用 CLI 命令与测试套件

```powershell
# 全欧 39 城双向大区开口程 + 动态前 16 城往返 + Smart DIY3
.\fcli.ps1 search --from PVG,SHA --to EUROPE --depart 2027-02-05 --depart-end 2027-02-07 `
  --return 2027-02-11 --return-end 2027-02-13 --open-jaw --max-roundtrip-hubs 16 --smart-diy3 `
  --expand-gateways --checked-bags 0 --arrive-before 2027-02-14T09:00:00 --arrive-tz Asia/Shanghai `
  --max-concurrency 6 --check-flex --output quotes.json

# 弹性多日低价日历扫描
.\fcli.ps1 calendar --from BUD --to LTN --start 2027-01-15 --end 2027-02-15

# 单次排榜并导出多币种 Excel、离线 HTML 看板与 .ics 日历
.\fcli.ps1 query --config cfg.yaml --input quotes.json `
  --export-excel-dir exports --export-html-dir exports --export-ics-dir exports `
  --lang zh --display-currency CNY

# 只读检查上游接口与参考开源库是否有变动
.\fcli.ps1 watch-upstream --check-github

# 长期 SQLite 盯价与降价推送
.\fcli.ps1 init <task_key> --config config.yaml
.\fcli.ps1 gate <task_key>
.\fcli.ps1 fx <task_key> --run-id <run_id> --live
.\fcli.ps1 ingest <task_key> --run-id <run_id> --input quotes.json --export-excel --export-html --export-ics --render-brief --lang zh --display-currency CNY
.\fcli.ps1 buy-advice <task_key> --lang zh
.\fcli.ps1 notify <task_key> --provider feishu --webhook-url <https_url> --dry-run

# 运行双版本单元测试
uv run python -B -X utf8 -m unittest discover -s .agents/skills/flight-monitor/tests -p "test_*.py" -v
cd gemini-app; uv run python -B -X utf8 -m unittest discover -s .agents/skills/flight-monitor/tests -p "test_*.py" -v
```

### 仓库结构

```text
flight-monitor/                               # Google Antigravity 适用版（默认根目录）
├── README.md / README.zh-CN.md               # 中英文项目主页
├── CHANGELOG.md                              # 更新记录
├── PRIVACY.md / SECURITY.md / CONTRIBUTING.md / LICENSE
├── pyproject.toml / uv.lock                  # 打包与依赖配置（仅 3 个运行依赖）
├── fcli.ps1 / fcli.sh                        # Windows 与 macOS/Linux 启动脚本
├── AGENTS.md                                 # Antigravity 版协作规则与安全红线
├── flight_monitor/                           # CLI 与 MCP 入口包
├── .github/                                  # CI、打包脚本与在线演示部署工作流
├── docs/                                     # 图标、截图、在线演示页、示例文件与完整规范
├── .agents/skills/flight-monitor/            # 核心脚本、机场/行李/签证静态库与测试套件
└── gemini-app/                               # 独立隔离的 Gemini App 适用版目录
```

*（运行时产生的 `monitors/` 与 `exports/` 已加入 `.gitignore`，所有个人查询、账本和截图仅保存在本地。）*

</details>
