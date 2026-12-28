# Flight Monitor 详细执行参考手册（v1.2.2 · Antigravity 适用版）

> 本文件为 [`AGENTS.md`](../../../../AGENTS.md) 与 [`SKILL.md`](../SKILL.md) 的按需展开参考：仅在需要核对完整 CLI 参数、浏览器多源核价防漏细则或架构边界时读取，避免每轮对话重复注入上下文。

## 1. 核心 CLI 参数与能力速查

- **零 Key 广域海选（`.\fcli.ps1 search`）**：
  - 默认 `--providers fast`（Kiwi / Ryanair / Wizz Air；跨洲航段自动跳过 Ryanair/Wizz Air 空跑）。
  - 区域预设：`EUROPE`（39 城含 `ORY/GVA/LTN`）、`EUROPE_CORE`（16 城速查）等；正/反向大区单程均双向对称支持 3 次全区雷达置顶、同城都市圈合并（`PVG+SHA`→`Shanghai`）、动态前 16 城往返（`--max-roundtrip-hubs 16|all`）。
  - 精确多日窗：`--depart-end` / `--return-end` **默认开启 `--per-day`**（逐日独立满配额查询，可用 `--no-per-day` 关闭）。
  - 周边洲际与 1h 高铁门户扩展：`--expand-gateways` / `--expand-origin-gateways` / `--expand-dest-gateways`（**默认关闭**；上海覆盖 `HKG/ICN/XMN/CAN/PEK/PKX/HGH/NKG` 8 城，其中 `HGH/NKG` 走确定性高铁参考、`PEK/PKX` 高铁与航空择优，受 `depart_after_utc`/`arr_cutoff_utc` + 高铁耗时 + 缓冲 + **中国高铁真实运营发车窗约束**〔长途 `rail_min ≥ 180` 为 `06:30–19:30`、短途 `< 180` 为 `06:00–22:30` `Asia/Shanghai`，停运时段标 `RAIL_OUTSIDE_OPERATING_HOURS` 而不丢弃可行航空衔接〕；开启后 39 城多日海选约需 **10–15 分钟**，关闭约 4–8 分钟）。
  - 最早出发 / 最晚抵达硬截止：传 `--depart-after <ISO> --depart-tz <IANA>` 与 `--arrive-before <ISO> --arrive-tz <IANA>`，在 `search` / `merge-quotes` / `query` 三层同步拦截并记录 `cutoff_audit`。
  - Google Flights 币种容错与 Explore 城市编码：默认 `--gf-currency auto`（省略 `&curr=` 防海外/云端 IP 触发 `"Oops"`，同步生成无 `&curr=` 的 `url_fallback`）；`build_google_explore_url()` 自动将单机场城市名（如 `Hangzhou→HGH`、`Nanjing→NKG`、`Hong Kong→HKG`）映为 3 字母 IATA 走 `tfs=`，其余未验证 MID 城市安全回退 `?q=...`，绝不静默生成无效 `type=1` Protobuf。
  - **后置精准 Trip.com 短名单规划（`.\fcli.ps1 plan-trip-shortlist`）**：在 Google Flights 全波完成后运行 `plan-trip-shortlist --base <search.json> --extra wave_*_gf.json [--max-hubs 20] [--max-views 70] [--include-hubs <IATA>] [--output trip_plan.json]`，确定性融合 Kiwi + GF 实测低价生成 `(Kiwi+GF) Top-30 → 剩余 EUROPE_CORE` 清单，大区自动剔除非显式次级纯廉航（`HHN/BGY/LTN/STN/TRF/WMI/TSF/CRL`），硬控 **`≤20 城` 且 `≤70 次视图`**（按 3–4 城/微波次分组并预生成 ≤4 天逐日直链）。
  - Kiwi 稳健性：支持无状态会话复用（`stateless`，遇 400/404 自动回退）、纯传输层瞬断（SSL EOF/连接重置/读超时，**绝不重试 403/429/CAPTCHA**）最多 1 次退避重试、自适应令牌桶节流与 403/429 共享熔断器。
  - 开口程与三段拼接：`--open-jaw`、`--include-roundtrip`、`--smart-diy3`、`--max-concurrency`、`compose-openjaw`、`compose-diy3`、`calendar`、`--check-flex`（±3 天错峰省钱）。
- **确定性跨源合并与波次缺口门禁（`.\fcli.ps1 merge-quotes`）**：
  - 支持 `--base`、`--extra`（可重复传入多波 `wave_01.json`、`wave_02.json` ...）、`--evidence-dir`、`--align-schedule-from-base`（**全量跨波真实时刻索引**：同时索引 `search.json` 与所有 `--extra` 完整航段，按权威度 `BOOKING_CHECKED > 航司官网/Trip L2/Kiwi > GF L1`，不仅补全缺时间戳记录，还可将多段 L1 粗估/推算中转时刻在 `(航班号链, 日期, 始发/终到)` 与首末起降吻合且唯一匹配时对齐为真实航段时刻，确保物理同班正确去重与 `✓双源认证`；多候选歧义记 `alignment_warnings` 绝不瞎猜）、`--keep-base-timestamp`（有 `--extra` 时默认刷新 `run_utc` 为成稿 UTC）、**`--require-wave-audit`** 与 **`--strict-wave-gate`**（存在 `blocking_gaps` 或 L3 缺图时仍写盘并打印诊断摘要，同时返回退出码 `2` 阻断带缺口出榜）。
  - 跨波确定性保护与安全兼容层：自动消歧跨波重名 `itinerary_id`；`seller_type` 别名规范化（`AIRLINE`/`AIRLINE_DIRECT`→`DIRECT_AIRLINE`，杜绝航司官网未登录选票误标 `DISCOVERED(OTA)`）；原生兼容嵌套 `legs[].segments[]` 与紧凑波次 JSON 简写别名（`flight_number`→`operating_flight_no`、`origin`/`dep_airport`→`dep_iata`、`destination`/`arr_airport`→`arr_iata`、`departure_local`/`dep_time`→`dep_local`、`arrival_local`/`arr_time`→`arr_local`、`SELF_TRANSFER`/`OTA_SELF_TRANSFER`/`VIRTUAL_INTERLINE`→`DIY2`、`SINGLE_TICKET`→`SINGLE`、`self_transfer_after_segment_indices` 顶层/航段层精准自转标点、`price`→`price_orig`、`url`→`booking_url`、`baggage`/`baggage_note`→`baggage_summary`、`checked_bag_included`→`checked_baggage_included`、顶层单票简写与 `self_transfer`）；扁平 `legs` 转 `legs[].segments[]`；`CHECKOUT_SCREENSHOT` → `BOOKING_CHECKED`；历史机场码规范化（`FRU→BSZ`、`TSE→NQZ`）；`evidence/screenshot_path` → `evidence_path` 容错；`SINGLE` 传入 ≥2 票输出 `schema_warnings`；L3 波次容量按物理去重行程计数（不因同航段多渠道自动拆票误报 `L3_WAVE_CAPACITY_EXCEEDED`），`GF_FOLLOWUP` 纯单机场补查放宽至 ≤6 页；`coverage` 存在 `planned != 0/1` 聚合行报 `NON_UNIT_PLANNED`；`nearby_gateway_summary` 按 `(gateway, direction)` 择优去重合并。
- **快速快照重排（`.\fcli.ps1 rerank`）**：
  - 免重新拉网，支持 `--exclude-countries`、`--exclude-airports`（自动启 `EXCLUDE_ONLY` 保留其余签证提醒）、`--visa-policy`、`--lang zh|en`、`--display-currency`。
- **证据截图压缩与安全留存（`.\fcli.ps1 compress-evidence`）**：
  - 支持 `--in-place`（校验非空且更小才删原图）、`--format webp|jpg`、`--max-width`、`--quality`。
  - `--keep-latest N` 按修改时间保留最近 N 个子目录，自动跳过软链接/目录联接与含 `.git`/`pyproject.toml`/`package.json`/`config.yaml`/`ledger.sqlite` 的项目根目录防误删（输出于 `skipped_protected_dirs`）。
- **本地 MCP Server（`scripts/mcp_server.py` / `flight-monitor-mcp`）**：
  - 本地 JSON-RPC stdio 服务，输出无损紧凑 JSON（不截断航班结果，避免遗漏任何低价候选），支持并发搜索、排榜导出（Excel/HTML/ICS）与监控任务管理。

## 2. 浏览器双源核价与 L3 终核防漏细则

### 2.0 外接真 Chrome 强固定驱动、两层 DOM 选择器锁盘与单脚本批跑提速协议（v1.2.2）
1. **外接真 Chrome（`chrome_devtools` MCP）唯一驱动（无 `webview_browser` 回退）**：全部 L1/L2/L3 浏览器核价**强制固定走外接真 Chrome（`chrome_devtools` MCP）**，先调 `list_pages` 等待用户在 `chrome://inspect/#remote-debugging` 点击“Allow”；若未开启远程调试或连接不可用，**硬暂停任务**并提示用户开启回复后再续跑，**严禁自动回退内置慢速截屏循环 `webview_browser`**。
2. **两层 DOM 选择器策略（规范层语义基线 + Stage 2.0 30 秒一次性探针锁盘）**：
   - **规范层基线（防页面微调失效）**：保留稳定 WAI-ARIA 语义锚点 + 已验证快速选择器提示——Google Flights（`[role="tab"]` `/Cheapest/i` 等待 `!/Fetching results/i`、卡片提示 `li.pIav2d`〔注：原生 `<li>` 非 `[role="listitem"]`〕、`button` `/View more flights/i`、展开 `button[aria-label^="Flight details"]`）；Trip.com（`.m-result-list` → `.result-item.J_FlightItem`、`div.filter-item-wrapper` 确认 `Nonstop`/`Checked baggage included`/`Student tickets` 全不勾选、`.sort-type-item` `/Cheapest/i`、`.m-lowpricecalendar .calendar-item`）。
   - **Stage 2.0 一次性探针锁盘（全任务仅 1 次，约 30 秒）**：连通外接 Chrome 后先实探 1 页 GF + 1 页 Trip.com，校验或适配当下真实选择器并落盘 `dom_recipe.json`，后续全部波次直接复用该配方，实现 **`1 页 = 1 navigate_page + 1 聚合 evaluate_script`** 零冷启摸索。
3. **子代理模型严格继承主模型 + `<22 KB` 精简返回体**：所有浏览器波次子代理必须严格传入 **`Model: "inherit"`**（与主模型一致，**严禁降级 `flash`**）；子代理返回 JSON 使用短链 ref（如 `"gf:b1:2027-02-05"` / `"trip:AMS:2027-02-05"`）控制在 **`<22 KB`** 内杜绝 `>32 KB` 截断，由主代理落盘时自动补全完整 URL。

### 2.1 Google Flights 核价规则（先全量执行）
1. **直达预编码直链**：优先打开 `google_flights_batches[].google_flights_url`（含 `tfs=` + `&tfu=EgoIABABGAAgAigB`，直达展开态 `Cheapest`；2–4 天短单程或 ≤9 组合往返同步预生成 `google_flights_urls_by_date`）。遇 `"Oops"` 切换无币种 `url_fallback`。
2. **三档分编 + 全量 300 卡计数零打折 + 四类必展开准则 + 300 卡近饿死双保险**：按客流量严格分三档建批（**Tier 1 超大枢纽 ≤2 城/批**如 `LHR/CDG/FRA/AMS/MAD/BCN/FCO/MXP/IST/MUC`；**Tier 2 主流核心 ≤3 城/批**，含 `EDI/OTP/OPO/NAP/BEG/SAW` 等中高流量枢纽；**Tier 3 次级/廉航机场独立 ≤3 城/批**，如 `LTN/STN/BGY/ORY/SOF/HHN/WMI/TRF/TSF/CRL` 等低流量纯廉航/黑马机场，严禁与 Tier 1/2 混编）+ 目的/出发用城市实体名，从源头避免触及 300 卡上限；同时保留双保险——**全量扫描全部列表卡片（如 `li.pIav2d`）统计各机场卡片数（零打折），总卡片 ≥295 且批内任一机场返回 ≤10 张卡片（含 0 卡与 1–10 卡），必须单独或两两补查该机场**（单机场补查若真实返回 HTTP 200 `"No options matching your search"` / `total_cards: 0`，**须在该条 `gf_batch_card_counts` 中设置 `"no_flights_confirmed": true`**，以便 `--strict-wave-gate` 干净闭环该饿死机场）。为提速且零漏低价，**以下四类卡片必须点击展开抓精确航班号**，仅当某张高价卡同时不满足以下全部 4 条时方可跳过点击展开：
   - ① 价格 `≤ max(全局 V_best × 1.6, 零签证基准价 × 1.4)` 的每城每日各航司最低候选（阈值内各航司最低均展开，不设额外航司数上限，覆盖主榜、双专题榜与 `rerank` 替补）；
   - ② 每城每日最便宜 1 条合规票（无论多贵均留标杆）；
   - ③ 每城每日最便宜 1 条 `SINGLE` 单票（非自转，兜住零签证/含托运传统航司，防被低价 DIY2 挤掉）；
   - ④ 每城每日最便宜 1 条不经额外签证风险国（如非英/爱自转、非 DEL/BOM 过境签）的合规票（与前三类独立取并集，无额外前提条件）。
3. **禁用外链跳转**：严禁经 Google Flights `/travel/clk/f` 跳转（易 404/卡死），L3 直访航司官网或核价目标。

### 2.2 后置精准 Trip.com 核价与防风控规则（GF 完成后执行）
1. **后置时机与双硬上限（`≤20 城` 且 `≤70 次视图`）**：在 Kiwi + Google Flights 全波完成后运行 `.\fcli.ps1 plan-trip-shortlist --base <search.json> --extra wave_*_gf.json`，优先级为 **`(Kiwi+GF) Top-30 枢纽 → 剩余 EUROPE_CORE 中资核心门户`**（共享同一最长/跨洲主干航段的非核心接驳机场上限 **≤3 个**），大区（`>12` 城）自动剔除非用户显式指定的次级纯廉航机场（`HHN/BGY/LTN/STN/TRF/WMI/TSF/CRL`，该类机场已由 Kiwi/Ryanair/Wizz Air/GF 全覆盖），按 `min(20, floor(70 / window_days))` 动态封顶（如 1–3 天窗 ≤20 城、4 天窗 `17 城 × 4 天 = 68 次`），每波 **3–4 城**。打开 Trip.com 深链短名单前，**建议先轻度访问一次 `https://www.trip.com/flights/` 首页预热会话 Cookie/语言环境**（仅轻度预热，遇任何 CAPTCHA 仍严格零绕过立即熔断）。
2. **筛选全复位**：每次切城/切日读裸票前必须确认取消勾选 **`Nonstop`（仅直飞）** 与 **`Checked baggage`（含托运）**；读完含托运价后立即复位。
3. **短窗全点 + 异常守卫 + 成人标准价**：
   - 窗口 **≤4 天** 一律逐日点开全部日期并下滚主列表确认本机场最低价（防 7 日条缓存过期）；
   - 更长窗口遇 `View` 无价日或置顶跨机场卡片（如 `BGY` 置顶 `MXP`、`STN/LTN` 置顶 `LHR/LGW`）同样严禁凭顶条跳日；
   - 一律取**成人标准舱（Standard Adult）**，严禁混入 `Student / Youth` 受限价。
4. **L1/L2 与 L3 会话解耦**：L1/L2 仅停留搜索结果/票档抽屉层；**同一会话连续 >24 次 Trip.com L1/L2 搜索后严禁立刻点 `Select/Book` 进 L3 结账**。

### 2.3 多日窗口分支定界（Valid-vs-Valid）
1. 先读取窗口内每一天表面起价 `H(day)`，按 `H(day)` 升序逐日核出满足全部硬约束的最优合规价 `V_best`。
2. **只要窗内仍有未查日期满足 `H(other) < V_best`，必须切去逐日核查**，直到所有未查日期 `H(other) >= V_best` 方可停止。

### 2.4 并发隔离、L3 顺位、CAPTCHA 熔断与截图留证
- **并发与执行顺序**：仅用外接真 Chrome（`chrome_devtools` MCP）+ 同主模型（`Model: "inherit"`）子代理（禁无头 `agent-browser` 跑三家聚合站，不回退内置 `webview_browser`），上限 `≤2` 并发；先完成 Stage 2.0 30s `dom_recipe.json` 探针锁盘与 Google Flights 三档批次短波次核价，再用 `plan-trip-shortlist` 执行后置精准 Trip.com（每波 3–4 城）。
- **L3 顺位、受限人群价与防 WAF**：严格按 **`航司官网直查 → Kiwi 原生短链 → 全新 `isolatedContext` 或冷却后的 Trip.com 会话`** 执行。航司官网 L3 **同样只认成人标准无限制经济舱（严禁把 55+ 老年团如东航 `$485.50` / 学生 / 青年 / 会员专属受限价混入成人榜）**，交替穿插不同航司且同航司间隔 **≥8–10s**（防 Akamai WAF）；遇国内站强制登录（如厦航 `en-cn`）改切游客可访国际站（`en-ww`/`global.*`）并如实记录外币 POS 走官方汇率换算（`LOGIN_WALL` 切国际站不会触发 `CAPTCHA_RETRY_FORBIDDEN` 误拦）。
- **CAPTCHA 零绕过与非验证码超时 1 次退避重试**：遇真 CAPTCHA/反爬挑战立即熔断记 `BLOCKED_BY_CAPTCHA` 转 `disclosed_gaps`（**严禁破解、自动点击、等待消解或换波重试**）；仅对非验证码的纯瞬时网络/页面超时（`TIMEOUT` / `NETWORK_RESET`）保留 **1 次退避重试（15–30s）**，仍失败记 `TIMEOUT_RETRY_EXHAUSTED` 如实披露。
- **低内存与防卡死**：仅操作自身 `new_page` `pageId` 白名单；严禁对 `busy` 或报错页调 `take_screenshot`；L3 前关闭中间搜索页，单 worker 串行 L3 复用 1 个 `pageId`，Trip.com 新弹结算页每完成 1 项截图即刻关闭。
- **行李非直挂、托运识别与代码共享**：若预订页明示中转需提取重挂行李（`Collect & re-check baggage`），JSON 标 `baggage_recheck_required: true` 自动升级签证提醒；推荐所有票据显式标 `checked_baggage_included: true|false`（引擎已原生支持 `Checked: 1x23kg` 等无 `bag` 词写法，且先剥离括号及 `|` / `;` 后付费加购备注，避免国泰 `Economy Light | Checked: 1x23kg` 误判）。引擎自动对齐代码共享物理同机并做两级跨源离群预警（≥35% 且 ≥¥1,500）。
- **截图拷贝与清理**：调用外接 Chrome DevTools MCP `take_screenshot` 时**省略工作区外 `filePath`**（取其返回的默认临时路径或 `.system_generated/steps/<N>/media_0.png`），主代理校验非空拷贝至 `evidence/<run_id>/` 后执行 `compress-evidence <run_dir> --in-place`；结束按白名单关自身页并按精确 ID 清理对应子代理（禁 `kill_all`）。

### 2.5 短波次浏览器会话重置、`wave_audit` 零漏价门禁与紧凑波次 JSON Schema

> 核心目标：把 300K–511K 超长浏览器会话下不可观测的「忘复位筛选、忘补 300 卡饿死机场、漏抄/串行、擅丢次优合规票」变为每波可审计的确定性流水线。`search` 生成的 `browser_verification_plan.browser_execution_rules.short_wave_session_protocol`（规则 B）与 `stage2_deep_dive.short_wave_session_protocol`（规则 A）已内建该契约。

1. **重置范围、首键置顶与落盘链路**：重置的是 **`browser` 子代理的 LLM 对话上下文**（每波独立新会话，控制在 ~60K–120K 内）。因 `browser` 子代理无 shell 与工作区写盘权限，每波结束必须把原始紧凑 JSON（**强制将 `"wave_audit"` 放在 JSON 顶层第一个键**，防止极端截断丢失审计元数据）完整返回给主代理，**主代理立刻 `write_file` 落盘为 `wave_01_gf.json` / `wave_01_trip.json` / `wave_01_l3.json`**，最终统一由 `.\fcli.ps1 merge-quotes --base <search.json> --extra wave_*.json --evidence-dir <ev_dir> --align-schedule-from-base --require-wave-audit --strict-wave-gate --output <merged.json>` 确定性合账。
2. **硬门禁 ① · 单机场多日窗口原子不拆**：同一机场/GF 批次的完整多日日期窗口（Valid-vs-Valid 分支定界）必须在同一波次内查完并标记 `multi_day_window_complete: true`；跨波由主代理透传当前全局合规最低价 `V_best` 与未清缺口。纯 `EXPLORE` 雷达波（只看单中心日）自动豁免 `MULTI_DAY_WINDOW_UNCONFIRMED`；全部计划单元均遭终态阻断（`BLOCKED_BY_CAPTCHA` / `BLOCKED_BY_LOGIN_WALL` / `TIMEOUT_RETRY_EXHAUSTED`）且 `checked_units == []` 的空查波自动豁免 `MULTI_DAY_WINDOW_INCOMPLETE`（杜绝与禁重试死锁）。
3. **硬门禁 ② · 每波强制输出 `wave_audit` 并在 `merge-quotes` 做确定性缺口门禁**：
   - 通用必填字段：`wave_id`、`phase`（`GF_L1` / `GF_FOLLOWUP` / `EXPLORE` / `TRIP_L1` / `L3_CHECKOUT` 等）、`planned_units`、`checked_units`、`blocked_or_failed_units`（`{"unit": "...", "reason": "BLOCKED_BY_CAPTCHA|BLOCKED_BY_LOGIN_WALL|BLOCKED_BY_ACCESS_DENIED|RATE_LIMITED|TIMEOUT|TIMEOUT_RETRY_EXHAUSTED|..."}`）、`multi_day_window_complete`、`dynamic_leads`（**仅放机器可解析单元键**如 `"GF:OTP:2027-02-05"` 或 `{"unit": "...", "status": "OPEN"}`；自由说明文本一律放顶层 `"notes"`，误放 `dynamic_leads` 将出 `DYNAMIC_LEAD_PROSE_NOTE` 卫生告警而不阻断）；按阶段必填字段：GF 波次必带 `gf_batch_card_counts`，**已执行的 Trip.com L1/L2 波次必带 `trip_filter_reset_confirmed: true` 与 `trip_standard_adult_confirmed: true`**（全终态阻断空查波自动豁免）。
   - `merge-quotes --align-schedule-from-base --require-wave-audit --strict-wave-gate` 自动拦截核心零漏价阻断缺口与致命 schema 错漏（退出码 `2`）：① 未查计划单元 `UNCHECKED_PLANNED_UNIT`；② GF 缺失/非法卡数统计或同 `(hub, date, direction)` 下 `total_cards ≥ 295` 且单机场 `≤ 10` 卡未由非饱和有效波次补齐的 `UNRESOLVED_GF_STARVED_HUB`（单机场补查若真实返回 HTTP 200 `"No options matching your search"` / `total_cards: 0`，须在该条 `gf_batch_card_counts` 设置 **`"no_flights_confirmed": true`** 即可干净闭环，否则将提示未确认无票）；③ Trip.com 波次未确认清筛选或成人标准价 `TRIP_FILTER_RESET_UNCONFIRMED` / `TRIP_STANDARD_ADULT_UNCONFIRMED`；④ 多日窗未闭环 `MULTI_DAY_WINDOW_INCOMPLETE` / `MULTI_DAY_WINDOW_UNCONFIRMED` / `UNINSPECTED_DATE_BELOW_VBEST` / `SPLIT_HUB_WINDOW_INCOMPLETE`；⑤ 未跟进结构化动态线索 `UNRESOLVED_DYNAMIC_LEAD`；⑥ 缺失/空/非法审计块或字段；⑦ L3 无截图路径或 0 字节/缺失文件 `L3_MISSING_EVIDENCE_PATH` / `L3_EVIDENCE_FILE_MISSING_OR_EMPTY`；⑧ 未重试瞬时故障 `UNRESOLVED_FAILED_UNIT` 及 `fatal_schema_errors`。
   - **非阻断卫生告警与披露提示（不死锁合账）**：`TRIP_BUDGET_EXCEEDED`（超过 20 城 / 70 视图预算）、`TIMEOUT_RETRY_LIMIT_EXCEEDED`（超时重试超限）及跨波 `CAPTCHA` 重查检查（`CAPTCHA_RETRY_FORBIDDEN` / `CAPTCHA_SOURCE_RETRIED_ACROSS_WAVES`）均记录为**非阻断 `hygiene_warnings` / `disclosed_gaps` 提示**，避免人工补查或切换网络后合账死锁；**AI 运行时仍严格遵守 CAPTCHA 零绕过熔断红线**（遇真 CAPTCHA 严禁破解、点击、等待消解或换波重试；`LOGIN_WALL` 切国际站 POS 正常放行）。
4. **硬门禁 ③ · 控波次容量 + 保留次优合规候选**：每波容量推荐为 **多日窗 GF ≤2 批（≤8–9 页；单日 ≤3 批，卫生告警阈值保持 >3 批防单日噪音）**、**后置 Trip.com 3–4 城/波**、**L3 1–2 条/波**；每个机场/日期须保留前 N 条不同航班结构（含满足及临界硬截止/签证/非甩尾约束的次优候选）。
5. **硬门禁 ④ · L1/L2 与 L3 彻底分波 + L3 即时收图核验**：L3 必须独立成波且每波仅 **1–2 条**，每条完成后立即省略工作区外 `filePath` 调 `chrome_devtools:take_screenshot` 并校验返回截图文件非空后拷贝至 `evidence/<run_id>/`。
6. **硬门禁 ⑤ · 跨波航司冷却账本 + 严禁换波绕过 CAPTCHA**：主代理维护跨波航司官网 L3 域名穿插与同航司 `≥8–10s` 冷却时间戳；遇真 CAPTCHA/反爬挑战立即熔断写入 `blocked_or_failed_units` 并如实披露于 `disclosed_gaps`，**严禁重开新波次短会话重试同一受阻源**。
7. **标准紧凑波次 JSON Schema（`wave_<N>.json`）**：
```json
{
  "wave_audit": {
    "wave_id": "wave_01_gf",
    "phase": "GF_L1",
    "planned_units": ["gf:b1:2027-02-05"],
    "checked_units": ["gf:b1:2027-02-05"],
    "blocked_or_failed_units": [],
    "gf_batch_card_counts": [
      {"batch_id": "b1", "batch_hubs": ["LHR", "MAD"], "date": "2027-02-05", "direction": "OUTBOUND", "total_cards": 180, "card_counts_by_hub": {"LHR": 100, "MAD": 80}},
      {"batch_id": "b_solo_ory", "batch_hubs": ["ORY"], "date": "2027-02-05", "direction": "OUTBOUND", "total_cards": 0, "card_counts_by_hub": {"ORY": 0}, "no_flights_confirmed": true}
    ],
    "multi_day_window_complete": true,
    "dynamic_leads": []
  },
  "notes": "可选自由文本备注写在此处，勿写入 dynamic_leads",
  "itineraries": [
    {
      "itinerary_id": "gf-mad-mu709-0205",
      "purchase_structure": "SINGLE",
      "self_transfer": false,
      "legs": [{"segments": [{"operating_flight_no": "MU709", "dep_iata": "PVG", "arr_iata": "MAD", "dep_local": "2027-02-05T12:25:00", "arr_local": "2027-02-05T19:40:00"}]}],
      "tickets": [{"seller": "Google Flights", "seller_type": "OTA", "verification_tier": "REFRESHED", "currency": "CNY", "price_orig": 2526, "checked_baggage_included": true, "baggage_summary": "Economy Light | Carry-on: 7kg | Checked: 1x23kg", "booking_url": "https://..."}]
    }
  ]
}
```

## 3. 共享核心与宿主适配边界（架构约定）

- **共享确定性核心（Antigravity 与 Gemini App 同源同步）**：`fx_engine.py`、`time_gate.py`、`ledger_db.py`、`excel_exporter.py`、`html_exporter.py`（统一 `flight-monitor-workbench-v1.1`）、`ics_exporter.py`、`travel_bridge.py`、`ranking_engine.py`、`search_engine.py`、`mcp_server.py`、`assets/*`。
- **Antigravity 宿主适配层（根目录专属）**：`AGENTS.md` / `SKILL.md` / `flight_cli.py` 对接外接真 Chrome（`chrome_devtools` MCP，Stage 2.0 `dom_recipe.json` 锁盘、`Model: "inherit"`，不回退 `webview_browser`）、`sidecar-template` `<automation-card>` 与 File Preview 侧栏。
- **多路由导出隔离**：`export-html` / `export-excel` 的 `--keep-latest` 严格按当前航线前缀（`<safe_route>_<file_tag>_`）清理旧文件，绝不误删共享 `exports/` 目录下其他航线的导出文件。
