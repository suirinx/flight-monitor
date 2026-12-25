# 更新记录 · What’s new

## [1.0.0] · 2026-12-25

- **双工具独立精简发行包（零多余文件）**：正式面向不同 AI Agent 推出严格隔离的独立 Release 压缩包——**Google Antigravity 适用版**（`flight-monitor-antigravity.zip`，约 380 KB）与 **Gemini App 适用版**（`flight-monitor-gemini-app.zip`，约 415 KB），各包仅含对应工具必需的运行文件、静态库与规则，一键下载解压即用，无需 `git clone` 全仓库。
- **零 API Key 全区域双向并发引擎**：单次并发扫完最多 39 座欧洲枢纽（内置多区域池与 405 座机场），支持 Kiwi 无状态会话复用与纯传输层瞬断单次退避重试（对 403/429/CAPTCHA 严格 0 重试）、双向异地开口程、Smart DIY3 三段自动拼接，以及可选的上海周边 8 城（含 1 小时高铁圈）门户扩展。
- **真实浏览器双源交叉认证与 L3 付款前实核**：支持混合模式（默认）、纯浏览器直查与双模式对照三路径；内置 Google Flights 短窗逐日预编码 `tfs=` 直链与 300 卡片近饿死补漏、Trip.com 核心枢纽保底 + 单干线接驳上限 + 会话解耦防风控、跨航司代码共享物理同机去重、异常幽灵缓存价自动预警，以及航司官网 L3 穿插冷却与付款前截图留证（严格只查不订、不绕过 CAPTCHA）。
- **54 家航司托运估算与 40+ 护照 / 199 国签证细则**：前置估算裸票 `+20kg` 托运加价，结合用户真实护照与已有签证自动标出 `ESTA`、`UK ETA`、伦敦跨机场换场、自转入境与双申根中转风险。
- **零依赖离线分栏 HTML 比价工作台、多表 Excel 与 `.ics` 日历**：严格离线 CSP、零外部 CDN 的主从分栏交互看板（出发日最低价横条、主榜 TOP10 / 零待核过境签 TOP5 / 含托运 TOP5 / 分机场最优 TOP10 / 全部检索五榜切换、多维筛选与排序、3 方案并排对比、深青登机牌时间轴、价格走势弹窗与移动端抽屉），同步产出带 11 表 SQLite 归档与自动走势图的双语多币种 Excel、标准 `.ics` 航班日历、`BUY_NOW`/`BOOK_SOON`/`WATCH_WAIT` 购票时机建议及本地 stdio MCP 服务。
- **独立隔离的 Gemini App 适用版（`gemini-app/`）**：内置零依赖本机 Chrome CDP 核验器（`cdp_verifier.py` / `verify-cdp`，严格回环连接）、`evidence_compressor.py`、`--depart-after` 三层早班拦截、`--gf-currency auto` 回退、甩尾/弃程票审计剥离与离线双栏 Fare Viewer v2。
- **Initial Unified Public Release `v1.0.0` (EN)**: Ships strictly isolated, zero-bloat standalone Release `.zip` bundles for **Google Antigravity** (`flight-monitor-antigravity.zip`) and **Gemini App** (`flight-monitor-gemini-app.zip`), backed by the zero-API-key 39-hub bidirectional search engine (stateless Kiwi reuse & transport-only retry), Smart DIY3 open-jaw stitcher, 8-hub opt-in HSR/air gateways, real-browser Google Flights & Trip.com cross-verification with pre-payment L3 proof, codeshare dedup & outlier detection, 54-airline baggage estimates, 40+ passport & 199-country visa rules, 11-table SQLite ledger with buy-timing advice, zero-CDN split-pane offline HTML workbench, bilingual multi-currency Excel & `.ics` exports, local stdio MCP server, and 80 cross-platform CI test suites (38 Antigravity + 42 Gemini App).
