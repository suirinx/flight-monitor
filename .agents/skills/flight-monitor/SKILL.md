---
name: flight-monitor
description: >-
  仅用于本工作区（flight-monitor）的机票比价单次查询、多源定时监控、
  确定性汇率与 11 表 SQLite（含全量检索底表）/ 多表可读 Excel 总账、199 国签证打标、L3 预订页核价（含 CAPTCHA 熔断）以及成交后单向导出至 travel。
---

# Flight Monitor — 机票比价监控工作流（v1.1 · Antigravity 适用版）

> **适用工具**：本根目录为 **Google Antigravity 适用版**（Antigravity 内置 `browser` 子代理 / `webview_browser`）。如用 **Gemini App**，请切至 [`gemini-app/`](../../../gemini-app/README.zh-CN.md)。详细参数与浏览器防漏细则见 [详细参考手册](references/workflow-reference.md) ｜ [中文规范](../../../docs/机票比价监控规则_Antigravity版_v1.0.md) ｜ [English Guide](../../../docs/workflow-spec.en.md)。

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
   - ⑦ **查票模式（`search_mode`，不回复默认 ① `hybrid` 规则 B）**：① `hybrid`（零 Key 39 城海选 + Chrome 双源核价 + L3）｜ ② `browser_only`（纯浏览器 Explore 15–25 城 + Top 8–10 枢纽 + L3）｜ ③ `dual_compare`（A+B 连续执行并合并总账对照）。
2. 识别模式：`QUERY`/`MONITOR`/`UPDATE`/`PAUSE`/`RESUME`/`STOP`。优先级：**用户当前要求 > `config.yaml` > v1.0 默认**；禁将“左右/晚上”擅改硬边界。默认 `visa_policy: ANNOTATE_ONLY`，仅明确要求时启 `HARD_FILTER`。
3. `QUERY` 走无痕 `fcli query`（内存 SQLite，零 `monitors/` 残留）；`MONITOR` 先 `fcli status` 查重，再 `fcli init <task_key> --config <cfg.yaml>`；变更走 `update --set ... --reason ...`/`pause`/`resume`/`stop`。

### Stage 1 · 门控与汇率快照（全代码）
1. `fcli gate <task_key>`（`--manual`/`--dry-run`/`--slot-minutes N`）：`STOPPED` 仅 `first_stop_notice: true` 时提醒停用 Sidecar；`NOT_ACTIVE`/`PAUSED`/`COOLDOWN_SKIP`/`SKIP_FAR_SLOT`（`D>90` 非 08:00）静默退出；`RUN` 返回幂等 `run_id`、`D` 及 `45/30/25` 天提醒档。
2. `fcli fx <task_key> --run-id <run_id> --live`：按 **中国货币网 → ECB XML → 中行牌价** 拉取统一汇率，原样存 `evidence/<run_id>/fx/`。

### Stage 2 · 浏览器探活、三模式执行与 L3 终核
1. **Stage 2.0 前置探活门禁（强制）**：启动完整查票前先跑 1 路 `browser` 子代理验活——内置隔离 `webview_browser` 直接验活并经 `BROWSER_HOST_FACTS` 校验；外部 Chrome DevTools MCP 先 `list_pages` 等待用户点击“Allow”确认连通。
2. 监控任务跑 `fcli plan-coverage <task_key>` 冻结 `SMART`/`FULL` 覆盖单元。
3. **按 `search_mode` 执行海选/计划**：
   - **`hybrid`（默认）**：`fcli search --from <ORIG> --to <DEST> --depart <DATE> [--depart-end <DATE>] [--return <DATE>] [--return-end <DATE>] [--per-day|--no-per-day] [--open-jaw] [--include-roundtrip] [--smart-diy3] [--expand-gateways] [--checked-bags 0] [--depart-after <ISO> --depart-tz <IANA>] [--arrive-before <ISO> --arrive-tz <IANA>] [--gf-currency auto] [--max-concurrency N] [--providers fast] --output <search.json>`（完整参数见 [参考手册 §1](references/workflow-reference.md#1-核心-cli-参数与能力速查)）。弹性日期可用 `fcli calendar` 或 `--check-flex`。
   - **`browser_only`**：`fcli search --search-mode browser_only ...` 零 API 生成 Explore 双地图 + Top 8–10 枢纽执行计划。
   - **`dual_compare`**：`fcli search --search-mode dual_compare ...` 连续完成 A+B 排查并在最终总账填写 `mode_comparison`。
4. **短波次浏览器双源交叉认证 + `wave_audit` 缺口门禁 + L3 终核**（详规与 5 条硬门禁必读 [参考手册 §2](references/workflow-reference.md#2-浏览器双源核价与-l3-终核防漏细则)）：
   - 仅用 Antigravity `browser` 子代理（并发 `≤2` 错峰启动，禁无头 `agent-browser` 跑三家聚合站），仅操作自身 `new_page` `pageId` 白名单；单页超时 >30s 快跳，禁对 `busy`/报错页截屏。
   - **短波次重置上下文 + 立即落盘（防 511K 上下文隐性漏票）**：按 **GF 2–3 批**、**Trip.com 1–2 微波次（3–6 城）**、**L3 1–2 条**切分短波次，每波使用全新 `browser` 子代理对话上下文；**同一机场完整多日窗口原子不拆**、每城/每日保留前 N 条不同航班结构候选（不擅自只留表面第 1 名）、跨波透传当前合规 `V_best`。因 `browser` 子代理无工作区写盘/shell 权限，每波必须返回原始结构化 JSON + `wave_audit` 审计块，**由主代理立即 `write_file` 落盘为 `wave_<N>.json`**，并先查缺口（饿死机场 / 黑马线索 / 未查计划单元）再决定是否插入补漏波；**严禁用换波重置绕过 `BLOCKED_BY_CAPTCHA`**。
   - 严格落实：Google Flights `tfs=` 直链（≤4 机场/批 + 300 卡近饿死 ≤10 卡补查、禁 `/travel/clk/f`）；Trip.com 筛选全复位 + ≤4 天全点 + 成人标准价（禁 `Student/Youth`）+ 核心枢纽保底与单干线接驳 ≤3 + >24 次 L1/L2 与 L3 会话解耦；多日窗口 Valid-vs-Valid 分支定界回退。
   - **L3 独立超小波次终核**：TOP3、跨源离群价（≥35% 且 ≥¥1,500）与全部分票按 **`航司官网（主代理跟踪跨波同航司 ≥8–10s 冷却与域名穿插，国内站强登切国际站 POS）→ Kiwi 原生短链 → 全新/冷却 Trip.com`** 进入付款前页确认含税总价与行李（非直挂标 `baggage_recheck_required: true`），每波仅核 **1–2 条**，复用单页并即关弹出结算页；每条完成后立即校验 `BROWSER_HOST_FACTS` 截图非空并拷贝至 `evidence/<run_id>/`，全量落盘后运行 `fcli compress-evidence <run_dir> --in-place`（旧轮清理用 `--keep-latest N`），方可标 `BOOKING_CHECKED`。收尾按白名单关页并按精确 ID 清子代理（禁 `kill_all`）。
5. **CAPTCHA 熔断与静态资产**：遇反爬/登录墙严禁绕过，记 `BLOCKED_BY_CAPTCHA` 并靠其余源完成；内置 `airports.min.json`（405 机场）、`airline_baggage_fees.min.json`（54 航司托运估算）、`cn_passport_visa_policy.json`（199 国）与 `multi_passport_visa_policy.min.json`（40+ 护照）。禁 FlightFinder/Skypicker；静态起价与缓存仅作 `INDICATIVE`，禁入榜。

### Stage 3 · 合并、单进程落库、Excel / 离线 HTML / ICS 与简报
1. **单次查询 / 多波次确定性合并与缺口门禁 / 快照重排**：
   - `fcli merge-quotes --base <search.json> --extra <wave_01.json> --extra <wave_02.json> ... --evidence-dir <ev_dir> --align-schedule-from-base --require-wave-audit --strict-wave-gate --output <payload.json>`（若返回退出码 `2` / `WARN_WAVE_AUDIT_GAPS`，须先按 `wave_audit_summary.blocking_gaps` 跑补漏波并重新合账，严禁带未闭环阻断缺口出榜）
   - `fcli query --config <cfg.yaml> --input <payload.json> --export-excel-dir exports --export-html-dir exports --export-ics-dir exports [--lang zh|en] [--display-currency CNY]`
   - 临时排除中转国/机场直接 `fcli rerank --config <cfg.yaml> --input <payload.json> --exclude-countries <CC> --exclude-airports <IATA> ...`（3 秒重排，免重搜）。
2. **监控单进程快路径**：`fcli ingest <task_key> --run-id <run_id> --input <payload.json> --export-excel --export-html --export-ics --render-brief [--lang zh|en] [--display-currency CNY] [--plan-json <search.json>] [--partial-retry] [--keep-latest N]`（单进程完成校验、汇率、签证、主榜 TOP10 + 双专题 TOP5、SQLite 11 表、`buy-advice`、双语 `.xlsx`、统一 `flight-monitor-workbench-v1.1` 离线交互 HTML 工作台、`.ics` 日历与简报；独立命令仍保留）。
3. 可选同步/通知：`record-sync --status SYNCED`；命中提醒档或目标价调 `fcli notify <task_key> --provider generic|telegram|feishu|discord|bark [--dry-run]`。
4. 输出第 10 节简报，附 `.xlsx`/`.html` 链接与 `[File Preview](sidecar://file-preview/viewer/?auto_open=false)`。

### Stage 4 · Sidecar、上游漂移监控与 `travel` 单向桥接
1. **定时监控**：试跑通过后调 `fcli sidecar-template <task_key>` 写入 `sidecar.json`（默认 **`DISABLED`**，展示 `<automation-card>` 由用户亲自 Enable 后只读核验）。
2. **上游只读检查（双触发 + 确认门禁）**：查票前仅用户明确要求时跑 `fcli watch-upstream --check-github`；查票中顺带捕获 `upstream_drift_alerts` 或页面改版须主动告知并询问；**未经用户明确确认严禁改代码或覆盖基线**。
3. **衔接 `travel` 与日历**：成交后 `fcli export-for-travel <task_key> --itinerary-id <id>` 单向输出脱敏 `flights[]` JSON（禁改 `../travel`）；`fcli export-ics <task_key>` 导出含 24h/3h 提醒的 `.ics` 日历。
