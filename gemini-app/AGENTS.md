# Flight Monitor 项目协作规则（v1.2.2 · Gemini App 适用版）

> **适用工具**：本独立目录（`gemini-app/`）为 **Gemini App 适用版**（默认通过零依赖本机 Chrome CDP `.\fcli.ps1 verify-cdp` 完成双源核价、L3 终核与甩尾票审计）。如使用 **Google Antigravity**，请改用仓库根目录的 Antigravity 适用版。

仅生效于本工作区（`gemini-app`）。见 [执行流程](.agents/skills/flight-monitor/SKILL.md) ｜ [详细参考手册](.agents/skills/flight-monitor/references/workflow-reference.md) ｜ [中文规范](docs/机票比价监控规则_GeminiApp版_v1.0.md) ｜ [English Guide](docs/workflow-spec.en.md)。

## 1. 安全与合规红线
- **只查不订不付款**：仅查核、落盘与汇报；严禁下单、填证件/护照/银行卡/支付密码或付款。
- **CAPTCHA 熔断（禁绕过）与瞬时超时容错**：Google Flights/Trip.com/Kiwi/Skyscanner/航司官网遇 Turnstile、reCAPTCHA、PerimeterX、滑块/点选或登录墙，**严禁破解、自动点击、等待消解或绕过**；立即记 `BLOCKED_BY_CAPTCHA` / `BLOCKED_BY_LOGIN_WALL` 写入 `disclosed_gaps`，靠其余源完成并如实披露缺口、人工直链及前轮只读参考（旧价禁入榜）。仅对非验证码的纯瞬时网络/页面超时（`TIMEOUT` / `NETWORK_RESET`）保留 **1 次退避重试（15–30s）**，仍失败记 `TIMEOUT_RETRY_EXHAUSTED` 如实披露。
- **本机 Chrome CDP 前置确认与三模式查票（仅本项目生效）**：每次启动含浏览器的查票前，**默认先提示用户在本机启动独立调试端口 Chrome**（`--remote-debugging-port=9222 --user-data-dir=...`）并待用户确认后再开查与跑 `.\fcli.ps1 verify-cdp`（仅连本机回环 `127.0.0.1`/`[::1]`）；若回退至浏览器子代理则**强制固定走外接真 Chrome（`chrome_devtools` MCP，不自动回退慢速 `webview_browser`）**——先 1 路同主模型子代理（**严格 `Model: "inherit"`，禁降级 `flash`**）调 `list_pages` 等待用户允许（未开启远程调试则硬暂停等待用户开启），连通后全任务仅做 1 次约 30s Stage 2.0 DOM 选择器探针锁定 `dom_recipe.json` 以单脚本批跑（`1 页 = 1 navigate_page + 1 聚合 evaluate_script`，GF 全量 300 卡计数 + 四类必展开准则，单波精简返回 `<22 KB` 防截断），并按短波次重置子代理上下文（多日窗 GF ≤2 批 / 后置 Trip.com 3–4 城 / L3 1–2 条，`wave_audit` 置顶为首键）+ 每波 `wave_01_gf.json` / `wave_01_trip.json` / `wave_01_l3.json` 落盘（GF 完成后以 `plan-trip-shortlist --base <search.json> --extra wave_*_gf.json` 生成后置 Trip.com 清单）与 `merge-quotes --base <search.json> --extra wave_*.json --align-schedule-from-base --require-wave-audit --strict-wave-gate --output <merged.json>` 零漏价门禁执行。支持 3 种模式（默认 **`hybrid` 规则 B**）：
  1. **`hybrid`（规则 B · 默认）**：`.\fcli.ps1 search --providers fast`（39 城 `EUROPE` + `--per-day` + `--gf-currency auto` + 可选 `--merge-city-outbound` / `--expand-gateways`〔耗时约 10–15 分钟，高铁接驳遵循国内运营时段〕/ `--depart-after`）生成 `browser_verification_plan`，再经 `.\fcli.ps1 verify-cdp`（或 `≤2` 路真实浏览器，禁无头 `agent-browser` 跑三家聚合站）**先按三档分编（超大枢纽 2 城/批、主流核心 3 城/批〔含 `EDI/OTP/OPO/NAP/BEG/SAW`〕、次级廉航独立 3 城/批〔如 `LTN/STN/BGY/ORY/SOF/...`〕）完成 Google Flights 广度核价**（单机场 0 卡真实无航班补查标 `"no_flights_confirmed": true`），再按 `plan-trip-shortlist` / `verify-cdp` 后置精准核验 Trip.com（Top-30 + `EUROPE_CORE`、自动剔除非显式次级纯廉航、硬控 ≤20 城 / ≤70 次视图；建议先轻度预热 `trip.com/flights` 首页且严守零绕过 CAPTCHA），TOP 方案按 **`航司官网（只认成人标准经济舱，剔除 55+ 老年团等受限价）→ Kiwi 原生短链 → 全新/冷却 Trip.com`** 进 L3 终核。
  2. **`browser_only`（规则 A · 纯浏览器兜底）**：`.\fcli.ps1 search --search-mode browser_only` 零 API 生成计划，真实 Chrome 跑 Explore 往返+单程双地图（15–25 城）+ 深钻 Top 8–10 枢纽 + Trip.com 6–8 城 + L3（约 12–18 分钟）。
  3. **`dual_compare`（A+B 双模式对照）**：连续执行 A+B 合并输出 1 份总账并设「规则 A vs 规则 B 对照」板块。
  > 完整 `verify-cdp` 参数与浏览器防漏细则（300 卡近饿死补漏、Trip.com 筛选复位/≤4 天全点/禁学生价/单会话 >24 次与 L3 解耦、Akamai 冷却、Valid-vs-Valid 分支定界、截图压缩安全留存）见 [详细参考手册](.agents/skills/flight-monitor/references/workflow-reference.md)。
- **浏览器隔离**：不碰用户标签页与默认配置目录；禁对 `busy`/报错页截屏，单页超时 >30s 快跳；L3 复用单页并即关弹出结算页；结束关闭自身新开页/隔离实例（若用 `browser` 子代理则按精确 ID 清理，禁 `kill_all`）。生产 `8h/24h`，测试 `≥20–30m`（`min_cooldown_minutes` 由 `gate` 拦截）。
- **上游接口漂移确认门禁**：① 查票前在反问中询问（不回复默认跳过，仅明确要求时跑 `watch-upstream --check-github`）；② 查票中自动捕获 `upstream_drift_alerts` 或页面改版须在本轮主动告知并询问是否更新适配；③ **严禁未经用户明确确认修改代码或覆盖基线**。
- **Sidecar 默认 `DISABLED`**：严禁改 `config.json` 或调 RPC 强启；须展示 `<automation-card>` 由用户亲自 Enable 后再用只读 RPC 核验。
- **隐私边界**：严禁外发本地路径树、私有凭据、PNR/票号/证件号。

## 2. 工程分权与低价/签证策略
- **确定性核心归 `.\fcli.ps1` / `./fcli.sh`（或 `flight-monitor` CLI / `flight-monitor-mcp`）**：多机场并发搜索、`verify-cdp` 卡片级核验与 L3 甩尾审计、`merge-quotes` 确定性合并、`rerank` 快照重排、`D`/90 天切频/冷却、IANA/UTC、权威汇率/`Decimal`、`conditions_key`、54 航司托运估算、全球 40+ 护照 / 199 国签证库、代码共享去重、主榜 `TOP10` + 三专题、SQLite 11 表 + `buy-advice`、双语多币种 `.xlsx`、**统一 `flight-monitor-workbench-v1.1` 离线单文件 HTML 工作台（每次查价默认必出）**、`.ics` 日历、`watch-upstream`、`notify` 与生命周期管理全归脚本，禁 LLM 心算或手拼 Excel。监控轮优先单进程 `ingest ... --export-excel --export-html --export-ics --render-brief`。
- **零门槛引导反问 + 极致低价**：用户表达出行意向即以一轮精炼 7 项编号反问收齐缺项（详见 `SKILL.md` Stage 0），未回复项走默认值（单次查价、不扩周边门户、裸票 `baggage: NONE`、`TICKET_TOTAL` 最高优先、默认 `ANNOTATE_ONLY` 签证标注、不预检上游、默认 `hybrid` 规则 B）。绝不索要护照号。
- **Agent 职责**：自然语言解析、机场池与转机/签证审查、CDP/浏览器抓取核价与简报解读。

## 3. 票源优先级、核验诚实度与甩尾票红线
- **票源定位**：Kiwi（零 Key 广域海选与开口程雷达，禁单独定案）｜Ryanair/Wizz Air（欧/地中海/中东廉航与 Smart DIY3）｜Google Flights（传统航司直出基准线与双源主力；Explore 仅扩池不缩池）｜Trip.com（亚洲/中国出发压价与免费托运主力）｜航司官网（L3 终核第一顺位）｜Skyscanner（仅人工参考直链）。
- **双源认证、L3 诚实度与甩尾/弃程票（Hidden-City）审计**：TOP5 力争 ≥2 独立源交叉认证（自动对齐代码共享并预警 ≥35%/¥1,500 跨源离群价）；TOP3、异常低价及全部分票须由 `verify-cdp --verify-l3` 或真实浏览器进预订页（停付款前）截图留证方可标 `BOOKING_CHECKED`（秒查仅标 `DISCOVERED`，无图禁虚标）。凡单源较同物理航班他源低 **>45% 且差价 ≥¥1,500** 时自动打标 `l3_hidden_city_audit_required` 触发优先 L3 核验；仅当 Kiwi API 或 L3 预订页实测检出 `Hidden-City / Throwaway ticketing` 证据后，才打标 `hidden_city: true`、强制剥离免费托运资格、看板显示红色 `甩尾禁托运` 徽章并提供一键过滤，并按实际票段归属传播至同日期同主干关联拼接票。禁 FlightFinder/Skypicker；静态起价与缓存仅作 `INDICATIVE`，禁入榜。

## 4. 单一事实源、架构边界与 `travel` 单向桥接
- 航线隔离于 `monitors/<task_key>/`：`config.yaml` + `ledger.sqlite`（规范 `CNY` 底座，唯一事实源），`exports/`（`--keep-latest` 按航线前缀隔离清理）与可选 Sheets 为派生输出。
- 共享确定性核心与 Gemini App 宿主适配边界见 [详细参考手册 §3](.agents/skills/flight-monitor/references/workflow-reference.md#3-共享核心与宿主适配边界架构约定)。
- 成交后经 `.\fcli.ps1 export-for-travel` 输出脱敏且合 `travel` `trip.schema.json` 的 `flights[]` JSON 单向交接，**严禁改写 `../travel` 代码或 `trip.json`**。
