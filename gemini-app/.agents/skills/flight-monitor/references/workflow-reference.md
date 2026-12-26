# Flight Monitor 详细执行参考手册（v1.1 · Gemini App 适用版）

> 本文件为 [`AGENTS.md`](../../../../AGENTS.md) 与 [`SKILL.md`](../SKILL.md) 的按需展开参考：仅在需要核对完整 CLI 参数、`verify-cdp` 细则、浏览器多源核价防漏规则或架构边界时读取，避免每轮对话重复注入上下文。

## 1. 核心 CLI 参数与能力速查

- **零 Key 广域海选（`.\fcli.ps1 search`）**：
  - 默认 `--providers fast`（Kiwi / Ryanair / Wizz Air；跨洲航段自动跳过 Ryanair/Wizz Air 空跑）。
  - 区域预设：`EUROPE`（39 城含 `ORY/GVA/LTN`）、`EUROPE_CORE`（16 城速查）等；正/反向大区单程均双向对称支持 3 次全区雷达置顶、同城都市圈合并（回程默认合并 `PVG+SHA`→`Shanghai`；去程默认关闭 `--no-merge-city-outbound` 防全饱和大区重复请求，可按需开启 `--merge-city-outbound --outbound-topup-hubs 8`）、动态前 16 城往返（`--max-roundtrip-hubs 16|all`）。
  - 精确多日窗：`--depart-end` / `--return-end` **默认开启 `--per-day`**（逐日独立满配额查询，可用 `--no-per-day` 关闭）。
  - 周边洲际与 1h 高铁门户扩展：`--expand-gateways` / `--expand-origin-gateways` / `--expand-dest-gateways`（**默认关闭**；上海覆盖 `HKG/ICN/XMN/CAN/PEK/PKX/HGH/NKG` 8 城，其中 `HGH/NKG` 走确定性高铁参考、`PEK/PKX` 高铁与航空择优，受 `depart_after_utc`/`arr_cutoff_utc` + 高铁耗时 + 缓冲约束）。
  - 最早出发 / 最晚抵达硬截止：传 `--depart-after <ISO> --depart-tz <IANA>` 与 `--arrive-before <ISO> --arrive-tz <IANA>`，在 `search` / `verify-cdp` / `merge-quotes` 三层同步拦截并记录 `cutoff_audit`。
  - Google Flights 币种容错：默认 `--gf-currency auto`（省略 `&curr=` 防海外/云端 IP 触发 `"Oops"`，同步生成无 `&curr=` 的 `url_fallback`）。
  - Kiwi 稳健性：无状态会话复用（`stateless`，遇 400/404 自动回退）、纯传输层瞬断（SSL EOF/连接重置/读超时，**绝不重试 403/429/CAPTCHA**）最多 1 次退避重试、自适应令牌桶节流与 403/429 共享熔断器。
  - 开口程与三段拼接：`--open-jaw`、`--include-roundtrip`、`--smart-diy3`、`--max-concurrency`、`compose-openjaw`、`compose-diy3`、`calendar`、`--check-flex`。
- **零依赖本机 Chrome CDP 核验（`.\fcli.ps1 verify-cdp`）**：
  - 常用参数：`--plan <search.json> --output <extra.json> --evidence-dir <ev_dir> [--verify-l3 --max-l3 6] [--compress-evidence] [--launch-chrome] [--probe-only] [--cdp-url http://127.0.0.1:9222]`。
  - 稳定性与安全约束：严格仅连本机回环 `127.0.0.1` / `[::1]`（兼容 IPv6 Host 与端口冲突提示）；`--launch-chrome` 超时自动终止已启动进程防孤儿 Chrome；遇 CAPTCHA / 登录墙立即熔断。
  - 核验能力：自动展开短窗 `google_flights_urls_by_date` 并 1:1 交替穿插 GF/Trip.com；300 卡片顶格且单机场 ≤10 卡自动单机场 `tfs=` 补漏；Trip.com 自动清空预勾 `Nonstop/Checked baggage`、切 `Cheapest` 并剔除 `Student/Youth` 学生价与跨机场置顶卡；按 `(dep_iata, arr_iata, dep_date, dep_hm, arr_hm)` ±5m 精确挂接物理同班并完整保留未入底表新低价的中转航段；`--verify-l3` 自动审计跨源低 `>45%` 且 `≥¥1,500` 异常低价与 Kiwi 甩尾/弃程票（Hidden-City）并传播至同主干航班。
- **确定性跨源合并与波次缺口门禁（`.\fcli.ps1 merge-quotes`）与快照重排（`.\fcli.ps1 rerank`）**：
  - `merge-quotes` 支持 `--align-schedule-from-base`、`--keep-base-timestamp`、**`--require-wave-audit`** 与 **`--strict-wave-gate`**（回退至短波次浏览器子代理时校验每波 `wave_audit` 零阻断缺口，遇阻断缺口、L3 缺图/0 字节或致命 schema 错漏返回退出码 `2`，跨波自动核销同 `(hub, date, direction)` GF 300 卡饿死机场〔含 `batch_hubs` 漏抄 0 卡检测〕与动态线索、自动消歧跨波重名 `itinerary_id` 并同步 `depart_after_pruned_count`），含扁平 `legs` 归一、`CHECKOUT_SCREENSHOT→BOOKING_CHECKED`、`FRU→BSZ`/`TSE→NQZ`、`SINGLE` 多票告警、`NON_UNIT_PLANNED` 预警、`nearby_gateway_summary` 去重合并。
  - `rerank` 免重拉网支持 `--exclude-countries` / `--exclude-airports`（自动启 `EXCLUDE_ONLY`）、`--lang`、`--display-currency`。
- **证据截图压缩与安全留存（`.\fcli.ps1 compress-evidence`）**：
  - `--keep-latest N` 按修改时间保留最近 N 个子目录，自动跳过软链接/目录联接与含 `.git`/`pyproject.toml`/`package.json`/`config.yaml`/`ledger.sqlite` 的项目根目录防误删（输出于 `skipped_protected_dirs`）。
- **本地 MCP Server（`scripts/mcp_server.py` / `flight-monitor-mcp`）**：
  - 本地 JSON-RPC stdio 服务，输出无损紧凑 JSON（不截断航班结果，避免遗漏任何低价候选），支持并发搜索、排榜导出（Excel/HTML/ICS）与监控任务管理。

## 2. 浏览器双源核价、甩尾票审计与 L3 终核细则

### 2.1 Google Flights 与 Trip.com 核价规则
1. **Google Flights**：直开预编码 `google_flights_url`（`tfs=` + `&tfu=EgoIABABGAAgAigB`，遇 `"Oops"` 切 `url_fallback`），每批 ≤4 机场 + 城市实体名；总卡片 ≥295 且批内任一机场 ≤10 卡必须单独或两两补查；严禁经 `/travel/clk/f` 跳转。
2. **Trip.com**：欧洲大区保底 16 个 `EUROPE_CORE` 核心枢纽（其他 ≥16 城大区保底前 12 枢纽），共享同一最长/跨洲主干航段的非核心接驳机场 ≤3 个；切城/切日前复位 `Nonstop` 与 `Checked baggage`；窗口 ≤4 天逐日全点（更长窗口遇 `View` 或跨机场置顶卡同样禁止跳日）；仅取成人标准舱（禁混 `Student/Youth`）；单会话连续 >24 次 L1/L2 后严禁紧接点结算进 L3。
3. **多日窗口 Valid-vs-Valid 分支定界**：按表面起价 `H(day)` 升序核出合规最优价 `V_best`，只要仍有未查日 `H(other) < V_best` 必须切去核查，直到全部未查日 `H(other) >= V_best`。

### 2.2 甩尾/弃程票（Hidden-City）审计与 L3 终核
- **L3 顺位与防 WAF**：优先 **`航司官网直查 → Kiwi 原生短链 → 全新/冷却后的 Trip.com 会话`**。航司官网交替穿插且同航司间隔 ≥8–10s（防 Akamai WAF）；遇国内站强登录改切国际站（`en-ww`/`global.*`）并如实换算外币 POS（禁绕过登录墙）。
- **Hidden-City 强制审计**：凡单源较同物理航班他源低 **>45% 且差价 ≥¥1,500**，或 Kiwi/L3 检出 `Hidden-City / Throwaway ticketing`，自动打标 `hidden_city: true`、强制剥离免费托运资格（防污染「含托运行李最优 TOP5」）、看板渲染红色 `甩尾禁托运` 徽章并提供「隐藏甩尾/弃程票」开关，并自动传播至同日期同主干航班关联拼接票。
- **代码共享、非直挂与截图留证**：引擎自动对齐跨航司代码共享物理同机（如 `FM870` ≈ `MU8640`）并做两级跨源离群预警；预订页明示需提取重挂行李标 `baggage_recheck_required: true`；L3 前关闭中间搜索页、单页复用并及时关闭弹出结算页；校验截图非空落盘 `evidence/<run_id>/` 后跑 `compress-evidence <run_dir> --in-place` 压 WebP。
- **浏览器子代理回退时的短波次与 `wave_audit` 硬门禁**：默认 `verify-cdp` 本地脚本不累积 LLM 上下文；若回退使用浏览器子代理，必须按短波次重置子代理 LLM 上下文（每波 GF ≤3 批 / Trip.com ≤6 城 / L3 ≤2 条、单城多日窗原子不拆、保留次优候选、L3 即时收图核验、严禁换波绕过 CAPTCHA），每波原始 JSON + `wave_audit` 立即落盘为 `wave_<N>.json` 并经 `merge-quotes --require-wave-audit --strict-wave-gate` 校验零阻断缺口后方可排榜。

## 3. 共享核心与宿主适配边界（架构约定）

- **共享确定性核心（与 Antigravity 根目录同源同步）**：`fx_engine.py`、`time_gate.py`、`ledger_db.py`、`excel_exporter.py`、`html_exporter.py`（统一 `flight-monitor-workbench-v1.1`）、`ics_exporter.py`、`travel_bridge.py`、`ranking_engine.py`、`search_engine.py`、`mcp_server.py`、`assets/*`。
- **Gemini App 宿主适配层（`gemini-app/` 专属）**：`cdp_verifier.py`（零依赖本机 Chrome CDP 卡片级核验与 L3 Hidden-City 审计）、`evidence_compressor.py`（复用于 CLI 与 `verify-cdp --compress-evidence`）、`AGENTS.md` / `SKILL.md` / `flight_cli.py`（`verify-cdp` 子命令）。
- **多路由导出隔离**：`export-html` / `export-excel` 的 `--keep-latest` 严格按当前航线前缀（`<safe_route>_<file_tag>_`）清理旧文件，绝不误删共享 `exports/` 目录下其他航线的导出文件。
