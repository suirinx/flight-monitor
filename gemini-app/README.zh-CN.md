<div align="center">

<img src="./docs/assets/flight-monitor-logo.svg" alt="AI 机票比价助手 · Gemini App 版" width="80" height="80" />

# AI 机票比价助手 · Gemini App 版

专为 **Gemini App** 准备的机票比价与核价工具——配合本机 Chrome 核清真实票价、托运行李、转机与签证。

[![下载 Gemini App 专用包](https://img.shields.io/badge/%E4%B8%8B%E8%BD%BD%20Gemini%20App%20%E4%B8%93%E7%94%A8%E5%8C%85-.zip%20%E7%BA%A6%20430KB-1d4ed8?style=flat-square)](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-gemini-app.zip)
[![Antigravity 版主页](https://img.shields.io/badge/Antigravity%20%E7%89%88-%E5%89%8D%E5%BE%80%E4%B8%BB%E9%A1%B5-0f766e?style=flat-square)](../README.zh-CN.md)
[![MIT 许可](https://img.shields.io/badge/%E8%AE%B8%E5%8F%AF-MIT-10b981?style=flat-square)](./LICENSE)
[![只查不订 · 本地优先](https://img.shields.io/badge/%E9%9A%90%E7%A7%81-%E5%8F%AA%E6%9F%A5%E4%B8%8D%E8%AE%A2%20%C2%B7%20%E6%9C%AC%E5%9C%B0%E4%BC%98%E5%85%88-0f172a?style=flat-square)](./PRIVACY.md)

**[下载专用包](#下载与使用) · [在线体验](https://suirinx.github.io/flight-monitor/?lang=zh) · [更新记录](./CHANGELOG.md) · [返回主页](../README.zh-CN.md) · [English](./README.md)**

<img src="../docs/images/zh/html-dashboard.webp" alt="AI 机票比价助手离线看板" width="100%" />

</div>

## 这个版本适合谁？

> 本版本专门面向 **Gemini App** 用户，与仓库根目录的 **[Google Antigravity 适用版](../README.zh-CN.md)** 完全独立分开。

核心查票、行李估算、签证提醒和离线比价网页体验与主版本完全一致，只针对 Gemini App 的使用方式做了专门适配：

- **配合本机独立 Chrome 窗口核价**：不用安装额外浏览器插件，查票前按提示打开一个独立的 Chrome 窗口（不会碰你平时开着的网页和个人账号），即可自动去 Google Flights 和 Trip.com 核实实时票价，并对靠前的方案在付款前一步截图留底。
- **自动揪出“弃程/甩尾票”**：遇到要求中途下机、不能托运行李的特殊低价票，会自动标上醒目的红色提示、移出“含托运行李”榜单，也可以在网页里一键隐藏。
- **严卡出发时间与更稳的直达链接**：设定了“某天晚上几点后再飞”等时间要求后，全流程都不会混进早班机；Google Flights 链接也做了防出错优化，点开更顺畅。

## 那张标价最低的机票，最后真的最划算吗？

搜索列表里看着最便宜的机票，点进去加上托运行李可能立刻翻倍，或者走到付款前才发现早就涨价，甚至在中转机场悄悄卡一道过境签。**AI 机票比价助手**会替你把整片区域的机票扫一遍，用真实浏览器点到付款前核对最终价格，再结合你手里的护照和签证，把行李加价与转机坑提前标明白。

> 本工具仅用于查价、核对和整理，**绝不代订、不索要护照号或银行卡、不付款，也不绕过验证码**；所有查票记录和历史价格只留在你自己的电脑里。

### 一次查票你会拿到什么

<table>
  <tr>
    <td align="center" width="50%"><img src="../docs/images/zh/hero-workflow.webp" alt="零门槛对话与整片区域并发扫价" /><br /><sub>像聊天一样提需求，整片区域一次扫完</sub></td>
    <td align="center" width="50%"><img src="../docs/images/zh/excel-top-picks.webp" alt="多币种 Excel 总表与历史走势图" /><br /><sub>多币种 Excel、托运与签证提醒、价格走势图</sub></td>
  </tr>
</table>

- **离线比价网页**（[在线体验 ↗](https://suirinx.github.io/flight-monitor/?lang=zh) · [本地样例](./docs/examples/sample-flight-deals-zh.html)）：单个文件断网也能打开。左边按榜单、日期、中转次数、是否含托运或隐藏甩尾票筛选，右边看飞行与候机时间轴、同班多平台比价、签证和行李提醒，还能一键打开 Google Flights / Trip.com 自己复核，或把 3 套方案并排对比。
- **多表 Excel 总账**（[示例 `.xlsx`](./docs/examples/sample-flight-deals-zh.xlsx)）：首页「精选方案速览」支持多币种显示，附逐段明细、完整保留的「全量检索底表」，以及连续追踪 2 轮以上自动生成的价格走势折线图。
- **手机航班日历与降价提醒**：自动导出带准确机场时区、起飞前 24 小时与 3 小时值机提醒的 `.ics` 日历；开启长期盯价时，也支持飞书、Telegram、Discord 或 Bark 接收脱敏提醒。

## 下载与使用

提前准备好 **Python 3.11+**、**[uv](https://docs.astral.sh/uv/)** 和电脑上的 **Chrome 浏览器**（仅需 3 个轻量依赖；如需自动压缩截图，可额外安装 `ffmpeg`）：

1. **下载并解压**：点击下载 **[`flight-monitor-gemini-app.zip`](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-gemini-app.zip)** *（约 430 KB，只含 Gemini App 版必需文件）*，解压到本地文件夹。
2. **初始化并自检**：在解压后的 `flight-monitor-gemini-app/` 文件夹里运行一次：
   ```bash
   cd flight-monitor-gemini-app
   uv sync

   .\fcli.ps1 doctor       # Windows PowerShell
   ./fcli.sh doctor        # macOS / Linux / Git Bash
   ```
3. **打开一个独立的 Chrome 核价窗口**（只用于本次查票，不影响你平时的网页和账号）：
   ```powershell
   # Windows PowerShell
   & "C:\Program Files\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --user-data-dir="$env:TEMP\flight-monitor-chrome-cdp"

   # 检查是否连通
   .\fcli.ps1 verify-cdp --probe-only
   ```
4. **开始对话查票**：在 **Gemini App** 中打开 `flight-monitor-gemini-app/` 文件夹，直接说一句：**“我想去旅游，帮我找最低价机票”**。

*（如果你使用的是 **Google Antigravity**，请改用 **[Antigravity 专用包](https://github.com/suirinx/flight-monitor/releases/latest/download/flight-monitor-antigravity.zip)** 或前往[主项目页](../README.zh-CN.md)。）*

## 买票之前

助手会交叉核对多个平台的价格、合并同一架飞机的重复报价、提醒低得不合理的“疑似过期低价”，并把靠前的方案核实到付款前页面、保存截图留底。

机票余票和价格随时可能波动。助手会严格停在填写姓名、证件号和付款之前——最后请点开给出的航司官网或平台直达链接，自行核对退改签与行李规则后完成购票。如果网站弹出验证码或要求登录，助手会如实停下并说明缺口，绝不强行绕过；上游接口变动检查也只做汇报，未经你同意不会自动改代码。

## 开源与隐私

项目采用 [MIT 许可](./LICENSE)。查看[隐私说明](./PRIVACY.md)、[安全政策](./SECURITY.md)、[更新记录](./CHANGELOG.md)、[完整执行规范（Gemini App 版）](./docs/机票比价监控规则_GeminiApp版_v1.0.md)，或[参与贡献](./CONTRIBUTING.md)。

<details>
<summary>开发者与进阶用法（CLI 命令、测试套件与目录结构）</summary>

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

# 只读检查上游接口是否有变动
.\fcli.ps1 watch-upstream --check-github

# 长期 SQLite 盯价与降价推送
.\fcli.ps1 init <task_key> --config config.yaml
.\fcli.ps1 gate <task_key>
.\fcli.ps1 fx <task_key> --run-id <run_id> --live
.\fcli.ps1 ingest <task_key> --run-id <run_id> --input quotes.json --export-excel --export-html --export-ics --render-brief --lang zh --display-currency CNY
.\fcli.ps1 buy-advice <task_key> --lang zh
.\fcli.ps1 notify <task_key> --provider feishu --webhook-url <https_url> --dry-run

# 本机 Chrome CDP 双源核价 + 可选 L3 终核截图与 WebP 压缩
.\fcli.ps1 verify-cdp --plan quotes.json --output extra.json --evidence-dir exports/evidence --verify-l3 --max-l3 6 --compress-evidence

# 运行 Gemini App 版单元测试
uv run python -B -X utf8 -m unittest discover -s .agents/skills/flight-monitor/tests -p "test_*.py" -v
```

```text
gemini-app/                                   # Gemini App 适用版（独立目录）
├── README.md / README.zh-CN.md               # 中英文说明
├── CHANGELOG.md                              # 更新记录
├── PRIVACY.md / SECURITY.md / CONTRIBUTING.md / LICENSE
├── pyproject.toml / uv.lock                  # 依赖配置（仅 3 个运行依赖）
├── fcli.ps1 / fcli.sh                        # Windows 与 macOS/Linux 启动脚本
├── AGENTS.md                                 # Gemini App 版协作规则与安全红线
├── flight_monitor/                           # CLI 与 MCP 入口包
├── docs/                                     # 图标、截图、本地样例与完整规范
└── .agents/skills/flight-monitor/            # 核心脚本、本机 Chrome 核价模块、静态库与测试套件
```

*（运行时产生的 `monitors/` 与 `exports/` 已加入 `.gitignore`，个人查询、账本和截图永远只留在本地。）*

</details>
