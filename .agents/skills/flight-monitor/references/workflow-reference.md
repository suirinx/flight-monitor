# Flight Monitor 详细执行参考手册（v1.1 · Antigravity 适用版）

> 本文件为 [`AGENTS.md`](../../../../AGENTS.md) 与 [`SKILL.md`](../SKILL.md) 的按需展开参考：仅在需要核对完整 CLI 参数、浏览器多源核价防漏细则或架构边界时读取，避免每轮对话重复注入上下文。

## 1. 核心 CLI 参数与能力速查

- **零 Key 广域海选（`.\fcli.ps1 search`）**：
  - 默认 `--providers fast`（Kiwi / Ryanair / Wizz Air；跨洲航段自动跳过 Ryanair/Wizz Air 空跑）。
  - 区域预设：`EUROPE`（39 城含 `ORY/GVA/LTN`）、`EUROPE_CORE`（16 城速查）等；正/反向大区单程均双向对称支持 3 次全区雷达置顶、同城都市圈合并（`PVG+SHA`→`Shanghai`）、动态前 16 城往返（`--max-roundtrip-hubs 16|all`）。
  - 精确多日窗：`--depart-end` / `--return-end` **默认开启 `--per-day`**（逐日独立满配额查询，可用 `--no-per-day` 关闭）。
  - 周边洲际与 1h 高铁门户扩展：`--expand-gateways` / `--expand-origin-gateways` / `--expand-dest-gateways`（**默认关闭**；上海覆盖 `HKG/ICN/XMN/CAN/PEK/PKX/HGH/NKG` 8 城，其中 `HGH/NKG` 走确定性高铁参考、`PEK/PKX` 高铁与航空择优，受 `depart_after_utc`/`arr_cutoff_utc` + 高铁耗时 + 缓冲约束）。
  - 最早出发 / 最晚抵达硬截止：传 `--depart-after <ISO> --depart-tz <IANA>` 与 `--arrive-before <ISO> --arrive-tz <IANA>`，在 `search` / `merge-quotes` / `query` 三层同步拦截并记录 `cutoff_audit`。
  - Google Flights 币种容错：默认 `--gf-currency auto`（省略 `&curr=` 防海外/云端 IP 触发 `"Oops"`，同步生成无 `&curr=` 的 `url_fallback`）。
  - Kiwi 稳健性：支持无状态会话复用（`stateless`，遇 400/404 自动回退）、纯传输层瞬断（SSL EOF/连接重置/读超时，**绝不重试 403/429/CAPTCHA**）最多 1 次退避重试、自适应令牌桶节流与 403/429 共享熔断器。
  - 开口程与三段拼接：`--open-jaw`、`--include-roundtrip`、`--smart-diy3`、`compose-openjaw`、`compose-diy3`、`calendar`、`--check-flex`（±3 天错峰省钱）。
- **确定性跨源合并（`.\fcli.ps1 merge-quotes`）**：
  - 支持 `--base`、`--extra`（可重复）、`--evidence-dir`、`--align-schedule-from-base`（仅在底表精确航班号或唯一候选匹配时自动补全时刻，歧义写入 `alignment_warnings` 绝不瞎猜）、`--keep-base-timestamp`（有 `--extra` 时默认刷新 `run_utc` 为成稿 UTC）。
  - 安全兼容层：扁平 `legs` 转 `legs[].segments[]`；`CHECKOUT_SCREENSHOT` → `BOOKING_CHECKED`；历史机场码规范化（`FRU→BSZ`、`TSE→NQZ`）；`baggage_note` → `baggage_summary`、`evidence/screenshot_path` → `evidence_path` 容错；`SINGLE` 传入 ≥2 票输出 `schema_warnings`；`coverage` 存在 `planned != 0/1` 聚合行报 `NON_UNIT_PLANNED`；`nearby_gateway_summary` 按 `(gateway, direction)` 择优去重合并。
- **快速快照重排（`.\fcli.ps1 rerank`）**：
  - 免重新拉网，支持 `--exclude-countries`、`--exclude-airports`（自动启 `EXCLUDE_ONLY` 保留其余签证提醒）、`--visa-policy`、`--lang zh|en`、`--display-currency`。
- **证据截图压缩与安全留存（`.\fcli.ps1 compress-evidence`）**：
  - 支持 `--in-place`（校验非空且更小才删原图）、`--format webp|jpg`、`--max-width`、`--quality`。
  - `--keep-latest N` **严格所有权校验**：仅清理带 `.flight_monitor_evidence` 标记或标准运行目录命名（如 `run_*`、`evidence_*`、`*_YYYYMMDDTHHMMSSZ`）的目录；自动跳过软链接/目录联接、含 `.git`/`pyproject.toml`/`package.json`/`config.yaml`/`ledger.sqlite` 的目录及未归属目录（输出于 `skipped_unowned_dirs`）；可用 `--owner-prefix <前缀>` 限定单任务清理范围。
- **本地 MCP Server（`scripts/mcp_server.py` / `flight-monitor-mcp`）**：
  - 导出路径白名单：仅允许 `exports/`、`FLIGHT_MONITOR_DATA_DIR`（`monitors/`）或显式 `FLIGHT_MONITOR_ALLOWED_EXPORT_DIRS`，拒绝 `..`、逃逸软链接、`.git`/`.agents`。
  - 响应 Token 预算保护：默认紧凑 JSON，单次返回上限 `100` 行 / `120,000` 字符（大区多日/开口往返重度档；可通过 `FLIGHT_MONITOR_MCP_MAX_ROWS` / `FLIGHT_MONITOR_MCP_MAX_CHARS` 调整），超限时先剥离冗余辅助数组再按比例平滑递减（~0.8x 步长，优先保住核心航班与 `browser_verification_plan`），同时自动落盘完整 JSON 至 `_mcp_cache/` 并返回 `truncated: true` 与 `full_result_path`。

## 2. 浏览器双源核价与 L3 终核防漏细则

### 2.1 Google Flights 核价规则
1. **直达预编码直链**：优先打开 `google_flights_batches[].google_flights_url`（含 `tfs=` + `&tfu=EgoIABABGAAgAigB`，直达展开态 `Cheapest`；2–4 天短单程或 ≤9 组合往返同步预生成 `google_flights_urls_by_date`）。遇 `"Oops"` 切换无币种 `url_fallback`。
2. **分批与 300 卡片近饿死补漏**：每批严格 **≤4 个机场** + **目的/出发用城市实体名**。因 Google Flights `Cheapest` 列表硬上限 300 卡，读取时按机场统计卡片数——**总卡片 ≥295 且批内任一机场返回 ≤10 张卡片（含 0 卡与 1–10 卡），必须单独或两两补查该机场**。
3. **禁用外链跳转**：严禁经 Google Flights `/travel/clk/f` 跳转（易 404/卡死），L3 直访航司官网或核价目标。

### 2.2 Trip.com 核价与防风控规则
1. **核心枢纽保底与单干线接驳上限**：`trip_com_interleaved_schedule` 对欧洲大区保底全部 16 个 `EUROPE_CORE` 核心洲际枢纽（其他 ≥16 城大区保底前 12 核心枢纽）；共享同一最长/跨洲主干航段的非核心接驳机场上限 **≤3 个**。
2. **筛选全复位**：每次切城/切日读裸票前必须确认取消勾选 **`Nonstop`（仅直飞）** 与 **`Checked baggage`（含托运）**；读完含托运价后立即复位。
3. **短窗全点 + 异常守卫 + 成人标准价**：
   - 窗口 **≤4 天** 一律逐日点开全部日期并下滚主列表确认本机场最低价（防 7 日条缓存过期）；
   - 更长窗口遇 `View` 无价日或置顶跨机场卡片（如 `BGY` 置顶 `MXP`、`STN/LTN` 置顶 `LHR/LGW`）同样严禁凭顶条跳日；
   - 一律取**成人标准舱（Standard Adult）**，严禁混入 `Student / Youth` 受限价。
4. **L1/L2 与 L3 会话解耦**：L1/L2 仅停留搜索结果/票档抽屉层；**同一会话连续 >24 次 Trip.com L1/L2 搜索后严禁立刻点 `Select/Book` 进 L3 结账**。

### 2.3 多日窗口分支定界（Valid-vs-Valid）
1. 先读取窗口内每一天表面起价 `H(day)`，按 `H(day)` 升序逐日核出满足全部硬约束的最优合规价 `V_best`。
2. **只要窗内仍有未查日期满足 `H(other) < V_best`，必须切去逐日核查**，直到所有未查日期 `H(other) >= V_best` 方可停止。

### 2.4 并发隔离、L3 顺位与截图留证
- **并发与错峰**：仅用 Antigravity `browser` 子代理（禁无头 `agent-browser` 跑三家聚合站），上限 `≤2` 并发；两路错峰启动（一路先走 Trip.com、一路先走 Google Flights），Google Flights 批次与 Trip.com 微波次（每波 3–4 城）交替穿插。
- **L3 顺位与防 WAF**：严格按 **`航司官网直查 → Kiwi 原生短链 → 全新或冷却后的 Trip.com 会话`** 执行。航司官网优先交替穿插不同航司且同航司间隔 **≥8–10s**（防 Akamai WAF）；遇国内站强制登录（如厦航 `en-cn`）改切游客可访国际站（`en-ww`/`global.*`）并如实记录外币 POS 走官方汇率换算（禁绕过登录墙）。
- **低内存与防卡死**：仅操作自身 `new_page` `pageId` 白名单；严禁对 `busy` 或报错页调 `take_screenshot`；单页超时 >30s 立即重载或换页；L3 前关闭中间搜索页，单 worker 串行 L3 复用 1 个 `pageId`，Trip.com 新弹结算页每完成 1 项截图即刻关闭。
- **行李非直挂与代码共享**：若预订页明示中转需提取重挂行李（`Collect & re-check baggage`），JSON 标 `baggage_recheck_required: true` 自动升级签证提醒。引擎自动对齐代码共享物理同机（如 `FM870` ≈ `MU8640`）并做两级跨源离群预警（≥35% 且 ≥¥1,500：未 L3 标 `⚠疑似幽灵缓存价`，已 L3 未跳价改标 `⚠极端跨源低价`）。
- **截图拷贝与清理**：兼容内置 `webview_browser`（`browser_evidence/<subagent_id>/final_step_<N>.png` + `BROWSER_HOST_FACTS`）、`.system_generated/steps/<N>/media_0.png` 与外部 Chrome DevTools MCP 临时路径；校验非空拷贝至 `evidence/<run_id>/` 后执行 `compress-evidence <run_dir> --in-place`；结束按白名单关自身页并按精确 ID 清理对应 `browser` 子代理（禁 `kill_all`）。

## 3. 共享核心与宿主适配边界（架构约定）

- **共享确定性核心（Antigravity 与 Gemini App 同源同步）**：`fx_engine.py`、`time_gate.py`、`ledger_db.py`、`excel_exporter.py`、`html_exporter.py`（统一 `flight-monitor-workbench-v1.1`）、`ics_exporter.py`、`travel_bridge.py`、`ranking_engine.py`、`search_engine.py`、`mcp_server.py`、`assets/*`。
- **Antigravity 宿主适配层（根目录专属）**：`AGENTS.md` / `SKILL.md` / `flight_cli.py` 对接 Antigravity 内置隔离 `webview_browser` 子代理、`sidecar-template` `<automation-card>` 与 File Preview 侧栏。
- **多路由导出隔离**：`export-html` / `export-excel` 的 `--keep-latest` 严格按当前航线前缀（`<safe_route>_<file_tag>_`）清理旧文件，绝不误删共享 `exports/` 目录下其他航线的导出文件。
