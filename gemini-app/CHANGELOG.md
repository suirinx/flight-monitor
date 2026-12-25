# 更新记录 · What’s new (Gemini App Edition)

## [Gemini App Edition · Audited v3] · 2026-12-25

- **零依赖本机 Chrome CDP 核验器（`cdp_verifier.py` / `verify-cdp`）与截图压缩模块（`evidence_compressor.py`）**：纯标准库直连本机回环调试 Chrome（`127.0.0.1` / `[::1]` 自动回退），隔离标签页完成 Google Flights & Trip.com 双源交叉核价与 L3 截图存证，遇 CAPTCHA / 登录墙自动熔断。
- **甩尾/弃程票（Hidden-City）强制审计**：自动识别跨源极端低价（`>45%` 且 `≥¥1,500`）与 Kiwi/L3 甩尾票并强制剥离免费托运资格，看板打标红色 `甩尾禁托运` 并提供一键隐藏筛选开关。
- **最早出发时刻三层拦截（`--depart-after`）与 Google Flights 防 `"Oops"` 自动回退（`--gf-currency auto`）**：在 `search`、`verify-cdp`、`merge-quotes` 三层拦截早班并自动生成无 `&curr=` 兜底直链。
- **离线双栏 Fare Viewer v2（`flight-monitor-fare-viewer-v2`）**：严格离线 CSP 单文件双栏看板，附带「浏览器双源待核直链面板」、四榜单、3 方案并排对比与 `42` 组全量单元测试。
- **Gemini App Edition highlights (EN)**: Adds zero-dependency loopback Chrome CDP verification (`cdp_verifier.py` / `verify-cdp`), shared `evidence_compressor.py`, Hidden-City throwaway-ticket auditing & baggage stripping, 3-layer `--depart-after` filtering, `--gf-currency auto` + `url_fallback`, and `flight-monitor-fare-viewer-v2` with 42 passing test suites.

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
