# 更新记录 · What’s new

## [1.3.0] · 2026-12-25

- **多 Agent 独立隔离架构与双专用精简 Release 包**：新增独立隔离的 **Gemini App 适用版**（[`gemini-app/`](./gemini-app/README.zh-CN.md)，含零依赖本机 Chrome CDP 核验器 `cdp_verifier.py` / `verify-cdp`、`evidence_compressor.py`、`--depart-after` 三层早班拦截、`--gf-currency auto` 回退、甩尾/弃程票审计剥离与 `flight-monitor-fare-viewer-v2`）。
- **按工具独立分发（零多余文件）**：每次发布自动构建并自检两份精简独立压缩包——`flight-monitor-antigravity.zip`（约 380 KB，仅含 Antigravity 必需运行文件）与 `flight-monitor-gemini-app.zip`（约 415 KB，仅含 Gemini App 必需运行文件），自动剔除另一 Agent 版本、CI、测试与营销图，用户一键下载解压即用，无需 `git clone` 全仓库。
- **用户视角首页与双套 CI 守护**：中英文 README 顶部与快速开始全面改为一键直链下载；GitHub Actions CI 同步校验两套版本全部 80 组测试（Antigravity 38 组 + Gemini App 42 组）与双压缩包构建自检。
- **Multi-Agent Isolation & Separate Standalone Release Bundles (EN)**: Adds the isolated **Gemini App Edition** (`gemini-app/`, with zero-dependency local Chrome CDP `verify-cdp`, Hidden-City throwaway-ticket audit, `--depart-after` 3-layer guard & Fare Viewer v2) and ships two clean, zero-bloat Release zip packages (`flight-monitor-antigravity.zip` & `flight-monitor-gemini-app.zip`) so users download only the files for their exact AI tool.

## [1.2.3] · 2026-12-25

- **离线 HTML 看板升级为分栏比价工作台（Rev 26）**：左侧航班列表 + 右侧深青登机牌详情（点阵地图航线、飞行/中转占比条、纵向航程时间轴、行李/签证/抵达余量元数据），新增出发日最低价横条、「全部检索」底表榜单、多条件筛选与排序（含 `预估含托运` / `抵达余量`）、最多 3 方案并排对比、价格走势弹窗与手机端底部抽屉；继续保持严格离线 CSP、零外部 CDN 与 `--lang en` 零中文字符。
- **全量检索底表解析与时刻修复**：正确解析 `EVAL|*` 行程明细（`【...】` 前缀、`→`、`航程`、`↳` 中转）、跨年月份滚动与 3 段以上航程；抵达截止余量按所属航段计算，超过截止时间明确显示「超截止」。
- **仓库首页、信任文档与在线演示焕新**：新增矢量品牌图标、`PRIVACY.md`、`SECURITY.md`、`CONTRIBUTING.md` 与 `CHANGELOG.md`，重构中英文 README 与 GitHub Pages 在线演示页，并同步刷新中英样例 HTML 与展示截图。
- **Split-pane offline HTML flight workbench & storefront refresh (EN)**: Upgrades the zero-CDN offline HTML report to a master-detail workbench (departure-date price strip, 5 boards incl. All Searched, rich filters & Est. +20kg Bag / Cutoff Buffer sorting, boarding-pass inspector with flight/layover bar & timeline, 3-way compare, trend modal, and mobile bottom sheet), fixes `EVAL|*` archive schedule parsing, cross-year rollovers, and per-leg cutoff buffers, and refreshes the README storefront, brand SVG, trust docs (`PRIVACY.md` / `SECURITY.md` / `CONTRIBUTING.md`), live GitHub Pages demo, and sample files.

## [1.2.2] · 2026-12-23

- **更快的 Kiwi 无状态海选（TLS 握手近乎减半）**：入口探测一次 `initialize` 确认无状态模式后自动跳过 237+ 路重复握手，仅在偶遇 `400`/`404` 时回退重初始化一次，并在结果中透明标注 `kiwi_session_mode`（`shared` / `stateless` / `per_call`）。
- **纯传输层瞬断单次重试（严格 0 重试 403/429）**：对 `SSLEOFError`、`WinError 10054` 连接重置、读超时与 `IncompleteRead` 等纯网络瞬断增加最多 1 次 2.5 秒退避重试，同时严格保证对 HTTP `401`/`403`/`429`、证书校验失败及任何 CAPTCHA/WAF 拦截 0 重试；批量海选新增不污染 `stdout` 的轻量 `stderr` 进度输出。
- **最长/跨洲干线精准识别（正反向对称）**：Trip.com 单干线非核心接驳上限（`≤3` 城）升级为识别整程飞行时长最长的跨洲主干航段，防止多段联程因短途接驳航班号不同而挤占多元欧洲枢纽名额。
- **航司官网 L3 防 WAF 穿插冷却与国内登录墙切国际站**：多航司官网核价穿插不同域名且同航司保持 `≥8–10` 秒冷却避开 Akamai WAF；遇国内站强制登录时严禁绕过，直接切至游客可访国际站并如实披露结算币种。
- **Faster stateless Kiwi sweeps & safer retries (EN)**: Cuts nearly half of TLS handshakes on stateless Kiwi MCP sweeps, adds a bounded single retry for pure transport drops (strictly 0 retries on `401`/`403`/`429`/CAPTCHA/cert errors), upgrades Trip.com trunk diversity capping to the longest intercontinental leg in both directions, and codifies Airline-Direct L3 anti-WAF cooldown & guest Global POS fallback.

## [1.2.1] · 2026-12-23

- **核心枢纽保底 + Trip.com L1/L2 与 L3 会话解耦**：大区 Trip.com 核价保底 16 座欧洲核心枢纽（`EUROPE_CORE`），限制共享单条跨洲主干的非核心廉航接驳上限；高量 L1/L2 扫价与 L3 结账解耦，优先航司官网与 Kiwi 原生短链以减少滑块风控。
- **上海周边 8 城门户（含 1 小时高铁圈）**：可选 `--expand-gateways` 扩展至 `HKG / ICN / XMN / CAN / PEK / PKX / HGH / NKG`，支持高铁参考估算、高铁 vs 航空比价择优与 `[高铁]`/`[HSR]` 标牌。
- **短日期窗 Google Flights 逐日预编码直链**：`2–4` 天单程与短往返预生成全日期直链（直达展开态 `Cheapest`），升级 `merge-quotes` 门户去重合并与覆盖预警，并统一内置与外接浏览器驱动口径。
- **Core-hub floor, L3 decoupling & 8-hub HSR gateways (EN)**: Protects all 16 `EUROPE_CORE` hubs during Trip.com sweeps, decouples high-volume L1/L2 searches from L3 checkout, expands Shanghai opt-in gateways to 8 hubs including 1-hour HSR rail options, and pre-encodes all-date Google Flights URLs for short multi-day windows.

## [1.2.0] · 2026-12-22

- **双向 39 城大区对称查票与「分机场最优速览 TOP10」**：正向与反向大区查票全面对称，新增独立分机场榜单，一眼看清不同出发/落地城市的最低可买方案。
- **零遗漏浏览器核价防护**：新增 Google Flights 300 卡片近饿死补漏、直达展开态 `Cheapest` 参数，以及 Trip.com 裸票前全筛选复位、短窗逐日实点和仅采成人标准舱规则。
- **Bidirectional 39-hub sweeps & Best-by-Airport TOP10 (EN)**: Symmetric outbound/inbound regional search, a dedicated city-by-city top-10 board, Google Flights 300-card starvation re-query guards, and Trip.com filter-reset & adult-fare safeguards.

## [1.1.0] · 2026-12-22

- **全量检索底表、三模式查票与代码共享去重**：新增 11 表 SQLite 归档（永不截断的全量检索底表）、混合/纯浏览器/双模式对照三路径、跨航司代码共享物理同机去重与离群幽灵缓存价预警。
- **Full Search Archive, 3 search modes & codeshare dedup (EN)**: 11-table SQLite ledger with complete archive sheet, Hybrid / Browser-Only / Dual-Compare modes, physical codeshare deduplication, and single-source outlier warnings.

## [1.0.0] · 2026-12-21

- **首个正式版本发布**：零 API Key 多源并发引擎、Smart DIY3 三段拼接、54 家航司托运加价估算、全球 40+ 护照与中国 199 国签证库、SQLite 购票时机建议、零依赖离线交互 HTML 看板、双语多币种自动核验 Excel、标准 `.ics` 航班日历与零依赖本地 MCP 服务。
- **Initial release (EN)**: Zero-API-key concurrent engine, Smart DIY3 stitcher, 54-airline baggage estimator, 40+ passport & 199-country visa engine, SQLite buy-timing advisor, zero-CDN offline HTML dashboard, verified bilingual Excel, `.ics` calendar export, and local stdio MCP server.
