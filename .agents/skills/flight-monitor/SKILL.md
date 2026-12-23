---
name: flight-monitor
description: >-
  仅用于本工作区（flight-monitor）的机票比价单次查询、多源定时监控、
  确定性汇率与 11 表 SQLite（含全量检索底表）/ 多表可读 Excel 总账、199 国签证打标、L3 预订页核价（含 CAPTCHA 熔断）以及成交后单向导出至 travel。
---

# Flight Monitor — 机票比价监控工作流（v1.0）

适用于通用 AI Agent（本流程以 Antigravity 为参考示例），仅生效于本工作区（`flight-monitor`）。规范详见 [中文执行规范](../../../docs/机票比价监控规则_Antigravity版_v1.0.md) ｜ [English Guide](../../../docs/workflow-spec.en.md)。

快速入口（Windows PowerShell 5.1 用 `.\fcli.ps1`，macOS/Linux 用 `./fcli.sh`，均直调本地 `.venv` `-B -X utf8`，零 `uv` 锁开销且不生 `__pycache__`，缺 `.venv` 自动回退 `uv run`；另提供零依赖本地 MCP Server `scripts/mcp_server.py`）：
```powershell
function fcli { .\fcli.ps1 @args }
```

## 5 阶段执行闭环

### Stage 0 · 引导式反问、护照/签证建档与分流
1. **用户零门槛主动反问（核心入口）**：只要用户表达出行/查票/旅游想法（哪怕只说“我想去旅游”），**立即跳过已提及项，用一轮清晰的编号反问收齐所需信息**（未回复的选填项自动走默认值）：
   - ① **查一次还是长期监控**（默认单次查价）；
   - ② **出发地与目的地**（可写城市/机场/大区，如“上海 → 欧洲任意”，是否接受异地开口程；**以及是否愿意额外把出发/抵达端扩展到周边洲际与高铁门户如 `HKG/ICN/XMN/CAN/PEK/PKX/HGH/NKG` 做高铁/廉航衔接——选填，不回复默认关闭**）；
   - ③ **出发/返程日期窗口（含年份）与最晚抵达限制**；
   - ④ **所持护照国家/地区 + 目前已有有效签证**（用于精准打标过境/自转/入境签提醒，如“中国内地护照，已有申根签；或美国/香港/双护照”，写入 `user_visas: {passport, held, unsupported}`，**绝不索要护照号或任何个人证件号**）；
   - ⑤ **是否需要计算托运行李额** + 中转/人数/预算偏好（**不回复默认不需要托运行李额**，`baggage: NONE` 极限背包客裸票 `TICKET_TOTAL` 最低价优先；默认 1 成人经济舱、接受灵活中转，同时在 Excel/HTML 提供可选“预估含 20kg 托运”参考与“零待核过境签最优”/“含托运行李最优”双专题榜）；
   - ⑥ **是否需要先只读检查 Kiwi / Ryanair / Wizz Air 等上游接口是否有更新**（**选填，不回复默认不检查，直接开查**；若正常查票过程中顺带发现了接口/页面变化，也会主动告知您并询问是否需要更新适配；无论何种情况发现变更均须经您明确确认后才改代码）；
   - ⑦ **查票模式选择（`search_mode`，不回复默认选 ① 混合模式/规则 B）**：
     - **① 混合模式（规则 B · `hybrid` · 默认）**：零 Key 39 城全区海选（3 次全欧雷达置顶 + 优先探明返程 + 动态前 16 城往返 + 精确多日日期窗）+ Chrome 浏览器双源交叉认证 + TOP 方案 L3 终核；
     - **② 纯浏览器直查兜底（规则 A · `browser_only`）**：不走零 Key 聚合接口，全程真实 Chrome 直查 Google Flights（Explore 往返+单程双图扫 15–25 城 + 深钻 Top 8–10 枢纽）+ Trip.com（重点压价前 6–8 城）+ 航司官网 + L3 终核（适合核验真实性或第二独立路径，约 12–18 分钟）；
     - **③ 双模式对照互相检验（A+B · `dual_compare`）**：连续稳态执行（不强等 20 分钟），合并输出 1 份总账并在简报/Excel/HTML 专设「规则 A vs 规则 B 差异与交叉验真对照」。
2. 识别模式：`QUERY`/`MONITOR`/`UPDATE`/`PAUSE`/`RESUME`/`STOP`。优先级：**用户当前要求 > 本航线 `config.yaml` > v1.0 默认**；禁将“左右”“晚上”擅改硬边界。默认 `visa_policy: ANNOTATE_ONLY`（保低价附简短签证提示），仅明确要求时设 `HARD_FILTER`。
3. `QUERY` 走无痕 `fcli query --config <tmp.yaml> --input <quotes.json>`（内存 SQLite，零 `monitors/` 与 `sidecar.json` 残留）；`MONITOR` 先 `fcli status` 查重，再 `fcli init <task_key> --config <cfg.yaml>`。
4. 生命周期走 `fcli update --set ... --reason ...` / `pause` / `resume` / `stop`（自动记 `task_config_history` 并重算 `conditions_key`）。

### Stage 1 · 门控与汇率快照（全代码）
1. `fcli gate <task_key>`（`--manual`/`--dry-run`/`--slot-minutes N`）：`STOPPED` 仅 `first_stop_notice: true` 时提醒停用 Sidecar；`NOT_ACTIVE`/`PAUSED`/`COOLDOWN_SKIP`/`SKIP_FAR_SLOT`（`D>90` 且非 08:00）静默退出不建 `run_id`；`RUN` 返回幂等 `run_id`、`D` 及 `45/30/25` 天提醒档。
2. `fcli fx <task_key> --run-id <run_id> --live`：按 **中国货币网 → ECB XML（Windows 自动 Schannel TLS 回退）→ 中行牌价** 拉统一汇率，原样存 `evidence/<run_id>/fx/`。

### Stage 2 · 浏览器前置探活门禁、三模式执行（混合 B / 纯浏览器 A / 双模式 A+B）与 L3 终核
1. **Stage 2.0 浏览器前置探活门禁（强制，三模式均须执行）**：在开始完整查票前，先启动 1 路 `browser` 子代理完成连通探活——**若使用内置隔离 `webview_browser`（默认），直接验活页面加载即可（无远程调试弹窗，截图自动落盘于 `browser_evidence/<subagent_id>/final_step_<N>.png` 并经 `BROWSER_HOST_FACTS` 核验）；若使用外部 Chrome DevTools MCP，则调用 `list_pages` 探活，遇 Chrome 等待“允许远程调试（Allow）”立即暂停提示用户点击“允许”，确认连通后再启动全流程**，避免跳过 Google Flights 与 Trip.com。
2. `fcli plan-coverage <task_key>` 冻结 `SMART`（`ceil(剩余缺口/剩余轮数)`，支持 `destination_airports`/`REGION`）或 `FULL` 单元。
3. **按选定 `search_mode` 分流**：
   - **`hybrid`（规则 B · 默认）**：先跑 `fcli search --from <ORIG[,ORIG2]|REGION> --to <DEST[,DEST2]|REGION> --depart <DATE> [--depart-end <DATE>] [--return <DATE>] [--return-end <DATE>] [--per-day|--no-per-day] [--open-jaw] [--include-roundtrip] [--max-roundtrip-hubs 16|all] [--smart-diy3] [--expand-gateways|--expand-origin-gateways|--expand-dest-gateways] [--checked-bags 0] [--arrive-before <ISO> --arrive-tz <IANA>] [--max-concurrency 6] [--providers fast] [--search-mode hybrid]`。引擎 `EUROPE` 默认覆盖 **39 城**，**正/反向大区单程均双向对称支持** 3 次全区雷达置顶、同城都市圈合并（`PVG+SHA`→`Shanghai`）、动态前 16 城往返及双向周边洲际与 1h 高铁门户扩展（上海 `PVG/SHA` 覆盖 `HKG/ICN/XMN/CAN/PEK/PKX/HGH/NKG` 8 城，`HGH/NKG` 跳过无效航空接驳走确定性高铁参考、`PEK/PKX` 高铁与航空择优并校验 `arr_cutoff_utc` + 高铁 + 缓冲），多日日期窗口**默认开启 `--per-day`**，内置跨洲 LCC 剪枝、自适应令牌桶节流与 403/429 共享熔断器，输出无截断 `raw_search_records` 与 `browser_verification_plan`（含 `google_flights_batches` ≤4 机场分批及 `2–4` 天短窗 `google_flights_urls_by_date`、`trip_com_interleaved_schedule` 核心枢纽保底 + 单干线接驳上限 ≤3 交替波次、Trip.com L1/L2 与 L3 会话解耦规则及 Branch-and-Bound 多日回退规则）。弹性日期可跑 `fcli calendar` 或 `--check-flex`。
   - **`browser_only`（规则 A · 纯浏览器兜底）**：运行 `fcli search --search-mode browser_only ...` 零网络秒出规则 A 执行清单（不调任何聚合 API）：由 `≤2` 路真实 Chrome 先加载 **Google Flights Explore 往返+去程单程双地图（2 页扫 15–25 城）**，合并地图低价前 4–5 城与区域核心门户（或用户显式指定的全部城市）深钻 **Top 8–10 个枢纽**，Trip.com 重点交叉压价前 6–8 城，最后 TOP 方案进 L3 终核（约 12–18 分钟）。
   - **`dual_compare`（A+B 双模式对照）**：运行 `fcli search --search-mode dual_compare ...` 同时输出 `browser_verification_plan` 与 `browser_only_plan`，由 `≤2` 路真实 Chrome 连续完成纯浏览器独立排查 + 规则 B 双源交叉认证 + L3 验真（不强等 20 分钟），最终在同一份 `payload.json` 中合并报价并填写 `mode_comparison` 对比摘要。
4. **浏览器慢速稳查 Google Flights + Trip.com + 航司官网（双源交叉认证 + 幽灵价狙击 + L3 终核）**：**零 Key 秒查仅作广域初筛；亚洲/中国出发绝不可仅凭 Kiwi 单源结案！**
   - **多日窗口零漏查铁律（Valid-vs-Valid 分支定界回退 · 三模式强制）**：浏览器打开多日窗口的目标航线时，先在单页读取 Google Flights Date Grid 或 Trip.com 顶部 7 天价格条中**窗口内每一天的表面起价 `H(day)`**，按 `H(day)` 由低到高依次点入并按全部硬约束（最晚抵达红线、避开签证/中转、可接受时长）核出当前最优**合规实价 `V_best`**；**只要窗口内还有任意未点开日期满足 `H(other) < V_best`，必须强制切去逐日核查**（严禁在标价最低日因超截止/签证不合而合规票偏贵时直接漏查前后两天！），直到所有未查窗口日期表面起价均 `≥ V_best` 才安全停止。**Trip.com 零遗漏与筛选全清空硬约束**：① **筛选全复位**：每次切换目的地或日期读取裸票最低价前，必须先核验/取消勾选 **`Nonstop`（仅直飞）与 `Checked baggage`（含托运）**（Trip.com 既会在会话存储跨页持久化 `Checked baggage`，也会在部分航线如 `FRA` 自动预勾 `Nonstop` 隐藏低价中转），读完裸票价后再勾选 `Checked baggage` 读含托运价并随即取消复位；② **短窗口（≤4 天）强制逐日点开**：因实盘验证 Trip.com 7 日条即使显示数字也常存在高出实价 ¥480–¥1,400 的过期缓存，**窗口 ≤4 天时一律逐日点开窗口内全部日期并下滚主列表确认本机场最低价**；更长窗口遇 `View`（无标价日）或置顶跨机场卡片（如 `dcity=bgy` 置顶 `MXP`、`acity=stn/ltn` 置顶 `LHR/LGW`）同样严禁凭顶条跳日；③ **成人标准价防学生价污染**：Trip.com 卡片尾栏与左侧 `Checked baggage` 栏偶见受限 `Student / Youth` 青年特惠低价，L1/L2/L3 读价与选票一律以**成人标准舱（Standard Adult）**为准，严禁混入限人群价。
   - **广度核查、核心枢纽保底、时间交替防风控与 L1/L2–L3 解耦铁律（核心）**：**不缩减 Google Flights 与 Trip.com 覆盖城市数**，尤其对最低价核心枢纽尽量全面校验；① **Google Flights 直达 `tfs=`+`&tfu=EgoIABABGAAgAigB`、短窗逐日直链、多机场分批与 300 卡片近饿死补漏**：直接打开 `google_flights_batches[].google_flights_url`（短多日窗口 `2–4` 天单程或 `≤9` 组合往返同步预编码 `google_flights_urls_by_date`，避开空白首页 `sgsync` 重置并一步直达已展开态 `Cheapest` 消除 ~4 秒渲染延迟；查直飞基准线可就地切 `Best`），每批严格 **≤4 个机场** + **用城市实体名**（防 `>4` 机场或逗号双机场触发 `"Oops"`）；因 Google Flights `Cheapest` 展开列表全局硬上限为 **300 张卡片**，读取每批结果时必须按机场统计返回卡片数，**一旦总卡片触及 ≥295（300 顶格）且批内任一机场返回 ≤10 张卡片（含 0 卡全饿死与 1–10 卡近饿死），必须将该机场单独或两两补查一次**（杜绝 `BGY/ORY/LIS/STN/VCE` 等静默漏价）；② **核心枢纽保底 + 单干线接驳上限 + 交替波次控风控**：`trip_com_interleaved_schedule` 对欧洲大区强制保底 16 个 `EUROPE_CORE` 核心洲际枢纽（其他 ≥16 城大区保底前 12 核心枢纽），且共享同一跨洲干线的非核心接驳机场限 **≤3 个**；Trip.com（每波 3–4 城）与 Google Flights 批次**时间交替穿插查询**，避免单一站点短时连续大批量请求触风控；③ **L1/L2 轻量化 + Trip.com L1/L2 与 L3 会话解耦**：日常多城比价只停留在搜索结果/票档抽屉层读取实时价与托运口径，**严禁每城硬点进入结账页**；**同一会话在 Trip.com 连续执行 >24 次 L1/L2 搜索后，严禁立刻点 `Select/Book` 进 L3 结账（极易触发反爬滑块）**，L3 终核严格按 **`航司官网直查 → Kiwi 原生短链 → 全新或冷却后的 Trip.com 会话`** 顺位执行；④ **禁用 Google Flights `/travel/clk/f` 外链跳转**。
   - **双源交叉认证 + 代码共享物理去重 + 两级离群预警**：TOP5 入围方案每段力争获得 **≥2 独立源**交叉核价；引擎自动按物理航段对齐并去重跨航司代码共享（如 `FM870` ≈ `MU8640` 合并占 1 席并自动挂接同程 L3），打标 `✓双源认证(...)` / `⚠仅单源(...)`；对单源较他源低 **≥35% 且差价 ≥¥1,500** 的报价分两级提醒——未 L3 标 **`⚠疑似幽灵缓存价(...)`**，已 L3 未跳价仍存在极端价差改标 **`⚠极端跨源低价(L3未跳价·请留意航司实时验舱风险)`**。
   - **隔离、错峰防冲突与低内存红线（仅本项目生效）**：仅用 Antigravity `browser` 子代理（禁无头 `agent-browser` 跑 Google Flights/Trip.com/Kiwi）；上限 `≤2` 并发；**两路 `browser` 子代理必须错峰启动（或一路先走 Trip.com、另一路先走 Google Flights），避免同时冷启同一域名触发连接重置**；不碰用户标签页，仅用自身 `new_page` `pageId` 白名单；**严禁对处于 `busy` 加载态或网络报错（`net::ERR_*` / 空白 / 403）的页面调用 `take_screenshot`，单页加载超时 >30 秒直接重载或换页快跳，避免白等 3 分钟**；
   - **L3 终核（会话解耦 + 单页复用 + 弹窗即关 + 非直挂行李上报 + WebP 压缩）**：暂列 TOP3、幽灵价预警项、零过境/含托运代表及全部分票由 `browser` 子代理进真实预订页（优先 **航司官网 → Kiwi 原生短链 → 全新/冷却后的 Trip.com 会话**，选所需行李，**停在填证件/付款前**）。若预订页明示某中转站需提取重挂行李（如 `Collect & re-check baggage`），在 JSON 对应航段/票据标注 `baggage_recheck_required: true`，签证引擎自动升级为 `⚠中转行李非直挂·若托运需核实过境/入境签(...)`。**L3 前先关中间搜索标签页；单 worker 串行 L3 仅复用 1 个 `pageId`；Trip.com 等平台点击 `Book` 新弹出的结算标签页，每完成 1 项 L3 截图后必须立即关闭该弹出页再切下一项（控内存防滞留）**。无参调用 `take_screenshot(fullPage=true)`，主 Agent 拷贝至 `evidence/<run_id>/` 时**同时兼容内置 `webview_browser` 自动落盘路径（`browser_evidence/<subagent_id>/final_step_<N>.png`，以 `BROWSER_HOST_FACTS` 核验）、`.system_generated/steps/<N>/media_0.png` 与外部 Chrome DevTools MCP 返回的系统 `Temp\chrome-devtools-mcp-*\screenshot.png` 绝对路径，并在拷贝前校验源文件存在且非空**（未落盘截图严禁虚标 `BOOKING_CHECKED`），随后跑 `fcli compress-evidence monitors/<task_key>/evidence/<run_id> --in-place` 压 WebP 省磁盘 ≥70%（清旧轮对父目录 `evidence/` 用 `--keep-latest N`），方可标 `BOOKING_CHECKED`。
   - **收尾清理**：查票与截图落盘后按 `pageId` 白名单关自身新开标签页，按精确 ID 清对应 `browser` 子代理（禁 `kill_all`）。
5. **CAPTCHA 熔断、54 家航司托运加价参考与全球 40+ 多护照 / 199 国签证库**：遇 Turnstile/reCAPTCHA/PerimeterX/滑块/登录墙**严禁破解或绕过**，记 `BLOCKED_BY_CAPTCHA`，靠其余源完成（简报附受阻源前轮只读参考，不入本轮榜）。内置紧凑静态资产 `airports.min.json`（405 机场）、`airline_baggage_fees.min.json`（54 航司 1×20–23kg 托运加价参考，仅作可选参考不改裸票 `TICKET_TOTAL`）、`cn_passport_visa_policy.json`（199 国，2026-12 校准，默认封闭）及 `multi_passport_visa_policy.min.json`（11 组配置覆盖 40+ 国际护照免签/ETA/电子签规则，未收录护照仍默认封闭）结合 `user_visas` 按机场码去重打标一切非免签途经国；仅显式 `HARD_FILTER` 剔除（已核免签须标 `visa_status: "OK"`，签证剔除项不计入航班/报价数，标「如果有签证可备选」）。禁 FlightFinder/Skypicker/静态起价。

### Stage 3 · 单进程落库、榜单、双语 Excel / 交互 HTML 看板、购票建议与通知
1. 整理 JSON（多票附 `segment_indices`，单票标 `checked_baggage_included`，易变说明放 `note`，可选附 `price_insights` / `calendar_points`）：
   - **监控（单进程快路径，省冷启动）**：`fcli ingest <task_key> --run-id <run_id> --input <payload.json> --export-excel --export-html --export-ics --render-brief [--lang zh|en] [--display-currency CNY|USD|EUR...]`（可选 `--partial-retry`、`--keep-latest N`），一次完成 IANA/UTC 与机场池校验、`Decimal` 换算、多护照/199 国签证打标、54 航司托运参考估算、`TICKET_TOTAL`/`EXECUTABLE_TOTAL`、去重与 L3 关联、**主榜 `TOP10` + 双专题 `TOP5`**、环比/交集/汇率拆解/7d·30d·百分位、±3 天错峰省钱提示、**SQLite 购票时机建议（`BUY_NOW`/`BOOK_SOON`/`WATCH_WAIT`）**、SQLite 11 表原子入库（含 `search_archive` 全量检索底表，内部固定 `CNY`）、**`--lang en|zh` 与 `--display-currency` 多币种可读 `.xlsx`（含 `全量检索底表` 自动筛选归档及 2+ 轮历史价格走势折线图）、零依赖单文件离线交互 HTML 看板与标准 RFC 5545 日历 `.ics`** 流式回读校验与第 10 节简报渲染（独立 `export-excel`/`export-html`/`export-ics`/`render-brief`/`buy-advice` 仍保留）。
   - **单次查询与快捷合并/重排**：浏览器子代理可直接输出极简 JSON 报价（每条仅填 `itinerary_id`、`purchase_structure`、`flights` 或 `dep_iata/arr_iata/dep_date/airline`、及 `tickets[{seller,seller_type,verification_tier,currency,price_orig,baggage_summary,checked_baggage_included,booking_url,evidence_path}]`），由 `fcli merge-quotes --base <search.json> --extra <browser.json> --evidence-dir <ev_dir> --align-schedule-from-base [--keep-base-timestamp] --output <payload.json>` 确定性合并多源报价（严格仅在底表精确航班号匹配或唯一候选时自动补全时刻、遇歧义绝不瞎猜并写 `alignment_warnings`；内置只做安全归一化与预警的兼容层：自动将扁平 `legs` 转标准 `legs[].segments[]`、将 `CHECKOUT_SCREENSHOT` 映射为 `BOOKING_CHECKED`、规范化 `FRU→BSZ`/`TSE→NQZ`、容错回填 `baggage_note→baggage_summary`，若 `purchase_structure == "SINGLE"` 却传入 `≥2` 条 `tickets` 立即输出 `schema_warnings` 防误加总且不静默删票，若去重后 `coverage` 存在 `planned != 0/1` 聚合行自动报 `NON_UNIT_PLANNED` 预警，按 `(gateway, direction)` 择优去重合并 `nearby_gateway_summary`，有 `--extra` 时自动刷新 `run_utc` 为成稿 UTC（可 `--keep-base-timestamp` 保留原值），并校验截图与字段完整性），再运行 `fcli query --config <cfg.yaml> --input <payload.json> [--exclude-countries DZ --exclude-airports ALG] --export-excel-dir exports --export-html-dir exports --export-ics-dir exports [--lang zh|en] [--display-currency CNY]`；若后续临时排除中转国/机场，直接运行 `fcli rerank --config <cfg.yaml> --input <payload.json> --exclude-countries <CC> --exclude-airports <IATA> ...`（自动启 `EXCLUDE_ONLY` 3 秒重排，免重新拉网，零 `monitors/` 残留）。简报与 Excel 自动展示合并后的同机代码共享别名与周边门户组合参考（最多 8 城含 `[高铁]`/`[HSR]` 标识）。
2. 若启用 `gsheets`/`gmail` 或可选 Webhook：追加绑定 `sheet_id` 回读后调 `record-sync --status SYNCED`；命中 `45/30/25` 天或目标价发邮件或 `fcli notify <task_key> --provider generic|telegram|feishu|discord|bark [--dry-run]`。
3. 输出第 10 节简报（24h 进度、购票时机建议、受阻源前轮参考、签证提示），末尾附 `.xlsx`/`.html` 链接与 `[File Preview](sidecar://file-preview/viewer/?auto_open=false)`。

### Stage 4 · Sidecar、上游接口漂移监控与 `travel` 单向桥接
1. **定时监控**：试跑通过后调 `fcli sidecar-template <task_key>` 写入 `<configDir>/sidecars/flight-monitor-<task_key>/sidecar.json`（默认 **`DISABLED`**，展示 `<automation-card>` 由用户亲自 Enable 后用只读 `GetSidecars`/`GetSidecarLogs` 核实）。
2. **上游接口只读检查与查票中主动提醒（双触发 + 确认门禁）**：① **查票前**：每次重新发起任务前由 Agent 在引导反问中主动询问，**用户不回复则默认跳过不检查**，仅用户明确要求时执行 `fcli watch-upstream --check-github`；② **查票中顺带发现**：若正常查票期间自动捕获 `upstream_drift_alerts`（如 Wizz Air API 版本升级、Kiwi MCP 参数/Schema 报错、Ryanair 端点/字段变更）或浏览器发现目标站页面改版，**必须主动告知用户具体变化并询问是否要更新适配**；③ **确认红线**：无论何种方式发现变动，**仅发摘要等待用户明确确认，绝不擅自改代码或覆盖基线**（可选 `upstream-sidecar-template` 同样默认 `DISABLED`）。
3. **衔接 `travel`**：成交后 `fcli export-for-travel <task_key> --itinerary-id <id>`（支持 TOP10/双专题 TOP5 及未入榜合格报价），输出脱敏且合 `../travel/templates/trip.schema.json` 的 `flights[]` JSON 单向交接，禁改 `travel` 文件；同时可用 `fcli export-ics <task_key>` 导出含 24h/3h 值机提醒的标准 `.ics` 航班日历。
