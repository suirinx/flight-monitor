# 更新记录 · What’s new (Gemini App Edition)

## [1.1.0] · 2026-12-25

- **升级双版本统一离线交互 HTML 比价工作台（`flight-monitor-workbench-v1.1`）**：在完整保留原 Fare Viewer v2 全部特性（同班多平台报价对比、`暂不推荐/超标` 淘汰方案与负余量透视、红色 `甩尾禁托运` 徽章与一键隐藏开关、「浏览器双源待核直链面板」及无币种兜底直链）的基础上，正式补齐此前仅 Antigravity 版独有的 **「全部检索」全量底表（`search_archive`）、交互式历史价格走势 SVG 折线图弹窗、航段飞行/中转时间占比条、顶部抵达红线与按余量排序、桌面端高对比度风格及移动端抽屉体验**，双版本字节级共享同一套零依赖离线 HTML 引擎。
- **核验诚实度与多时区边界加固**：主卡片 L3/直出标签严格仅反映主报价本身（同班他源 L3/直出仅在右侧分平台报价区展示）；修复 `cmd_query` 合成往返/早班窗口时的多时区 `LOCAL` 与独立 `start_tz`/`end_tz` 校验，避免误杀欧洲晚班返程；`--plan-json` 兼容 UTF-8 BOM 并支持 Rule A 纯浏览器计划直链。
- **独立复审归零与 42 组全量测试通过**：通过两轮独立代码复审零遗留放行，同步刷新 Gemini App 独立精简包（`flight-monitor-gemini-app.zip`）与双语样例至 `v1.1.0`。
- **Gemini App Edition `v1.1.0` (EN)**: Upgrades the offline HTML dashboard to the unified byte-identical `flight-monitor-workbench-v1.1` — keeping all Fare Viewer v2 strengths (multi-seller same-flight quotes, Held/Excluded transparency, Hidden-City badges & toggle, Browser Cross-Check Direct Links with currency-free GF fallbacks) while adding **All Searched** (`search_archive`), interactive SVG price-trend modal, flight/layover ratio bars, hero arrival cutoff + buffer sorting, strict lead-offer verification honesty, and multi-timezone `cmd_query` `start_tz`/`end_tz` hardening across 42 passing test suites.

## [1.0.0] · 2026-12-25

- **Gemini App 适用版正式发布（独立精简包 `flight-monitor-gemini-app.zip`）**：与 Antigravity 版本严格隔离，开箱即用，不含无关工具目录、CI 或测试冗余文件。
- **零依赖本机 Chrome CDP 核验器（`cdp_verifier.py` / `verify-cdp`）与截图压缩模块（`evidence_compressor.py`）**：纯 Python 标准库直连本机回环调试 Chrome（`127.0.0.1` / `[::1]` 自动回退，零 Playwright/Selenium），隔离标签页完成 Google Flights & Trip.com 卡片级双源核价与 L3 付款前截图存证，遇 CAPTCHA 或登录墙立即熔断。
- **甩尾/弃程票（Hidden-City）强制审计**：自动识别单源离群低价（较他源低 `>45%` 且差价 `≥¥1,500`）与 Kiwi/L3 甩尾票（`hidden_city: true`），强制剥离免费托运资格以防污染「含托运行李 TOP5」，并在 HTML 看板打标红色 `甩尾禁托运` 与一键隐藏筛选开关。
- **最早出发时刻三层拦截（`--depart-after`）与 Google Flights 币种防 `"Oops"` 自动回退（`--gf-currency auto`）**：在 `search`、`verify-cdp`、`merge-quotes` 三层同步拦截早班机并自动提供无 `&curr=` 的 `url_fallback` 兜底直链。
- **零 API Key 全区域海选、54 航司托运估算与 40+ 护照 / 199 国签证库**：支持 39 城双向大区并发、Kiwi 无状态复用与纯传输层瞬断单次重试、Smart DIY3 三段拼装、8 城周边高铁/洲际门户扩展与跨航司代码共享物理同机去重。
- **离线双栏 Fare Viewer v2（`flight-monitor-fare-viewer-v2`）、多表 Excel 与 `.ics` 日历**：严格离线 CSP 单文件看板，含出发日丝带、四榜单、3 方案并排对比、登机牌时间轴与「浏览器双源待核直链面板」，配套 11 表 SQLite 账本、购票时机建议、本地 stdio MCP 服务与 42 组全量单元测试。
- **Gemini App Edition `v1.0.0` (EN)**: First unified standalone release for Gemini App (`flight-monitor-gemini-app.zip`), bundling the zero-dependency loopback Chrome CDP verifier (`cdp_verifier.py` / `verify-cdp`), `evidence_compressor.py`, Hidden-City throwaway-ticket audit & baggage stripping, 3-layer `--depart-after` filter, `--gf-currency auto` + `url_fallback`, zero-API-key 39-hub bidirectional engine, 54-airline baggage & 199-country multi-passport visa databases, 11-table SQLite ledger, bilingual Excel/ICS exporters, offline Fare Viewer v2, and 42 passing test suites.
