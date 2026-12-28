# Flight Monitor 详细执行参考手册（v1.1 · Gemini App 适用版）

> 本文件为 [`AGENTS.md`](../../../../AGENTS.md) 与 [`SKILL.md`](../SKILL.md) 的按需展开参考：仅在需要核对完整 CLI 参数、`verify-cdp` 细则、浏览器多源核价防漏规则或架构边界时读取，避免每轮对话重复注入上下文。

## 1. 核心 CLI 参数与能力速查

- **零 Key 广域海选（`.\fcli.ps1 search`）**：
  - 默认 `--providers fast`（Kiwi / Ryanair / Wizz Air；跨洲航段自动跳过 Ryanair/Wizz Air 空跑）。
  - 区域预设：`EUROPE`（39 城含 `ORY/GVA/LTN`）、`EUROPE_CORE`（16 城速查）等；正/反向大区单程均双向对称支持 3 次全区雷达置顶、同城都市圈合并（回程默认合并 `PVG+SHA`→`Shanghai`；去程默认关闭 `--no-merge-city-outbound` 防全饱和大区重复请求，可按需开启 `--merge-city-outbound --outbound-topup-hubs 8`）、动态前 16 城往返（`--max-roundtrip-hubs 16|all`）。
  - 精确多日窗：`--depart-end` / `--return-end` **默认开启 `--per-day`**（逐日独立满配额查询，可用 `--no-per-day` 关闭）。
  - 周边洲际与 1h 高铁门户扩展：`--expand-gateways` / `--expand-origin-gateways` / `--expand-dest-gateways`（**默认关闭**；开启后 39 城多日海选约需 **10–15 分钟**，关闭约 4–8 分钟；上海覆盖 `HKG/ICN/XMN/CAN/PEK/PKX/HGH/NKG` 8 城，其中 `HGH/NKG` 走确定性高铁参考、`PEK/PKX` 高铁与航空择优，受 `depart_after_utc`/`arr_cutoff_utc` + 高铁耗时 + 缓冲 + **中国高铁真实运营发车窗约束**〔长途 `rail_min ≥ 180` 为 `06:30–19:30`、短途 `< 180` 为 `06:00–22:30` `Asia/Shanghai`，停运时段标 `RAIL_OUTSIDE_OPERATING_HOURS` 而不丢弃可行航空衔接〕）。
  - 最早出发 / 最晚抵达硬截止：传 `--depart-after <ISO> --depart-tz <IANA>` 与 `--arrive-before <ISO> --arrive-tz <IANA>`，在 `search` / `verify-cdp` / `merge-quotes` 三层同步拦截并记录 `cutoff_audit`。
  - Google Flights 币种容错与 Explore 城市编码：默认 `--gf-currency auto`（省略 `&curr=` 防海外/云端 IP 触发 `"Oops"`，同步生成无 `&curr=` 的 `url_fallback`）；`build_google_explore_url()` 自动将单机场城市名映为 3 字母 IATA 走 `tfs=`，未验证 MID 多机场城市安全回退 `?q=...`。
  - **后置精准 Trip.com 短名单规划（`.\fcli.ps1 plan-trip-shortlist`）**：GF 完成后确定性融合 Kiwi + GF 结果生成 `(Kiwi+GF) Top-30 → 剩余 EUROPE_CORE` 精准清单，大区自动剔除非显式次级纯廉航（`HHN/BGY/LTN/STN/TRF/WMI/TSF/CRL`），硬控 `≤20 城` 且 `≤70 次视图`。
  - Kiwi 稳健性：无状态会话复用（`stateless`，遇 400/404 自动回退）、纯传输层瞬断（SSL EOF/连接重置/读超时，**绝不重试 403/429/CAPTCHA**）最多 1 次退避重试、自适应令牌桶节流与 403/429 共享熔断器。
  - 开口程与三段拼接：`--open-jaw`、`--include-roundtrip`、`--smart-diy3`、`--max-concurrency`、`compose-openjaw`、`compose-diy3`、`calendar`、`--check-flex`。
- **零依赖本机 Chrome CDP 核验（`.\fcli.ps1 verify-cdp`）**：
  - 常用参数：`--plan <search.json> --output <extra.json> --evidence-dir <ev_dir> [--verify-l3 --max-l3 6] [--compress-evidence] [--launch-chrome] [--probe-only] [--cdp-url http://127.0.0.1:9222]`。
  - 稳定性与安全约束：严格仅连本机回环 `127.0.0.1` / `[::1]`（兼容 IPv6 Host 与端口冲突提示）；`--launch-chrome` 超时自动终止已启动进程防孤儿 Chrome；遇真 CAPTCHA / 登录墙立即熔断严禁绕过；非验证码瞬时超时（`TimeoutError`/`EMPTY_PAGE`）自动退避重试最多 1 次（15–30s），仍失败记 `TIMEOUT_RETRY_EXHAUSTED` 如实披露。
  - 核验能力：**先全量跑完 Google Flights 三档分编批次（超大枢纽 2 城/批、主流核心 3 城/批、次级廉航独立 3 城/批）及 300 卡近饿死单机场补漏，再按 `(base + GF)` 实测低价动态排序执行后置精准 Trip.com（≤20 城 / ≤70 次视图）**；Trip.com 自动清空预勾 `Nonstop/Checked baggage`、切 `Cheapest` 并剔除 `Student/Youth` 学生价与跨机场置顶卡；`--verify-l3` 自动审计跨源低 `>45%` 且 `≥¥1,500` 异常低价与 Kiwi 甩尾/弃程票并传播至同主干航班。
- **确定性跨源合并与波次缺口门禁（`.\fcli.ps1 merge-quotes`）与快照重排（`.\fcli.ps1 rerank`）**：
  - `merge-quotes` 支持 `--align-schedule-from-base`（**全量跨波真实时刻索引**：按权威度 `BOOKING_CHECKED > 航司官网/Trip L2/Kiwi > GF L1` 补全缺时刻并唯一对齐多段 L1 粗估中转时刻，歧义不瞎猜）、`--keep-base-timestamp`、**`--require-wave-audit`** 与 **`--strict-wave-gate`**（回退至短波次浏览器子代理时校验每波 `wave_audit` 零漏价阻断缺口：全终态阻断空查波豁免 `MULTI_DAY_WINDOW_INCOMPLETE`、纯 `EXPLORE` 波豁免 `MULTI_DAY_WINDOW_UNCONFIRMED`、GF 单机场 0 卡真实无航班补查在 `gf_batch_card_counts` 设 **`"no_flights_confirmed": true`** 即可干净闭环、`dynamic_leads` 自由备注降级为 `DYNAMIC_LEAD_PROSE_NOTE` 告警；**`TRIP_BUDGET_EXCEEDED`、`TIMEOUT_RETRY_LIMIT_EXCEEDED` 与跨波 `CAPTCHA` 重查检查均降级为非阻断 `hygiene_warnings` / `disclosed_gaps` 提示**，AI 运行时仍严格遵守 CAPTCHA 零绕过红线），并支持 `seller_type: "AIRLINE"→"DIRECT_AIRLINE"` 与紧凑波次 JSON 简写别名、`Checked: 1x23kg` 行李识别、扁平 `legs` 归一、`CHECKOUT_SCREENSHOT→BOOKING_CHECKED`、`FRU→BSZ`/`TSE→NQZ`、`nearby_gateway_summary` 去重合并。
  - `rerank` 免重拉网支持 `--exclude-countries` / `--exclude-airports`（自动启 `EXCLUDE_ONLY`）、`--lang`、`--display-currency`。
- **证据截图压缩与安全留存（`.\fcli.ps1 compress-evidence`）**：
  - `--keep-latest N` 按修改时间保留最近 N 个子目录，自动跳过软链接/目录联接与含 `.git`/`pyproject.toml`/`package.json`/`config.yaml`/`ledger.sqlite` 的项目根目录防误删（输出于 `skipped_protected_dirs`）。
- **本地 MCP Server（`scripts/mcp_server.py` / `flight-monitor-mcp`）**：
  - 本地 JSON-RPC stdio 服务，输出无损紧凑 JSON（不截断航班结果，避免遗漏任何低价候选），支持并发搜索、排榜导出（Excel/HTML/ICS）与监控任务管理。

## 2. 浏览器双源核价、甩尾票审计与 L3 终核细则

### 2.1 Google Flights（先全量三档分编）与后置精准 Trip.com 核价规则
1. **Google Flights（先全量执行）**：直开预编码 `google_flights_url`（`tfs=` + `&tfu=EgoIABABGAAgAigB`，遇 `"Oops"` 切 `url_fallback`），按**三档分编**建批（**Tier 1 超大枢纽 ≤2 城/批**、**Tier 2 主流核心 ≤3 城/批**〔含 `EDI/OTP/OPO/NAP/SOF/BEG/SAW` 等中高流量枢纽〕、**Tier 3 次级廉航独立 ≤3 城/批**〔如 `LTN/STN/BGY/ORY/HHN/WMI/TRF/TSF/CRL`，严禁与 Tier 1/2 混编〕）+ 城市实体名从源头避免 300 卡饿死；同时保留总卡片 ≥295 且批内任一机场 ≤10 卡必须补查双保险（**单机场补查若真实返回 HTTP 200 `"No options matching your search"` / `total_cards: 0`，须在该条 `gf_batch_card_counts` 中设置 `"no_flights_confirmed": true`**，使 `--strict-wave-gate` 干净闭环该饿死机场）；严禁经 `/travel/clk/f` 跳转。
2. **后置精准 Trip.com（GF 完成后执行，硬控 `≤20 城` 且 `≤70 次视图`）**：优先级为 `(Kiwi+GF) Top-30 → 剩余 EUROPE_CORE`，大区（>12 城）自动剔除非显式次级纯廉航（`HHN/BGY/LTN/STN/TRF/WMI/TSF/CRL`），共享同一主干航段的非核心接驳 ≤3 个，每波 3–4 城；**打开 Trip.com 深链短名单前，建议先轻度访问一次 `https://www.trip.com/flights/` 首页预热会话 Cookie/语言环境**（仅轻度预热，遇任何 CAPTCHA 仍严格零绕过立即熔断）；切城/切日前复位 `Nonstop` 与 `Checked baggage`；窗口 ≤4 天逐日全点（更长窗口遇 `View` 或跨机场置顶卡同样禁止跳日）；仅取成人标准舱（禁混 `Student/Youth`）；单会话连续 >24 次 L1/L2 后严禁紧接点结算进 L3。
3. **多日窗口 Valid-vs-Valid 分支定界**：按表面起价 `H(day)` 升序核出合规最优价 `V_best`，只要仍有未查日 `H(other) < V_best` 必须切去核查，直到全部未查日 `H(other) >= V_best`。

### 2.2 甩尾/弃程票（Hidden-City）审计与 L3 终核
- **L3 顺位、受限人群价与防 WAF**：优先 **`航司官网直查（同样只认成人标准无限制经济舱、剔除 55+ 老年团/学生/青年/会员受限价）→ Kiwi 原生短链 → 全新/冷却后的 Trip.com 会话`**。航司官网交替穿插且同航司间隔 ≥8–10s（防 Akamai WAF）；遇国内站强登录（`LOGIN_WALL`）改切国际站（`en-ww`/`global.*`）并如实换算外币 POS（禁绕过登录墙，切国际站不触发 `CAPTCHA_RETRY_FORBIDDEN`）。遇真 CAPTCHA 立即熔断记 `BLOCKED_BY_CAPTCHA`；仅非验证码瞬时超时保留 1 次退避重试（15–30s），仍失败记 `TIMEOUT_RETRY_EXHAUSTED`。
- **Hidden-City 强制审计**：凡单源较同物理航班他源低 **>45% 且差价 ≥¥1,500** 时自动打标 `l3_hidden_city_audit_required` 触发优先 L3 核验；仅当 Kiwi API 或 L3 预订页实测检出 `Hidden-City / Throwaway ticketing` 证据后，才打标 `hidden_city: true`、强制剥离免费托运资格（防污染「含托运行李最优 TOP5」）、看板渲染红色 `甩尾禁托运` 徽章并提供「隐藏甩尾/弃程票」开关，并按实际票段归属传播至同日期同主干航班关联拼接票。
- **代码共享、托运识别、非直挂与截图留证**：引擎自动对齐跨航司代码共享物理同机并做两级跨源离群预警；推荐票据显式标 `checked_baggage_included: true|false`（已支持 `Checked: 1x23kg` 无 `bag` 词写法与付费加购剥离）；预订页明示需提取重挂行李标 `baggage_recheck_required: true`；L3 前关闭中间搜索页、单页复用并及时关闭弹出结算页；外接 Chrome DevTools 调 `take_screenshot` 勿传工作区外 `filePath`；校验截图非空落盘 `evidence/<run_id>/` 后跑 `compress-evidence <run_dir> --in-place` 压 WebP。
- **浏览器子代理回退时的短波次与 `wave_audit` 硬门禁（支持与 CDP `extra.json` 混合合并）**：默认 `verify-cdp` 本地脚本不累积 LLM 上下文，其输出的 `cdp_audit_summary` 可与手工补查的 `wave_*.json` 在 `merge-quotes --require-wave-audit --strict-wave-gate` 中无缝混合验收；若回退使用浏览器子代理，必须按短波次重置子代理 LLM 上下文（多日窗 GF ≤2 批 / 后置 Trip.com 3–4 城 / L3 ≤2 条、**`wave_audit` 置顶为首键**、已执行 Trip.com 波次必带 `trip_filter_reset_confirmed: true` 与 `trip_standard_adult_confirmed: true`、GF 单机场 0 卡真实无航班补查在 `gf_batch_card_counts` 显式设 **`"no_flights_confirmed": true`**〔示例：`{"batch_id": "b_solo_ory", "batch_hubs": ["ORY"], "date": "2027-02-05", "direction": "OUTBOUND", "total_cards": 0, "card_counts_by_hub": {"ORY": 0}, "no_flights_confirmed": true}`〕、`dynamic_leads` 仅放机器单元键、单城多日窗原子不拆、保留次优候选、L3 即时收图核验、严禁换波绕过真 CAPTCHA），每波原始紧凑 JSON 立即落盘 `wave_01_gf.json` / `wave_01_trip.json` / `wave_01_l3.json`（GF 完成后以 `plan-trip-shortlist --base <search.json> --extra wave_*_gf.json` 生成后置 Trip.com 清单）并经 `merge-quotes --base <search.json> --extra extra.json --extra wave_*.json --evidence-dir <ev_dir> --align-schedule-from-base --require-wave-audit --strict-wave-gate --output <merged.json>` 校验零阻断缺口后方可排榜（注：`TRIP_BUDGET_EXCEEDED`、`TIMEOUT_RETRY_LIMIT_EXCEEDED` 与跨波 `CAPTCHA` 重查检查已降级为非阻断 `hygiene_warnings` / `disclosed_gaps` 提示，AI 运行时仍严格遵守 CAPTCHA 零绕过熔断红线）。

## 3. 共享核心与宿主适配边界（架构约定）

- **共享确定性核心（与 Antigravity 根目录同源同步）**：`fx_engine.py`、`time_gate.py`、`ledger_db.py`、`excel_exporter.py`、`html_exporter.py`（统一 `flight-monitor-workbench-v1.1`）、`ics_exporter.py`、`travel_bridge.py`、`ranking_engine.py`、`search_engine.py`、`mcp_server.py`、`assets/*`。
- **Gemini App 宿主适配层（`gemini-app/` 专属）**：`cdp_verifier.py`（零依赖本机 Chrome CDP 卡片级核验与 L3 Hidden-City 审计）、`evidence_compressor.py`（复用于 CLI 与 `verify-cdp --compress-evidence`）、`AGENTS.md` / `SKILL.md` / `flight_cli.py`（`verify-cdp` 子命令）。
- **多路由导出隔离**：`export-html` / `export-excel` 的 `--keep-latest` 严格按当前航线前缀（`<safe_route>_<file_tag>_`）清理旧文件，绝不误删共享 `exports/` 目录下其他航线的导出文件。
