---
name: flight-monitor
description: >-
  仅用于本工作区（flight-monitor）的机票比价单次查询、多源定时监控、
  确定性汇率与 11 表 SQLite（含全量检索底表）/ 多表可读 Excel 总账、199 国签证打标、L3 预订页核价（含 CAPTCHA 熔断）以及成交后单向导出至 travel。
---

# Flight Monitor — 机票比价监控工作流（v1.2.2 · Gemini App 适用版）

> **适用工具**：本工作区为 **Gemini App 适用版**（默认通过零依赖本机 Chrome CDP `verify-cdp` 完成双源核价、L3 终核与甩尾票审计）。详细参数、`verify-cdp` 与浏览器防漏细则见 [详细参考手册](references/workflow-reference.md) ｜ [中文规范](../../../docs/机票比价监控规则_GeminiApp版_v1.0.md) ｜ [English Guide](../../../docs/workflow-spec.en.md)。

快速入口（Windows 用 `.\fcli.ps1`，macOS/Linux 用 `./fcli.sh`，均直调 `.venv -B -X utf8` 零 `__pycache__`；另附本地 MCP `scripts/mcp_server.py`）：
```powershell
function fcli { .\fcli.ps1 @args }
```

## 5 阶段执行闭环

### Stage 0 · 零门槛引导反问、护照/签证建档与分流
1. **一轮精炼 7 项编号反问**（跳过用户已答项，未回复选填项自动走默认）：
   - ① **单次查价还是长期监控**（默认单次查价）；
   - ② **出发地与目的地**（城市/机场/大区、是否接受开口程；**是否扩展周边洲际与高铁门户如 `HKG/ICN/XMN/CAN/PEK/PKX/HGH/NKG`——不回复默认关闭**）；
   - ③ **出发/返程日期窗口（含年份）与最早出发/最晚抵达限制**；
   - ④ **所持护照国家/地区 + 已有有效签证**（写 `user_visas: {passport, held, unsupported}`，**绝不索要护照号**）；
   - ⑤ **是否需要计算托运行李额** + 中转/人数/预算偏好（**不回复默认不需要托运行李**，`baggage: NONE` 裸票 `TICKET_TOTAL` 最低价优先，含托运可切 `EXECUTABLE_TOTAL`，默认 1 成人经济舱）；
   - ⑥ **是否先只读检查 Kiwi/Ryanair/Wizz Air 上游接口更新**（**不回复默认跳过**；查票中顺带捕获变更会主动告知并待确认后才改代码）；
   - ⑦ **查票模式（`search_mode`，不回复默认 ① `hybrid` 规则 B）**：① `hybrid`（零 Key 39 城海选 + Chrome CDP 双源核价 + L3）｜ ② `browser_only`（纯浏览器 Explore 15–25 城 + Top 8–10 枢纽 + L3）｜ ③ `dual_compare`（A+B 连续执行并合并总账对照）。
2. 识别模式：`QUERY`/`MONITOR`/`UPDATE`/`PAUSE`/`RESUME`/`STOP`。优先级：**用户当前要求 > `config.yaml` > v1.0 默认**；禁将“左右/晚上”擅改硬边界。默认 `visa_policy: ANNOTATE_ONLY`，仅明确要求时启 `HARD_FILTER`。
3. `QUERY` 走无痕 `fcli query`（内存 SQLite，零 `monitors/` 残留）；`MONITOR` 先 `fcli status` 查重，再 `fcli init <task_key> --config <cfg.yaml>`；变更走 `update --set ... --reason ...`/`pause`/`resume`/`stop`。

### Stage 1 · 门控与汇率快照（全代码）
1. `fcli gate <task_key>`（`--manual`/`--dry-run`/`--slot-minutes N`）：`STOPPED` 仅 `first_stop_notice: true` 时提醒停用 Sidecar；`NOT_ACTIVE`/`PAUSED`/`COOLDOWN_SKIP`/`SKIP_FAR_SLOT`（`D>90` 非 08:00）静默退出；`RUN` 返回幂等 `run_id`、`D` 及 `45/30/25` 天提醒档。
2. `fcli fx <task_key> --run-id <run_id> --live`：按 **中国货币网 → ECB XML → 中行牌价** 拉取统一汇率，原样存 `evidence/<run_id>/fx/`。

### Stage 2 · 本机 Chrome CDP 确认、三模式执行与 L3 甩尾审计
1. **Stage 2.0 前置确认门禁（强制）**：启动完整查票前，**默认先提示用户在本机启动独立调试端口 Chrome**（`chrome.exe --remote-debugging-port=9222 --user-data-dir="$env:TEMP\flight-monitor-chrome-cdp"`），待用户确认后再开查并跑 `fcli verify-cdp`；若回退至浏览器子代理则**强制固定走外接真 Chrome（`chrome_devtools` MCP，不回退慢速 `webview_browser`）**，先以同主模型子代理（`Model: "inherit"`）调 `list_pages` 等待用户允许（未开远程调试则硬暂停等待用户开启），连通后全任务仅做 1 次约 30s DOM 选择器实测探针锁定 `dom_recipe.json` 供全波单脚本批跑复用。
2. 监控任务跑 `fcli plan-coverage <task_key>` 冻结 `SMART`/`FULL` 覆盖单元。
3. **按 `search_mode` 执行海选/计划**：
   - **`hybrid`（默认）**：`fcli search --from <ORIG> --to <DEST> --depart <DATE> [--depart-end <DATE>] [--return <DATE>] [--return-end <DATE>] [--per-day|--no-per-day] [--open-jaw] [--include-roundtrip] [--smart-diy3] [--expand-gateways] [--checked-bags 0] [--depart-after <ISO> --depart-tz <IANA>] [--arrive-before <ISO> --arrive-tz <IANA>] [--gf-currency auto] [--max-concurrency N] [--providers fast] --output <search.json>`（去程同城合并默认关闭，支持 `--merge-city-outbound|--no-merge-city-outbound`；完整参数见 [参考手册 §1](references/workflow-reference.md#1-核心-cli-参数与能力速查)）。
   - **`browser_only`**：`fcli search --search-mode browser_only ...` 零 API 生成 Explore 双地图 + Top 8–10 枢纽执行计划。
   - **`dual_compare`**：`fcli search --search-mode dual_compare ...` 连续完成 A+B 排查并在最终总账填写 `mode_comparison`。
4. **本地 Chrome CDP 双源核价（先 GF 三档分编，后精准 Trip.com）+ L3 甩尾票审计**（详规必读 [参考手册 §2](references/workflow-reference.md#2-浏览器双源核价甩尾票审计与-l3-终核细则)）：
   - 推荐命令：`fcli verify-cdp --plan <search.json> --output <extra.json> --evidence-dir <ev_dir> [--verify-l3 --max-l3 6] [--compress-evidence] [--launch-chrome] [--probe-only]`（仅连回环 `127.0.0.1`/`[::1]`、**先全量跑完 GF 三档分编批次与 300 卡近饿死补漏，再按实测低价动态执行后置精准 Trip.com〔≤20 城 / ≤70 次视图，自动剔除非显式次级纯廉航〕**、非验证码瞬时超时自动退避重试 1 次〔15–30s，仍失败记 `TIMEOUT_RETRY_EXHAUSTED`〕、Trip.com 自动清筛选并剔除 `Student/Youth` 与置顶卡、自动审计 >45%/¥1,500 离群与 Kiwi 甩尾票并传播至关联拼接票）。
   - 手动/浏览器子代理回退核价（**固定外接真 Chrome `chrome_devtools` MCP + `Model: "inherit"` + Stage 2.0 30s 锁盘 `dom_recipe.json` + 单脚本批跑 + `<22 KB` 精简返回**，不回退慢速 `webview_browser`）：GF 按三档分编（Tier 2 含 `EDI/OTP/OPO/NAP/BEG/SAW`、Tier 3 含 `LTN/STN/BGY/ORY/SOF/...`；**全量 300 卡计数零打折** + 仅对四类必展开候选点开航班号；单机场 0 卡真实无航班补查标 `"no_flights_confirmed": true`）完成后运行 `fcli plan-trip-shortlist --base <search.json> --extra wave_*_gf.json --output trip_plan.json` 生成后置 Trip.com 计划（建议先轻度预热一次 `https://www.trip.com/flights/` 首页且零绕过 CAPTCHA）；同守并发 `≤2`、不碰用户页、L1/L2 与 L3 会话解耦（>24 次）、L3 顺位（**航司官网〔只认成人标准经济舱，剔除 55+ 老年团等受限价〕→ Kiwi 原生短链 → 全新 `isolatedContext`/冷却 Trip.com**）、Valid-vs-Valid 分支定界与非直挂标 `baggage_recheck_required: true`，并按**短波次重置子代理上下文**（多日窗 GF ≤2 批 / 后置 Trip.com 3–4 城 / L3 1–2 条，**`wave_audit` 置顶为首键**、`dynamic_leads` 仅放机器单元键、单城多日窗原子不拆、每波原始 JSON 立即落盘 `wave_01_gf.json` / `wave_01_trip.json` / `wave_01_l3.json`、禁换波绕过真 CAPTCHA）再经 `merge-quotes --base <search.json> --extra wave_*.json --evidence-dir <ev_dir> --align-schedule-from-base --require-wave-audit --strict-wave-gate --output <payload.json>` 校验零阻断缺口（`TRIP_BUDGET_EXCEEDED`、`TIMEOUT_RETRY_LIMIT_EXCEEDED` 与跨波 `CAPTCHA` 检查为非阻断 `hygiene_warnings` / 披露提示，AI 运行时仍严格遵守 CAPTCHA 零绕过红线）；收尾按精确 ID 清理子代理（禁 `kill_all`）。
   - 截图校验非空落盘 `evidence/<run_id>/`（外接 Chrome DevTools 调 `take_screenshot` 勿传工作区外 `filePath`）后执行 `fcli compress-evidence <run_dir> --in-place`（旧轮清理用 `--keep-latest N`），方可标 `BOOKING_CHECKED`（秒查仅标 `DISCOVERED`）。
5. **CAPTCHA 熔断与静态资产**：遇真 CAPTCHA/反爬挑战严禁破解、点击、等待消解或绕过，立即记 `BLOCKED_BY_CAPTCHA` 并靠其余源完成；内置 `airports.min.json`（405 机场）、`airline_baggage_fees.min.json`（54 航司托运估算）、`cn_passport_visa_policy.json`（199 国）与 `multi_passport_visa_policy.min.json`（40+ 护照）。禁 FlightFinder/Skypicker；静态起价与缓存仅作 `INDICATIVE`，禁入榜。

### Stage 3 · 合并、单进程落库、Excel / 离线 HTML / ICS 与简报
1. **单次查询 / 跨源合并 / 快照重排**：
   - `fcli merge-quotes --base <search.json> --extra <extra.json> [--extra wave_*.json] --evidence-dir <ev_dir> --align-schedule-from-base [--require-wave-audit --strict-wave-gate] --output <payload.json>`（使用短波次浏览器子代理回退时必开 `--require-wave-audit --strict-wave-gate`，遇阻断缺口退出码 `2` 须先补漏再出榜）
   - `fcli query --config <cfg.yaml> --input <payload.json> --export-excel-dir exports --export-html-dir exports --export-ics-dir exports [--lang zh|en] [--display-currency CNY]`（统一 `flight-monitor-workbench-v1.1` 离线双栏 HTML 工作台为每次查价**默认必出产物**）。
   - 临时排除中转国/机场直接 `fcli rerank --config <cfg.yaml> --input <payload.json> --exclude-countries <CC> --exclude-airports <IATA> ...`。
2. **监控单进程快路径**：`fcli ingest <task_key> --run-id <run_id> --input <payload.json> --export-excel --export-html --export-ics --render-brief [--lang zh|en] [--display-currency CNY] [--plan-json <search.json>] [--partial-retry] [--keep-latest N]`（单进程完成校验、汇率、签证、主榜 TOP10 + 双专题 TOP5、SQLite 11 表、`buy-advice`、双语 `.xlsx`、统一 `flight-monitor-workbench-v1.1` 离线 HTML、`.ics` 日历与简报；独立命令仍保留）。
3. 可选同步/通知：`record-sync --status SYNCED`；命中提醒档或目标价调 `fcli notify <task_key> --provider generic|telegram|feishu|discord|bark [--dry-run]`。
4. 输出第 10 节简报，附 `.xlsx`/`.html` 链接与 `[File Preview](sidecar://file-preview/viewer/?auto_open=false)`。

### Stage 4 · Sidecar、上游漂移监控与 `travel` 单向桥接
1. **定时监控**：试跑通过后调 `fcli sidecar-template <task_key>` 写入 `sidecar.json`（默认 **`DISABLED`**，展示 `<automation-card>` 由用户亲自 Enable 后只读核验）。
2. **上游只读检查（双触发 + 确认门禁）**：查票前仅用户明确要求时跑 `fcli watch-upstream --check-github`；查票中顺带捕获 `upstream_drift_alerts` 或页面改版须主动告知并询问；**未经用户明确确认严禁改代码或覆盖基线**。
3. **衔接 `travel` 与日历**：成交后 `fcli export-for-travel <task_key> --itinerary-id <id>` 单向输出脱敏 `flights[]` JSON（禁改 `../travel`）；`fcli export-ics <task_key>` 导出含 24h/3h 提醒的 `.ics` 日历。
