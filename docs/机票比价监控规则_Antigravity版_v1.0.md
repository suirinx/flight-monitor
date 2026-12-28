# 机票比价与监控执行规范 v1.0（Google Antigravity 适用版）

修订日期 2026 年 12 月 25 日　｜　适用工具：**Google Antigravity**（独立隔离的 Gemini App 版见 [`../gemini-app/`](../gemini-app/README.zh-CN.md)）　｜　[English Guide](workflow-spec.en.md)　｜　单程、往返、开口程及多城市

> 本规范面向 **Google Antigravity** 工作区（强制固定外接真 Chrome `chrome_devtools` MCP + Stage 2.0 30s `dom_recipe.json` 锁盘 + `Model: "inherit"`，不回退慢速 `webview_browser`，配套 Sidecar `<automation-card>` 与 File Preview 侧栏）；使用 **Gemini App** 请移步仓库内独立隔离的 [`gemini-app/`](../gemini-app/README.zh-CN.md) 目录。读取规则本身不启动监控，也不创建定时任务；只有用户明确要求创建或开始监控具体航线，才初始化航线目录与定时自动化（且新建自动化默认 **`DISABLED`**，须由用户亲自启用）。全程只查不订、不填证件与付款信息、不付款、不绕过验证码。

---

## 01　零门槛开场：你只需说“我想去旅游”

普通用户**不需要记忆任何命令、参数或规则模板**——只要用自然语言告诉 Agent 你想去旅游或查机票，Agent 会主动跳过你已说过的细节，在**一轮友好、清晰的编号反问**里把需要的条件问齐，再开始实时比价与出表：

| 反问项 | Agent 会帮你确认什么 | 不填时的默认策略 |
|---|---|---|
| 1. 查询方式 | 仅查这一次，还是建长期定时监控（自动 90 天切频与 45/30/25 天购票提醒） | 未明确要求定时时只查本次（无痕，不留长期任务） |
| 2. 路线、开口程与周边门户 | 出发地、目的地（可写机场、城市、国家或整个区域）、是否接受异地开口程，以及**是否愿将出发/抵达端扩展至周边洲际与高铁门户（如上海外附查 `HKG/ICN/XMN/CAN/PEK/PKX/HGH/NKG` 做高铁/廉航衔接）** | 城市自动展开合理客运机场；**周边门户扩池默认关闭**，仅明确同意时开启（`--expand-gateways` / `--expand-origin-gateways` / `--expand-dest-gateways`） |
| 3. 日期与时间底线 | 含年份的去程/返程日期窗口，以及最晚抵达时间（如“北京时间次日 09:00 前落地”） | 只写日期按出发地当地全天 |
| 4. **护照与现有签证** | **你持有哪国/哪地区的护照（支持双护照）？目前手里已经有哪些有效签证？**（如申根/美/加/英/日签；便于在每条航班旁精准备注过境与入境签提醒，绝不索要护照号） | 默认按中国内地普通护照（`CN`）+ 暂未持有额外签证标注提醒（`ANNOTATE_ONLY`） |
| 5. **是否需要计算托运行李额** & 中转/预算 | **明确询问是否需要计算/包含托运行李额**，以及能否接受多次中转/自转/顺路游玩、同行人数、舱等与心理目标价 | **不回复默认不需要托运行李额（`baggage: NONE`，极限背包客裸票 `TICKET_TOTAL` 最低价优先）**；1 成人、经济舱、人民币（CNY），同时在 Excel/HTML 提供可选“预估含 20kg 托运”参考与“零待核过境签最优 TOP5”/“含托运行李最优 TOP5” |
| 6. **上游接口更新检查（选填）** | 重新发起任务前询问是否需要先只读检查 Kiwi / Ryanair / Wizz Air 等接口是否有更新 | **不回复默认不检查，直接开查**；若**查票过程中顺带发现了接口变动**（如 `upstream_drift_alerts` 或页面改版），也会主动告知并询问是否要更新；无论何种方式发现变动均须等用户明确确认才改代码 |
| 7. **查票模式选择（三模式可选）** | ① **混合模式（规则 B · 默认）**：零 Key 39 城全区海选（3 次全欧雷达置顶 + 优先探明返程 + 动态前 16 城往返 + 精确多日日期窗）+ 外接真 Chrome 双源交叉认证 + L3 终核；② **纯浏览器直查兜底（规则 A）**：不走零 Key 聚合接口，Explore 往返+单程双图扫 15–25 城 + 深钻 Top 8–10 枢纽（Trip.com 重点压价前 6–8 城 + L3，约 12–18 分钟）；③ **双模式对照互相检验（A+B）**：连续稳态执行，合并 1 份总账并在简报/Excel/HTML 专设「A vs B 差异与交叉验真对照」 | **不回复默认走 ① 混合模式（规则 B，`search_mode: hybrid`）**；三种模式涉及浏览器前均须先过外接真 Chrome（`chrome_devtools` MCP，`list_pages` + “允许/Allow”，未开硬暂停、不回退 `webview_browser`）前置探活与 30s `dom_recipe.json` 选择器锁盘门禁 |

> 每条长期监控航线独立落地在 `<workspace>/monitors/<task_key>/`，历史数据以本地 **SQLite（11 张规范化表，含 `search_archive` 全量检索底表）为单一事实源**，每轮输出人类可读多表 `.xlsx`（首表 `精选方案速览` + 逐段 `分票明细` + 自动筛选 **`全量检索底表`**，支持右侧边栏直看），并可选自动同步至同一份 **Google Sheets** 及发送 **Gmail** 关键节点提醒。

### 进阶用户也可以一句话直接给全（选填）

```text
【仅查询 / 创建监控】｜【出发地】→【目的地】｜去程【年/月/日或窗口】
往返再写【返程日期或窗口】｜【护照国籍 + 已有签证】｜选填【最晚抵达、行李、预算、同步 Google Sheets】
```

### 可直接改写的口语示例

- **零门槛开场**：`我明年 2 月想去欧洲玩一周，帮我找便宜机票。`（Agent 立即在一轮编号反问中确认出发城市、具体日期、护照与现有签证、行李和预算后再开查。）
- **单程直给**：`仅查询｜欧洲任意城市 → 上海｜2027-10-06 当地出发｜北京时间 10 月 8 日 09:00 前抵沪｜中国内地护照（已有申根签、无英/美签）｜按出发机场列 TOP10。`
- **长期监控**：`帮我建上海 ⇄ 东京机票监控｜2027-04-30 22:00 后或 05-01 全天出发｜05-04 当地 18:00 后返程｜北京时间 05-05 09:00 前抵沪｜中国内地护照，已有日本签｜同步 Google Sheets 并开启邮件提醒。`
- **修改条件**：`把上述上海东京任务改为每人含 1 件 20 kg 托运行李，其余条件不变。`（先定位唯一 `task_key`，保留旧配置变更记录，再重置可比基准。）

### 工程分权原则（Antigravity 核心架构优势）

| 职责归属 | 负责内容 | 原因 |
|---|---|---|
| **确定性本地代码（Python）** | 三模式调度（`--search-mode hybrid\|browser_only\|dual_compare`）、零 API Key 多机场/大区预设（`EUROPE` **39 城**含 `ORY/GVA/LTN` + `EUROPE_CORE` 16 城速查 / `EUROPE_GATEWAYS` / `CN_HUBS` / `JP` / `UK` 等）、3 次全区广域雷达置顶 + **返程优先（同城合并）+ 去程主次分档（不合并保虹桥）+ 动态 Top-16 往返联程（`--max-roundtrip-hubs 16\|all`）** + 跨洲段 Ryanair/Wizz Air 空跑剪枝 + Kiwi 自适应令牌桶节流与 403/429 共享熔断器、精确多日日期窗口（`--depart-end`/`--return-end` **默认开启 `--per-day` 逐日独立查询**，窗口内每天独享完整 15 条配额、严防超标低价挤占，可选 `--no-per-day` 手动合并并自动剔除溢出日）、往返联程混合（`--include-roundtrip`）、开口程、Smart DIY3 三段拼接（`--smart-diy3`/`compose-diy3`）与可选出发端周边门户扩池（`--expand-origin-gateways`，默认关闭）、基准日 `D` 计算与 90 天门控、IANA 时区/UTC 严格边界过滤、`conditions_key` 规范化哈希、官方汇率拉取与 `Decimal` 精确换算、54 航司裸票托运加价参考估算（不改主榜 `TICKET_TOTAL`）、全球 40+ 多护照 ETA 矩阵与 199 国中国护照签证库（含 L3 `baggage_recheck_required` 中转行李非直挂自动升级预警）、代码共享物理同机对齐 + 双源交叉认证与幽灵缓存价自动离群预警（较他源低 ≥35% 且差价 ≥¥1,500 自动标红优先 L3 验真）、主榜 TOP10 + 双专题 TOP5 排名、SQLite 11 表事务读写（含 `search_archive` 全量底表）、历史交集/原币汇率归因/7天/30天/百分位与购票时机建议、`--lang en\|zh` 与 `--display-currency` 多币种可读 `.xlsx`（含 `全量检索底表` + 内嵌走势图）、零依赖单文件离线交互 HTML 看板（含 A vs B 双模式对照条）、标准 RFC 5545 `.ics` 日历导出、按需只读上游接口检查（`watch-upstream`）、可选脱敏 Webhook 与 `uvx`/本地零依赖 MCP Server（`flight-monitor-mcp`） | **39 城全区广域海选、返程优先防限流、全量检索底表留痕、自动防幽灵价与非直挂行李坑、零心算误差、100% 幂等可复现** |
| **浏览器与插件执行层** | **仅对本航班项目生效：全程强制固定走外接真 Chrome（`chrome_devtools` MCP）+ 同主模型（`Model: "inherit"`）子代理**（先过 `list_pages` + “允许/Allow”探活门禁〔未开硬暂停，不自动回退慢速 `webview_browser`〕及 Stage 2.0 30s `dom_recipe.json` 锁盘；并发 `≤ 2`，绝不触碰用户原有标签页，查完精准关闭本次查票相关标签页且不干扰其他工作）承担 **Google Flights 精准日期 `tfs=` 慢速稳查（Explore 往返+单程双地图作扩池雷达，规则 A 下扫 15–25 城并深钻 Top 8–10 枢纽）、Trip.com（亚洲/中国出发压价与行李直挂核查主力，且高量 L1/L2 与 L3 会话解耦）、航司官网直查以及最终入围方案的 L3 真实预订页终核与截图留证**；可选 `gsheets` CLI 同步云端总账、`gmail` CLI 或 Webhook 发关键节点提醒 | 混合模式（规则 B）兼顾全区广度与双源 L3 真实度，纯浏览器模式（规则 A）提供零聚合接口的独立兜底路径，双模式（A+B）可在同一总账内交叉验真 |
| **Antigravity Agent（LLM）** | 自然语言转配置、机场池与中转合理性审查、签证/证件政策核实、异常低价/分票逻辑研判、处理网站结构变更、生成面向人类的最终简报 | 把模型智能用在非结构化推理，而不是做机械算术 |

---

## 02　先固定航线和时间边界

> 目标是在本轮实际查过的范围内找出符合所有硬条件的最低完整价格。每条航线拥有独立目录与独立数据库，绝不继承旧行程的日期、目的、机场、证件、历史价格或账本标识。

### 明确请求和权限

- **优先顺序**　用户当前明确要求优先，其次为该航线 `config.yaml` 中已确认的配置，最后采用本版默认值。硬条件必须同时满足。偏好仅作标记，用户明确指定为必需时才过滤。
- **开场主动引导反问（含护照国籍、现有签证与是否需要计算行李额，配合极致低价原则）**　每次开启新旅途（`QUERY` 或新建 `MONITOR`）时，若用户尚未提供完整关键信息（路线、含年份日期窗口、**所持护照国家/地区与目前有效签证**、**是否需要计算托运行李额**与中转偏好等），Agent 须先在**一轮精炼的编号反问**中一次问齐缺失项（明确标出选填项默认策略：**不回复默认不需要托运行李额，按极限背包客裸票最低价优先**；绝不索要护照号或任何个人敏感证件号），并把护照与签证信息写入 `user_visas: {passport: "CN", held: [...], unsupported: [...]}`（支持多本护照如 `["CN", "US"]`）。默认采用 `visa_policy: ANNOTATE_ONLY`：即使航班途经当前无签证国家或需核实过境签，**仍保留在低价主榜上并在该条目后附简短签证提示**（如 `⚠过境需美国签(JFK)`、`⚠伦敦跨机场需英签(LHR→STN)`），避免误删极致低价；仅当用户明确要求硬剔除特定需签中转国时才切为 `HARD_FILTER`。
- **仅查询**　查一次并返回本轮简报，不建 `sidecar.json` 定时自动化，不写长期监控账本（除非用户要求导出当次 `.xlsx`）。修改、暂停、恢复、停止通过 `flight_cli.py update / pause / resume / stop` 按 `task_key` 定位唯一任务执行并自动记入配置审计日志。
- **缺失信息**　只追问影响结果或执行的字段。无法确定年份、往返缺回程、只有落地截止而无可界定的出发范围时，先给出可选方案确认。绝不把“左右”“晚上”擅自写成硬边界。

### 统一时间（由 `zoneinfo` 确定性校验）

| 情形 | 判断方法（代码强校验） |
|---|---|
| 当地时间 | 起飞与抵达各用所在机场当地时间，用户指定截止时间按其指定 IANA 时区判断。统一转 UTC 时间戳校验每段先后顺序与最小衔接时间（MCT）。 |
| 严格边界 | “22:00 后”取 `>`，“09:00 前”取 `<`。“起”“不早于”取 `≥`，“最晚”“不晚于”取 `≤`。存在语义歧义先向用户澄清。 |
| 多个窗口 | 拆分为独立 `departure_windows[]` 数组逐项求并集。跨日、夏令时（DST）、国际日期变更线和异地返回全部交由 IANA 时区库计算。 |
| 开口程及多城 | 逐段保存起点、终点、出发窗口、抵达限制、必访点、先后顺序和最短停留，地面衔接计入最小缓冲约束。 |

### 固定比较条件

将出发/目的范围、每段日期与硬截止、人数与年龄类型、舱等、行李、转机策略、签证策略、必访点、价格口径、销售市场（POS）及购买资格序列化后生成稳定 `conditions_key`（如规范化 JSON + SHA-256 短哈希），连同原始配置写入 `config.yaml` 与 SQLite `task_config_history` 表。硬条件变更时自动写入一条新版本配置记录（含新旧值、生效时间与原因），同时切分历史可比基准。

---

## 03　本地原生调度、门控切频与三次购票提醒

> 完美 100% 还原原版调度语义：出发前 90 天外每日 08:00 实查；进入 90 天内（含第 90 天）每 8 小时（00:00、08:00、16:00）实查；进入 45、30、25 天内各触发一次不可遗漏的购票提醒。

### 倒计时与确定性门控排程（单 Sidecar 零浪费架构）

用首个允许的去程出发日作为基准日 `anchor_date`（多机场跨时区取最早允许出发 UTC 时刻对应的出发机场当地日期与 IANA 时区，创建时冻结）。`D` 为该日期减去同一时区今天的日历日差。

在 Antigravity 中，每条监控航线仅需 **1 个**内置定时 Sidecar（`<configDir>/sidecars/flight-monitor-<task_key>/sidecar.json`，`"builtin": "schedule"`），统一配置为：
`CRON_TZ=Asia/Shanghai 0 0,8,16 * * *`

每次触发时，先执行轻量确定性门控（Gate）判断，决定本轮行为：

| 距离出发 D / 任务状态 | 触发时点（北京时间） | 执行动作 |
|---|---|---|
| `D > 90` | `08:00` | **执行完整查票、入账与导出** |
| `D > 90` | `00:00`、`16:00` | **门控静默跳过**：不建 `run_id`、不发查票请求、不写比价轮次、不发重复通知 |
| `0 ≤ D ≤ 90` | `00:00`、`08:00`、`16:00` | **全部实查**（自动按基准时区第 90 天零点换算北京时间无缝切换，无需人工改 Cron） |
| 首个出发日已过，仍有有效窗口 | 每 8 小时 | 仅查询未过期窗口，不重置倒计时基准 |
| `task_state == PAUSED` | 任意触发 | **门控返回 `PAUSED`**：静默跳过查票，直至执行 `resume` 恢复 `ACTIVE` |
| 命中 `min_cooldown_minutes` 防风控冷却 | 定时触发 | **门控返回 `COOLDOWN_SKIP`**：距上轮不足最小冷却分钟数（测试推荐 ≥ 20–30 分钟）时跳过，防止高频触发反爬 |
| 已购票、取消、到停止时间或全部窗口失效 | 任意触发 | **停止查票**：锁定本地状态为 `STOPPED`，首次触发输出提醒用户禁用 Sidecar，此后门控静默退出，完整保留历史数据 |

> **运行前提说明**：Antigravity 定时 Sidecar 运行在用户本机；若电脑休眠/关机导致错过时点，开机恢复后在下一次有效轮次执行，并在 `覆盖与异常` 表记录漏跑时段（不伪造历史轮次）。

### 到点即提醒，独立于票价（原子去重 + 多通道推送）

| 首次满足 | 简报置顶与邮件主题提醒 |
|---|---|
| `D ≤ 45` | 距出发已进入 45 天内。请尽快确认行程、行李和证件，合适就尽快买票。 |
| `D ≤ 30` | 距出发已进入 30 天内。请优先复核最低价和可接受的备选，尽快买票。 |
| `D ≤ 25` | 距出发已进入 25 天内。请尽快核实最终支付价和衔接，尽快完成购票。 |

- **原子级去重**：以 SQLite `reminders` 表的唯一约束 `(task_key, anchor_date, threshold)` 实现绝对幂等。首次启动、休眠恢复或漏跑若跨多档，仅发送当前最紧迫一档，早期档自动写为 `SKIPPED_BY_LATER_THRESHOLD`。已确认发送不重发，发送失败下轮自动补发。改期才重算基准日。
- **独立触发**：到档时，即使设为“仅重要变化”、报价为空、来源遇验证码受阻或云端同步失败，仍须置顶输出提醒并写明剩余天数、本轮可用最低价、核验等级和链接（缺价写暂无可靠报价）。
- **多通道推送（可选）**：若用户已授权 `gmail` 插件，可在触发 45/30/25 天节点、跌破目标价或发生严重故障时，自动发送一封包含关键摘要与直链的提醒邮件，并把 Gmail Message ID 回填至 `reminders` 表。提醒绝不代表预计涨价，也不授权购票。

---

## 04　确定性汇率快照引擎

> 每轮开始前由本地 Python 脚本直取权威汇率并落库，用高精度 `Decimal` 统一换算，彻底消除大模型心算或抄错位数的风险。

### 每轮开始前（代码自动抓取与容灾）

1. 预取 `CNY`（系数 `1`）、`HKD`、`USD`、`EUR` 及航线起终点当地币种。
2. 按下列顺序自动抓取并保留原始响应体至 `evidence/<run_id>/fx/`：
   - **主源 1**：[中国货币网 · 人民币汇率中间价](https://www.chinamoney.com.cn/chinese/bkccpr/)（核对日期、方向与单位，支持其公开数据接口；若返回空/无数值立即降级）。
   - **主源 2（交叉高稳定备份）**：[欧洲央行 · 欧元参考汇率](https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html)（优先抓取官方结构化 `eurofxref-daily.xml`，取同一发布日、同一表内的 `CNY` 与目标币种交叉换算，抗改版能力极强）。
   - **备用源 3**：[中国银行 · 外汇牌价](https://www.boc.cn/sourcedb/whpj/)（取可核实单位的中行折算价，程序显式按每 100 单位 ÷ 100 校验，防止百倍误差）。
3. **单一系数与一致性**：每轮每币种只用 1 个统一换算系数 `R`（每 1 单位外币折合 CNY）；查票中新遇未预取币种立即补抓，中途若替换汇率源则触发全轮报价重算。休市日采用当轮核实的最近官方发布值并标注发布日；绝不沿用无法核验时效的过期缓存。全部汇率故障时仍继续查票，外币仅列原币候补。

### 换算与结算核对规则

- 直接报价 `q` 单位外币 = `r` CNY → `R = r / q`（`Decimal` 高精度）；反向报价取倒数；欧元交叉 `R = rate(EUR→CNY) / rate(EUR→目标币)`。
- 平台已有同条件 CNY 实付总价直接采用；若页面仅给 CNY 估值但结算页以当地外币扣款，强制按真实结算外币 × `R` 换算，杜绝二次折算。严禁凭 `$` 符号猜币种，必须读取 ISO 4217 币种代码。
- 完整落库原价、ISO 币种、汇率来源与链接、报价单位/方向、数据日期、获取时间、换算路径、高精度系数与人民币结果（原始精度排序，展示到分）。

---

## 05　三层多源票价漏斗、浏览器核价与反爬熔断

> **为什么采用“三层多源漏斗 + 本地脚本分权”架构？** 借助结构化 URL 编排、隔离的浏览器自动化（示例工作流通过独立 `browser` 子代理执行，不干扰日常浏览）与本地确定性计算，既可以把 **Google Flights** 作为全球航线的主力底座，又能并行补齐 **Trip.com**（亚洲/区域与免费托运优势）和 **Kiwi / 航司官网**（跨航司分票与直营核价），并进入真实预订页完成含行李实付终核（`BOOKING_CHECKED`）。

### 三层票价来源优先级

| 层级 | 来源 | 定位与职责 | Antigravity 执行手段 |
|---|---|---|---|
| **L0 外接真 Chrome 前置探活与选择器锁盘门禁（强制前置 · 不回退 `webview_browser`）** | **外接真 Chrome（`chrome_devtools` MCP，`Model: "inherit"`）** | **先探活锁盘、后开跑**：启动任何完整比价流程前，**固定走外接真 Chrome（`chrome_devtools` MCP），不保留自动回退内置慢速 `webview_browser`**——先调 `list_pages` 等用户在 `chrome://inspect/#remote-debugging` 点击“允许（Allow）”，若未开启远程调试则**硬暂停任务**直至用户开启回复；连通后全任务仅执行 1 次约 30 秒 DOM 选择器探针（1 页 GF + 1 页 Trip.com）锁定 `dom_recipe.json`，杜绝冷启摸索与因连接超时遗漏 Google Flights / Trip.com。 | 1 路同主模型子代理完成 `list_pages` 探活与 `dom_recipe.json` 锁盘；未开远程调试直接硬暂停提示用户，确认后无缝续跑。 |
| **L0/L1 零 API Key 广域海选（混合 B / 双模式默认 `--providers fast`）** | **Kiwi（官方零 Key MCP 原生 `adults_hold_bags` / `max_sector_stopovers` / `select_airlines`，支持无状态会话复用 `kiwi_session_mode: shared\|stateless\|per_call` 跳过重复 `initialize`、纯传输层瞬断单次退避重试〔绝不重试 403/429/CAPTCHA〕、自适应令牌桶节流与 403/429 共享熔断器）**<br>**Ryanair / Wizz Air（跨洲段自动航网剪枝跳过空跑，仅欧洲/地中海/中东及 `--smart-diy3` 短驳调用）** | 无需打开浏览器、0 拦截，单日/`--no-per-day` 约 60–90 秒（`EUROPE_CORE` 16 城约 35–50 秒），全欧 39 城多日默认 `--per-day` 逐日独立查约 4–8 分钟（自动启用令牌桶节流，Phase 2 往返聚焦实测低价日 + 合并兜底防笛卡尔积爆炸）；按「全区雷达置顶 → 优先探明 39 城返程（同城合并）→ 去程主机场全 39 城+次机场动态前 12（不合并保虹桥）→ 动态前 16 城往返联程（`--max-roundtrip-hubs 16\|all`）」扫遍整片区域的低价单程、往返联程整票（`--include-roundtrip`）、精确多日日期窗口（`--depart-end`/`--return-end` **默认开启 `--per-day` 逐日独立查询**，每天独享完整 15 条配额，可选 `--no-per-day` 手动合并并剔除溢出日）、异地开口程、Smart DIY3 三票候选及可选出发端周边门户（`--expand-origin-gateways`，**默认关闭**），同时全量归档无截断 `raw_search_records` 并按 TOP5 实际最低价日期自动产出精准 `browser_verification_plan`（含往返+单程双 Explore 雷达与 **Branch-and-Bound 多日条件回退规则**）。欧系 OTA 溢价高且偶发缓存幽灵价，绝不单独定案。 | `.\fcli.ps1 search --search-mode hybrid\|browser_only\|dual_compare --providers fast`（`browser_only` 零网络秒出规则 A 执行计划）；仅当用户发起任务前明确要求时，才只读跑 `watch-upstream --check-github`（不回复默认不检查）。 |
| **L1 浏览器慢速稳查双主源（三模式共用 + 幽灵价预警 + 多日零漏查铁律）** | **P0a · Google Flights（`browser` 子代理慢速稳查精准日期 `tfs=`）**<br>**P0b · Trip.com（亚洲/中国出发压价与行李直挂主力）** | **支持三模式、多日分支定界零漏查与自动双源认证**：① **多日窗口 Valid-vs-Valid 分支定界回退 + Trip.com 零遗漏硬约束**：先读 Date Grid / 7 天价格条获取窗内每日表面起价 `H(day)`，按 `H(day)` 升序核查硬约束得当前合规最低价 `V_best`，**只要窗内仍有未查日期满足 `H(other) < V_best` 必须强制切去逐日核查**，直到所有未查日均 `≥ V_best` 方可停止；**Trip.com 每次切城/切日读裸票最低价前必须核验/取消勾选 `Nonstop`（仅直飞）与 `Checked baggage`（含托运）全部筛选并在读完托运价后立即复位；≤4 天短窗口强制逐日点开全部日期（防止 7 日条过期缓存高出实价 ¥480–¥1,400），遇 `View` 无价日或置顶跨机场卡片同样严禁凭顶条跳日，必须逐日点开并下滚主列表确认本机场最低价；L1/L2/L3 一律取成人标准舱（Standard Adult），严禁将 `Student/Youth` 受限学生特惠价混入成人榜**；② **Google Flights** 由真实 Chrome 正常会话打开精准日期 `tfs=` 稳查（**Explore 往返+单程双地图**作扩池雷达，规则 A 下 2 页扫 15–25 城并深钻 Top 8–10 枢纽，显式指定城市则全量直查）；③ **Trip.com** 深度覆盖中资/亚太航司直连价、免费托运与行李直挂规则（规则 A 聚焦压价前 6–8 城）；④ **代码共享物理同机对齐 + 幽灵价预警**：引擎自动按物理航段对齐代码共享（如 `FM870` ≈ `MU8640`），打标 `✓双源认证(...)` / `⚠仅单源(...)`，对单源较他源低 **≥35% 且差价 ≥¥1,500** 的异常低价自动标红 `⚠疑似幽灵缓存价(...)` 列为 L3 首核验真。 | 由外接真 Chrome（`chrome_devtools` MCP，`Model: "inherit"`）同主模型子代理复用 `dom_recipe.json` 单脚本稳查 `browser_verification_plan` / `browser_only_plan`；双模式（`dual_compare`）连续稳态执行，合并输出 1 份总账并展示 A vs B 对照摘要。 |
| **L2 廉航与分票扩展层（P1 按需展开）** | **P1a · Kiwi**<br>**P1b · 航司官网直查（含 Ryanair / Wizz Air 等）** | 专攻 Google Flights 盲区：<br>• Kiwi 挖掘跨航司/跨机场 `DIY2 / DIY3` 虚拟联程中转点；<br>• 航司官网补本土超廉航直营与 L3 直出核价（如阿提哈德、卡塔尔、国泰、春秋 `ch.com`、乐桃、Ryanair、Wizz Air 等）；<br>• *Skyscanner* 因 PerimeterX 对自动化会话持续复弹，降级为**人工参考直链**（默认 `market=US&locale=en-US&currency=USD` 防跳天巡，不计入自动巡检分母）。 | Ryanair / Wizz Air 优先秒查接口（跨洲段自动跳过空跑），其余航司官网由 `browser` 子代理直查；Kiwi 发现低价中转线索后，逐票核实完整含税单程价与 L3 预订页总价。 |
| **L3 预订页终核层（浏览器终核闭环 + 会话解耦 + 非直挂行李上报）** | **航司官网优先 → Kiwi 原生短链 → 全新/冷却后的 Trip.com 会话** | **真正达成 `BOOKING_CHECKED`**：核实最终含税价、托运/手提行李加价、强制支付手续费、真实扣款币种，以及**中转行李是否直挂**（若检出需提取重挂，标注 `baggage_recheck_required: true` 触发签证引擎自动升级为 `⚠中转行李非直挂·若托运需核实过境/入境签(...)`）；**严禁在 Trip.com 连续执行 >24 次 L1/L2 搜索后的同一会话紧接着点 `Select/Book` 进 L3 结账**，防反爬滑块熔断 | 将 `browser` 子代理集中在暂列 TOP3、幽灵价预警项、异常低价及全部分票组合的真实预订流程，优先走航司官网或 Kiwi 原生短链（如需 Trip.com L3 须用全新/冷却后会话），选定所需行李档位，**严格停在填写乘客/付款前一步的最终总价页**，保存截图压缩 WebP 至 `evidence/<run_id>/`。 |
| **禁用 / 仅线索** | FlightFinder、Skypicker、价格日历缓存、搜索引擎静态起价摘要 | 禁止入榜 | 仅可作为探索方向标 `INDICATIVE`，绝不计入有效覆盖或正式排名。 |

### 浏览器选型、防超时快速回退与反爬熔断规范（铁律）

1. **浏览器启动探活、标签页隔离与截图规范（仅对本航班项目生效）**：
   - **唯一执行驱动（外接真 Chrome 强固定 · 禁用无头聚合与慢速内置回退）**：在本工作区（`flight-monitor`）内，全部 L1/L2/L3 实时查票（Google Flights、Trip.com、Kiwi、航司官网）与 L3 预订页核价**强制固定走外接真 Chrome（`chrome_devtools` MCP）**且子代理模型**严格继承主模型（`Model: "inherit"`，严禁降级 `flash`）**，**不保留自动回退内置 `webview_browser`**（未开启远程调试则硬暂停等待用户开启），亦禁用无头 `agent-browser` 跑三家聚合站；仅操作自身 `new_page` 建出的 `pageId` 白名单，严禁触碰用户原有标签页；
   - **Stage 2.0 探活锁盘 `dom_recipe.json` + 单脚本批跑 + 并发上限 `≤ 2`**：首轮先由 1 路同主模型子代理完成 `list_pages` + Allow 握手，并**全任务仅做 1 次约 30 秒 DOM 选择器实测探针**锁定 `dom_recipe.json`（规范层保留 WAI-ARIA 语义基线与快速提示，实测页锁定 `li.pIav2d` / `.result-item.J_FlightItem` 等），后续波次均按 **`1 页 = 1 navigate_page + 1 聚合 evaluate_script`** 批跑并控单波精简返回 `<22 KB`（短链 ref 由主代理补全落盘）；确认连通后再放行第 2 路，严格并发上限 `≤ 2`；**先由 `≤2` 路错峰完成全部 Google Flights 三档批次（全量 300 卡计数零打折 + 四类独立并集必展开准则：① `≤ max(V_best×1.6, 零签证基准×1.4)` 各航司最低〔不设额外航司数上限〕、② 每城每日最便宜 1 条、③ 最便宜 1 条 `SINGLE`、④ 每城每日最便宜 1 条无签证风险票〔无条件与前三类取并集〕），待 GF 全波落盘并运行 `plan-trip-shortlist` 后再执行后置精准 Trip.com**；
   - **广度核查、GF 三档分编、后置精准 Trip.com（≤20 城 / ≤70 次视图）与 L1/L2–L3 解耦**：保持 Google Flights 与 Trip.com 大范围多枢纽高质量核验；Google Flights 多机场查询直开预附 `&tfu=EgoIABABGAAgAigB` 直链，按**三档分编**（**Tier 1 超大枢纽 ≤2 城/批**、**Tier 2 主流核心 ≤3 城/批**〔含 `EDI/OTP/OPO/NAP/BEG/SAW` 等中高流量枢纽〕、**Tier 3 次级廉航独立 ≤3 城/批**〔如 `LTN/STN/BGY/ORY/SOF/HHN/WMI/TRF/TSF/CRL`〕，严禁混编）+ 城市实体名从源头消除 300 卡上限饿死，同时保留 `≥295` 卡且单机场 `≤10` 卡补查双保险（单机场补查若真实返回 HTTP 200 `"No options matching your search"` / `total_cards: 0`，须在 `gf_batch_card_counts` 标 **`"no_flights_confirmed": true`** 以便 `--strict-wave-gate` 干净闭环）；**GF 全波完成后执行 `.\fcli.ps1 plan-trip-shortlist` 生成后置精准 Trip.com 计划**（优先级 `(Kiwi+GF) Top-30 枢纽 → 剩余 EUROPE_CORE`，大区自动剔除非显式次级纯廉航 `HHN/BGY/LTN/STN/TRF/WMI/TSF/CRL`，硬控 **`≤20 城` 且 `≤70 次视图`**、每波 3–4 城，单干线接驳 ≤3；打开深链短名单前**建议先轻度访问一次 `https://www.trip.com/flights/` 首页预热**，遇任何 CAPTCHA 仍严格零绕过）；L1/L2 多城核价仅读取实时航班价与行李条款，**同一会话在 Trip.com 连续查完 >24 次 L1/L2 后严禁立刻点 `Select/Book` 进 L3 结账**；最终 TOP 方案 L3 终核严格按 **`航司官网直查（同样只认成人标准无限制经济舱、剔除 55+ 老年团/学生/青年受限价）→ Kiwi 原生短链 → 全新或冷却后的 Trip.com 会话`** 顺位执行，航司官网交替穿插且同航司间隔 ≥8–10 秒，遇国内站强登录改切国际站（`en-ww`/`global.*`）并如实记录外币 POS 换算，彻底禁用 Google Flights `/travel/clk/f` 跳转；
   - **严禁对 `busy`/报错页截图 + 非验证码瞬时超时 1 次退避重试**：**严禁对处于 `busy` 加载中或网络报错的页面调用 `take_screenshot`**；非验证码的纯瞬时网络/页面超时保留 **1 次退避重试（15–30s）**，仍失败记 `TIMEOUT_RETRY_EXHAUSTED` 如实披露；
   - **L3 单标签页复用（低内存规范）、弹窗即关与无参全页截图压缩**：进入 L3 预订页核价前**先关闭中间搜索标签页**，每个子代理串行 L3 核验多个方案时**仅复用 1 个标签页（`pageId`）**，**Trip.com 等点 `Book` 新弹出的结算标签页每完成 1 项 L3 截图后立即关闭再核下一项**，避免 Chrome 同时挂 5–9 个结算页吃满内存；单次 L3 核价须确保每条需标 `BOOKING_CHECKED` 的行程均有独立落盘截图文件，外接 Chrome DevTools 调 `take_screenshot(fullPage=true)` 勿传工作区外 `filePath`（省略 `filePath` 取返回的默认临时路径或 `.system_generated/steps/<N>/media_0.png`，由主 Agent 校验非空拷贝至 `evidence/<run_id>/`），交付前执行 `.\fcli.ps1 compress-evidence monitors/<task_key>/evidence/<run_id> --in-place`；
   - **短波次重置子代理上下文 + `wave_audit` 首键置顶 + 立即落盘 + 缺口门禁**：按 **多日窗 GF ≤2 批（≤8–9 页，单日 ≤3 批）**、**后置 Trip.com 3–4 城/波**、**L3 1–2 条/波**切分短波次重置子代理 LLM 上下文，每波 JSON 须将 `wave_audit` 置顶为首键（`dynamic_leads` 仅放机器可解析单元键，自由备注放 `notes`），严格满足 5 条硬门禁：① 单机场多日窗原子不拆（纯 `EXPLORE` 雷达波与全终态阻断空查波自动豁免防死锁）；② 每波原始 JSON 立即落盘 `wave_01_gf.json` / `wave_01_trip.json` / `wave_01_l3.json`（GF 完成后经 `plan-trip-shortlist --base <search.json> --extra wave_*_gf.json` 生成后置 Trip.com 清单），并经 `.\fcli.ps1 merge-quotes --base <search.json> --extra wave_*.json --align-schedule-from-base --require-wave-audit --strict-wave-gate --output <merged.json>` 校验零阻断缺口与跨波真实时刻对齐（注：`TRIP_BUDGET_EXCEEDED`、`TIMEOUT_RETRY_LIMIT_EXCEEDED` 与跨波 `CAPTCHA` 重查检查降级为非阻断 `hygiene_warnings` / 披露提示防合账死锁，AI 运行时仍严格零绕过 CAPTCHA）；③ 保留次优合规候选；④ L1/L2 与 L3 分波且 L3 即时收图核验；⑤ 主代理维护跨波航司 ≥8–10s 冷却账本，严禁换波重试真 CAPTCHA（`LOGIN_WALL` 切国际站 POS 正常放行）；
   - **查票收尾精准关闭本次相关标签页与子代理**：全部 L1/L2/L3 实时抓取与 L3 截图复制落盘完成后，**仅按 `pageId` 白名单关闭本次查票 `browser` 子代理自身新开的航班标签页，并按精确会话 ID 清理对应的 `browser` 子代理**（严禁使用 `kill_all` 或触碰用户原有标签页及其他无关工作）；
2. **CAPTCHA 反爬熔断与登录墙区分处理（严禁绕过）**：
   - **真 CAPTCHA / 人机验证 / 反爬挑战**：任何站点若弹出 Cloudflare Turnstile、reCAPTCHA、hCaptcha、PerimeterX、DataDome、滑块/点选验证码或明确反爬拦截，**严禁破解、自动点击通过、等待消解或换波重试**；立即将该来源的该统计单元标记为 `BLOCKED_BY_CAPTCHA`（或 `BLOCKED_BY_WAF`），靠其余未受阻来源完成并如实披露缺口、人工直链及前轮只读参考（**严禁把旧价混入本轮主榜或本轮最低价**）。
   - **国内站登录墙（非 CAPTCHA）**：标记为 `BLOCKED_BY_LOGIN_WALL`（不混标为 `BLOCKED_BY_CAPTCHA`），严禁填账号/密码绕过登录墙，允许直接切换至免登国际站 POS（如 `en-ww`/`global.*`）并如实记录外币结算口径（不触发 `CAPTCHA_RETRY_FORBIDDEN`）。
   - **普通 HTTP 403 / 429（无 CAPTCHA 证据）**：普通 403 标记 `BLOCKED_BY_ACCESS_DENIED`，429 标记 `RATE_LIMITED`（不混标为 `BLOCKED_BY_CAPTCHA` 或 `BLOCKED_BY_LOGIN_WALL`），按熔断策略停止该源并如实披露。
   - **纯瞬时网络/页面超时（`TIMEOUT` / `NETWORK_RESET`）**：保留最多 **1 次退避重试（15–30s）**，仍失败记 `TIMEOUT_RETRY_EXHAUSTED` 如实披露。
3. **隐私与外泄红线**：绝不将用户证件号码、护照扫描件、银行卡信息或本机隐私目录写入任何网页表单或外发工具。

### 机场池、并发批处理与 24 小时全池计划

按合理商业客运机场建立独立机场池并落库 `airport_pool`（记录 IATA、地区、来源、更新时间、优先级与排除原因；未核实标 `POOL_UNVERIFIED`）。

| 模式 | 计划 |
|---|---|
| `SMART`（默认） | 每轮必查用户指定机场 + 重点枢纽 + 临期缺口 + 历史低价热点，其余机场按 24 小时周期滚动覆盖。公式：`本轮至少补查数 = ceil(剩余缺口 ÷ 剩余轮数含本轮)`（如剩 23 项、剩 2 轮 → 安排 ≥ 12 项）。一天仅 1 轮（`D > 90`）时，全池排入该轮。 |
| `FULL` | 每轮全池扫描，禁止轮换代替。大机场池（如 ≥ 15 个机场）可通过 `run_workflow` 或并发子代理按 5–8 个机场分片并行扫描以缩短耗时并隔离单点失败。 |
| 可选支线 | 基础路线与顺路游分开记覆盖，共用价格榜。先保主线与强制项，支线不得永久漏查。 |

### 什么算作有效覆盖

最小统计单元：`来源 × 航向或购买结构 × 实际起飞机场 × 目的机场范围 × 日期条件`（往返核对日期组合）。仅本轮明确命中请求条件的有效响应或可靠无票证据计入；城市聚合结果不自动覆盖全机场；灵活日期未覆盖全窗须分日补查或标 `DATE_PARTIAL`；失败、验证码拦截、缓存与未返回不计入，分母不变。逐源落库：`计划 / 尝试 / 响应 / 有价 / 无票 / 验证码拦截 / 失败 / 未查 / 可比 / 入榜`，并分列 L1 双源交集覆盖与 24h 周期累计去重进度。

---

## 06　联程、分票、算法剪枝与顺路游玩

> 可以组合多平台、不同航司、不同机场或隔夜路线。每一张独立机票都必须有本轮实查价格、时刻和来源，全部衔接成立后才能参与整程排名。

### 分配本轮查询能力

| 工作 | 初始占比 | 搜索与剪枝方法 |
|---|---|---|
| L1 常规路线与双主源基础覆盖 | **45%** | Google Flights + Trip.com 覆盖直飞、联程、整套往返、各向单程与跨卖方拼接。 |
| L2 廉航补盲与两张独立票 DIY2 | **25%** | 由 Agent 基于 L1 单段价格构建价格下界并筛选有竞争力的中转点，调用 Kiwi / Google Flights / 官网实查配对，再交由本地脚本做 UTC 衔接与总价确定性校验。 |
| L2 三票 DIY3、跨机场与顺路游 | **10%** | 仅当 `已知首末段价格下界 < 当前 TOP5 门槛` 且衔接充足时动态展开，避免无意义盲搜。 |
| L3 预订页重点终核（`BOOKING_CHECKED`） | **20%** | 集中将暂列 TOP3、异常低价、存在行李/币种疑问的报价及全部入榜分票组合推至结算前一步核价留证。 |

> 比例为弹性预算。强制机场、临期缺口和影响榜首的 L3 核价永远优先，不得为凑比例跳过用户硬条件。

### 建立完整行程与衔接核查

1. **完整结构**：单程查单向全程；往返同时查整套往返与双单程（允许不同卖方），保留两套证据；开口程与多城覆盖全部必需段。报价冲突标 `QUOTE_CONFLICT`，先核对人数、计价单位与税费，禁止除以二。
2. **分票计数**：DIY2/DIY3 指独立出票张数（一票可含多段）。缺价绝不按零计，一票多段绝不重复累加。
3. **顺路游玩**：分别查常规路线、顺路前置、顺路后置及多站组合，完整总价同榜并单列相对基础路线的差额。
4. **程序化衔接校验**：脚本按实际机场、航站楼、承运航班号、当地起降与 UTC 计算精确中转时长，结合是否跨航站楼/跨机场、非联程重托入境、夜间交通停运、值机截止与安检缓冲做红黄绿三级判定——明显赶不上自动剔除，临界值标“缓冲待核验”，分票强制附加误机无保障与后续票售罄风险提示。可玩时间仅在用户允许且扣除全套出入境与往返市区耗时后仍充足时标注。

---

## 07　总价、核验等级与排名

> 先代码硬过滤，再按统一口径排序。严格分列“搜索最低价”与“预订页已核最低价（附截图证据）”。任何报价均可能变动，购票前仍须本人确认。

### 计算整程费用

- **`TICKET_TOTAL`（默认且为最高排序优先级）**：全部独立机票含税总价 + 未包含的已知必付费用 + 用户所需行李费（全体旅客合计，每票每项只计一次，不强加未要求的可选选座/保险或默认托运行李双榜，始终以极致低价优先）。
- **`EXECUTABLE_TOTAL`（可选）**：叠加已核实的必要跨机场交通、过夜住宿及其他必需开支；默认榜外同步给出该口径最优方案，未知项只列已知小计+未知项，严禁按零补齐，估算额单列。
- **行李、资格与全球 40+ 多护照 / 199 国自动签证策略**：逐票列明随身/手提/托运件数、尺寸、重量与含否，未知不推定含；不回复默认不需要计算托运行李额（`baggage: NONE`，极限背包客裸票 `TICKET_TOTAL` 优先），同时由 54 家航司静态参考库（`assets/airline_baggage_fees.min.json`）在 Excel O–P 列与 HTML 可选开关中附注透明的「预估加 1×20–23kg 托运」参考价（绝不改写主榜 `TICKET_TOTAL`）；若用户明确要求托运行李但费用未核实时放候补；会员/学生/特定银行卡/优惠码仅在确认资格时纳入。**签证默认按 `ANNOTATE_ONLY` 执行**：根据开场确认的 `user_visas`（`passport` 所持护照国家/地区支持单/双护照，`held` 已有有效签证支持国家码及 `SCHENGEN`，`unsupported` 明确不想经过的需签国），自动把护照所属国（含申根国护照覆盖 29 个申根国）与已有签证视作已覆盖免打标；对中国内地普通护照（默认 `CN`），由内置 **199 国中国普通护照签证库（`assets/cn_passport_visa_policy.json`，2026-12 校准，默认封闭）** 自动覆盖**全球所有需签/电子签/落地签国家与地区**（包括直连过境、自转入境、跨机场、跨国换场、境内中转、非申根行程双申根中转，以及所有需签目的地与多签区开口程；同时准确识别 2026 互免/免签枢纽如土耳其、俄罗斯、巴西、阿联酋、卡塔尔、新马泰、哈/乌、塞尔维亚/波黑/阿尔巴尼亚、香港/澳门 7 天过境免签及菲律宾 MNL·CEB / 韩国 CJU 限口岸免签）；对美/英/加/澳/新/港澳台/日/韩/欧盟申根+爱尔兰等 **40+ 国际护照**，由内置 **`assets/multi_passport_visa_policy.min.json`（11 组配置，含 ESTA / UK ETA / eTA / K-ETA / ETIAS 与各国免签/电子签规则）** 精准判别，未收录护照仍默认封闭输出诚实的按所持护照核签提示（绝不误套中国护照规则）。全部提示按机场码智能去重生成 `visa_note`，**保留在低价榜上并附简短签证提示**（写入 `精选方案速览`、`TOP10历史`、`专题TOP5历史`、`TOP5历史`、`候选报价` 及简报），避免误删极致低价；仅当用户明确要求严格剔除无签证中转国时设为 `visa_policy: HARD_FILTER` + `excluded_transit_countries`（如 `["US"]` 或 `["CA"]`，此时未确认免签的行程需在入库 JSON 显式标 `visa_status: "OK"` 才放行，其余仅因签证被剔除的合格行程不计入航班/有效报价数量，保留折合 CNY 并在 `候选报价` 与 `精选方案速览` 底部打标「如果有签证可备选」）；绝不收集证件号。
- **跨时区区域出发与程序化中转校验**：区域型多时区航段（如 `EUROPE -> PVG`）支持在 `departure_windows` 配置 `tz: "LOCAL"`，由代码自动按实际起飞机场 IANA 时区校验；脚本同步校验段间 UTC 中转时长（同机场联程 `< 45m`、自转 `< 120m`、跨机场自转 `< 180m` 自动红灯剔除）。
- **高频测试与子小时排程幂等**：`gate` 默认按小时整点生成 `run_id`（适配 00/08/16 生产排程）；当配置 `schedule.slot_granularity_minutes`、`*/N` 分钟 cron 或 `--slot-minutes` 时，按对应分钟粒度向下取整生成 `run_id`，避免同小时内多次巡检发生 `run_id` 碰撞覆盖。
- **正反向大区对称优化、周边高铁/洲际门户扩展、一键重排与确定性合并（Rev 16–24）**：① 正/反向大区单程（如 `PVG,SHA → EUROPE` 与 `EUROPE → PVG,SHA`）均对称自动触发 3 次全区黑马雷达置顶及双向周边洲际与 1h 高铁门户扩展（`--expand-gateways` / `--expand-origin-gateways` / `--expand-dest-gateways`，上海 `PVG/SHA` 覆盖 `HKG/ICN/XMN/CAN/PEK/PKX/HGH/NKG` 8 城，其中 `HGH/NKG` 跳过无效航空接驳直接走高铁参考、`PEK/PKX` 高铁与航空择优并严格校验 `depart_after_utc`/`arr_cutoff_utc` + 高铁耗时 + 缓冲 + **中国高铁真实运营发车窗**（长途 `≥180m` `06:30–19:30` / 短途 `<180m` `06:00–22:30` `Asia/Shanghai`，停运时段标 `RAIL_OUTSIDE_OPERATING_HOURS` 而不丢弃可行航空方案），绝不把周边门户拼进大区主池引发 705 次笛卡尔积爆炸，简报/Excel/HTML 最多展示 8 城含 `[高铁]`/`[HSR]` 标识）；② 跨航司代码共享（如 `FM870` ≈ `MU8640`）在主榜/专题榜去重与 L3 挂接阶段按**物理同机键**自动合并；③ 新增 `EXCLUDE_ONLY` 策略与 `.\fcli.ps1 rerank --exclude-countries DZ --exclude-airports ALG` 3 秒快照重排（只剔除指定项、保留其余 199 国签证提醒）；④ 新增 `.\fcli.ps1 merge-quotes` 确定性跨源合并工具（含安全兼容层：扁平 `legs` 自动转标准 `legs[].segments[]`、`CHECKOUT_SCREENSHOT→BOOKING_CHECKED`、`FRU→BSZ`/`TSE→NQZ` 别名规范化、`baggage_note→baggage_summary` 与 `evidence/screenshot_path→evidence_path` 容错、`purchase_structure=="SINGLE"` 传入 `≥2` 票立即报 `schema_warnings` 且缺 `itinerary_id` 时回退显示 `route(flights)` 防误加总、去重后 `coverage` 存在 `planned != 0/1` 聚合行自动报 `NON_UNIT_PLANNED` 预警、`nearby_gateway_summary` 按 `(gateway, direction)` 择优去重合并、合并 `--extra` 时自动刷新 `run_utc` 为成稿 UTC（可 `--keep-base-timestamp` 保留原值）、`--align-schedule-from-base` 无歧义对齐及 L3 截图存在性校验），离群低价拆为两级提示（未 L3 标 `⚠疑似幽灵缓存价`，已 L3 未跳价仍差 ≥35% 改标 `⚠极端跨源低价(L3未跳价·请留意航司实时验舱风险)`）。

### 报价证据与核验等级（支持真证据审计）

| 等级 | 纳入规则与证据要求 |
|---|---|
| `DISCOVERED` | 本轮从 Google Flights / Trip.com / Kiwi / 航司官网取得的完整实时搜索总价，可入搜索榜，标明未核预订页（Skyscanner 仅作人工参考直链）。 |
| `REFRESHED` | 同一行程、票型、人数、行李和卖方在本轮重新拉取取得一致口径报价。 |
| `BOOKING_CHECKED` | 由浏览器实际进入最终预订/结算页（未付款），核实含税总价、行李加价、支付币种和退改/转机关键条款，**并落盘截图或 DOM 快照路径作为证据**。细分标注 `DIRECT_AIRLINE`（航司直出）或 `OTA_CHECKED`（OTA 结算）。多票组合按最弱一票定级。 |
| `INDICATIVE / NOT_VERIFIED` | 缓存、起价、历史、币种冲突或不完整组合，仅作线索禁入榜。过期或撤回价直接剔除。 |

- **直出优待提示**：当同一航班的航司官网 `DIRECT_AIRLINE` 价与第三方 OTA 价相同，或高出不超过阈值（默认 `≤ ¥100` 或 `≤ 2%`，可配置）时，在简报中明确标注“官网直出价差极小，优先推荐直出以降低退改风险”。
- 分票组合集中复核并记录首末核价时间差；涨价重算整程，撤价移除再排序；未刷新成功保留真实等级。

### 排名与去重（代码确定性执行）

同一组实际承运航班与完整起降时刻只占 1 名；不同票型/行李/卖方均入 SQLite `candidate_quotes` 表，取满足同一需求的最低可比价入榜（若同组内存在更高阶的 `BOOKING_CHECKED` 实核价或含官网直出分票，自动在 `官网/L3提示` 中附注价差与实核价）。排序键：**人民币总价升序 → 飞行与衔接总时长升序 → 风险评分升序**（多城游玩时长不计入交通时长）。默认主榜采用 **`ITINERARY_TOP10`**（由低到高筛选最多 10 条去重完整行程，允许同机场多条），并同步由代码确定性筛选两个专题栏目：
- **「零待核过境签最优」TOP5（`ZERO_TRANSIT_TOP5`）**：剔除含任何 `⚠` 过境/跨机场/自转/双申根中转/多签区开口程/非申根欧洲入境签证预警的合格行程后按低价取 TOP5（单一主目的地签证如申根签以非 `⚠` 的 `目的地需申根签(...)` 展示，不误伤本榜）；
- **「含托运行李最优」TOP5（`CHECKED_BAG_TOP5`）**：在去重前先筛出**每张独立机票均明确免费含托运行李**的合格行程，再按航班去重并按低价取 TOP5（避免被同航班无托运光板低价盖过）；
- **「分机场最优速览」TOP10（`CITY_BEST_TOP10` · 纯增不删零遗漏视图）**：在不折叠主榜/专题榜任何接驳时刻的前提下，额外按不同独立机场各取最低价展示 TOP10（正向/往返按目的机场、反向大区按出发机场自动对称，单组固定城市对自动省略），避免同跨洲主航段多班接驳占满速览席位。
仅明确要求经典 5 条时用 `ITINERARY_TOP5`，明确按出发机场比较时用 `AIRPORT_TOP10`。不足按实列缺口，严禁凑数。

---

## 08　价格变化与历史位置（SQLite 全量精确计算）

> 所有环比、交集最低、原币/汇率拆解及历史分位均由本地 Python 脚本直接读取 SQLite 历史表精确计算，零幻觉、零错算。

### 比较对象

| 指标 | 计算条件 | 不可比时 |
|---|---|---|
| 本轮范围最低价 | `conditions_key`、价格口径与实际覆盖集合须与紧邻上一计划轮一致。 | 输出 `N/A` 及原因，仅并列两轮绝对值。 |
| 共同范围最低价 | 硬条件相同且两轮存在共同完成的 `(机场, 日期, 来源, POS)` 交集；仅用交集内完整报价重取最低。 | 显式输出交集大小；缺任一轮有效价时不计算。 |
| 同程同卖方 | 日期、路径、实际航班与 UTC、票数、票型、行李和卖方全部一致。 | 新发现标 `NEW`，换卖方标“卖方变化”，不当成原卖方降价。 |
| 顺路游差额 | 本轮可选路径最低完整总价 − 基础路径最低完整总价。 | 任一方缺完整报价写 `N/A`。 |

手动查询另编 `MANUAL` 轮次，不替代上一计划轮。前轮缺失/失败/无可比价/硬条件变化时，绝不跨轮伪造环比，可引用更早可比计划轮并精确写明相隔小时数。

### 原币变价与汇率影响拆解 + 历史位置

- 同一外币/卖方/票型，用 `Decimal` 精确计算：
  - 原币价格影响 = `(本轮 P − 上轮 P) × 上轮 R`
  - 汇率波动影响 = `本轮 P × (本轮 R − 上轮 R)`（多币分票逐票累加）
- 同一 `conditions_key` 口径下，按计划轮去重计算最近 **7 天、30 天及本条件生效以来**的最低价（含本轮）与有效样本量：
  - 距历史最低价比例 = `(当前价 ÷ 历史最低价 − 1) × 100%`
  - 价格百分位（仅用本轮之前的可比计划轮，每轮取一最低值）= `(低于当前轮数 + 同价轮数 × 0.5) ÷ 有效历史轮数 × 100%`；不足 5 个可比历史轮次自动输出 `N/A`。

---

## 09　Local-First 双轨总账、完整 Excel 与可选云端镜像（核心重构）

> **核心升级**：彻底摆脱“纯云端表格易失败、上下文丢历史”的脆弱性。采用 **「本地 SQLite（11 张事实表，含 `search_archive` 全量检索底表）单一事实源 → 自动生成人类可读多表完整 `.xlsx`（12 核心表含 `全量检索底表` + 按需 `TOP10历史` / `专题TOP5历史` / `机场TOP10历史`，侧边栏直看）→ 可选 `gsheets` CLI 同步云端镜像」** 的双轨容错架构。即便 Google 网络波动，本地账本与 Excel 依然 100% 完整无损！

### 航线工作目录结构

```text
<workspace>/monitors/<task_key>/
├── config.yaml                                    # 冻结配置与条件变更记录
├── ledger.sqlite                                  # 单一事实源（ACID 事务，11 张规范化表含全量检索底表）
├── evidence\<run_id>\                             # 汇率原始数据、预订页核价截图与 DOM 快照
└── exports\
    └── 航线_机票比价_YYYYMMDD_HHmm.xlsx             # 每轮回读 SQLite 生成的完整累计历史 Excel
```
> 确定性引擎脚本统一集中维护在 `.agents/skills/flight-monitor/scripts/`（根目录提供 `fcli.ps1` 零开销启动器，直调 `.venv\Scripts\python.exe -B -X utf8` 并自动回退 `uv run`；静态机场库 `airports.min.json`（405 机场）与签证库 `cn_passport_visa_policy.json`（199 国）均采用紧凑压缩存储，`monitors/` 与 `exports/` 均在 `.gitignore` 中忽略），所有航线共享同一套经过单元测试的核心代码，避免多份副本漂移。

### 标准人类可读多表结构（SQLite 单一事实源 → 自动生成数值化 + 可点击链接 Excel）

| 工作表 / 逻辑表 | 必需内容 |
|---|---|
| `精选方案速览` *(首表)* | 本轮人类决策总表：按色块分组展示 **主榜 TOP10 + 零待核过境签最优 TOP5 + 含托运行李最优 TOP5 + 签证剔除备选**，每行含路线概览、票务结构标注（单一联程/往返/开口程 vs 单独票）、去程/返程逐段明细（航班号·时间·航程·中途等待）、逐票价格拆分、行李、签证与可点击购买链接。 |
| `分票明细` *(第二表)* | 覆盖全部主榜 TOP10 ∪ 双专题 TOP5 ∪ 全部 L3 实核方案：逐航段拆解票号、**票务归属标注**（哪几段属同一联程/往返票、哪段单独出票）、航向、航班号、起降机场与当地时间、**单段航程**、**中途等待与衔接（同票/自转/跨机场）**、票型、行李、原币/CNY 价、核验等级、截图路径与**可点击购买超链接**。 |
| `全量检索底表` *(第三表 · 自动筛选)* | 完整保留本轮全部查到的班次、行程安排与价格（覆盖零 Key 39 城单程/往返/全区雷达/廉航短驳、超最晚抵达截止的备查项、以及浏览器 Google Flights / Trip.com / 航司官网 / L3 全部记录，**绝不因 TOP10 或拼装上限丢弃**），支持 Excel 首行冻结 + AutoFilter 随时按机场/航司/日期/价格检索，附可点击购票链接。 |
| `总览` | 最近执行与成功时间、最低搜索价、预订页已核最低价、零待核过境签最低价、含托运行李最低价、覆盖进度、提醒状态、最近 Excel 校验与云端同步状态。 |
| `轮次汇总` | 每轮一行：`run_id`、计划/实际时间、条件哈希、最低价、覆盖、新发现航班数、新增报价行数、Excel 路径、同步与通知状态。 |
| `TOP10历史` / `TOP5历史` | 历轮主榜去重完整行程（`ITINERARY_TOP10` 输出完整 10 名 `TOP10历史` 并同步保留 `TOP5历史` 兼容表；机场榜另设 `机场TOP10历史`），附人类可读去程/返程明细、票务结构、行李与链接。 |
| `专题TOP5历史` | 历轮「零待核过境签最优 TOP5」与「含托运行李最优 TOP5」完整历史轨迹。 |
| `航班记录` | 每轮全部可识别实际航班（含未入榜，不含 `HARD_FILTER` 签证剔除备选），含轮次、航班唯一标识、当地/UTC 时间、来源与是否首次发现。 |
| `覆盖与异常` | 逐源逐单元计划、查询时间、证据、验证码拦截/失败状态、缺口、24h 周期进度、待补查与修复结果。 |
| `任务配置` | `task_key`、sidecar ID、云端 `sheet_id`、航线条件、版本、机场池、调度、停止时间与变更审计日志（单次无痕查询亦自动落表留痕）。 |
| `汇率快照` | 每轮每币种原始数据、来源链接、日期时间、单位方向、换算路径、高精度系数与备用原因。 |
| `候选报价` | 各行程按卖方与票型保留本轮报价、核价时间、等级、淘汰原因、备选标注（如「如果有签证可备选」）、证据路径及人类可读去程/返程/行李/购买链接。 |
| `提醒记录` | 45/30/25 天与价格触发的去重键、原因、计划/实际发送时间、本地/邮件通道结果及补发状态。 |

### 事务写入、回读自检、Excel 导出与云端同步流程

1. **幂等事务入库**：以 `task_key + 计划UTC` 构成 `run_id`（手动轮加 `MANUAL` 与实际 UTC；重试复用 `run_id` 仅换 `attempt_id`）。按 `实际承运航班号 + 起降机场 + 计划起飞 UTC` 识别航班，首次发现标“新增”，已见航班原价不变也逐轮记录，不同卖方/票型分行。同轮重试以事务 `UPSERT` 只补缺项，绝不产生重复脏行。
2. **自动化回读、单进程流式自检与 Excel 导出**：
   - 定时监控轮次优先通过单进程 `.\fcli.ps1 ingest <task_key> --run-id <run_id> --input <payload.json> --export-excel --render-brief`（可选 `--keep-latest N`）在同一次 Python 进程中完成入库、Excel 导出自检与简报渲染，省去 2 次冷启动开销；独立 `export-excel` / `render-brief` 子命令保持完全兼容；
   - 本地脚本回读 SQLite，断言校验本轮 `run_id`、新增航班数、新增报价行数、榜单排序、金额一致性与覆盖分母；
   - 通过后由 `openpyxl` 从 SQLite 导出全部人类可读工作表（首表 `精选方案速览` + `分票明细` + `全量检索底表` + 其余核心表及按需历史表）及累计历史，按北京时间命名为 `exports\航线_机票比价_YYYYMMDD_HHmm.xlsx`；同步支持通过 `export-html` / `--export-html` 生成**零依赖单文件离线分栏比价 HTML 工作台**（严格离线 CSP，无外链 CDN；采用左栏多榜单含 `全部检索` 底表 + 按出发日最低价横条 + 搜索/筛选弹窗/多维排序，右栏深青登机牌点阵地图 + 飞行/中转时长占比条 + 纵向航程节点时间轴 + 票制/托运估算/签证风险元数据 + 直链与最多 3 方案并排对比弹窗，支持 `zh/en` 双语与 `--display-currency` 多币种、移动端底部抽屉及打印视图）；
   - 自动以只读流式模式（`read_only=True`）重开生成的 `.xlsx` 并直读压缩包 `_rels` 跑完整性验收（低内存核对全部工作表名、行数非降、本轮关键数值、全部超链接合法性、无 `#REF!/#VALUE!` 公式错）；
   - 在本轮回复中提供本地可点击路径，并主动附带 **`[File Preview](sidecar://file-preview/viewer/?auto_open=false)`** 方便用户在右侧边栏直接预览。
3. **可选云端同步（Google Sheets）**：
   - 若配置开启 `cloud_sync.google_sheets.enabled: true` 且已启用 Antigravity 的 `gsheets` 插件：按绑定 `sheet_id` 定位原表（访问失败绝不另建新表），追加本轮增量行并回读核对，成功则将同步状态回写 SQLite；
   - 若网络/鉴权/配额异常导致云端同步失败，**本地 SQLite 与 `.xlsx` 仍标记有效交付**，云端字段记为 `SYNC_PENDING`，下轮自动按 `run_id` 幂等补推，绝不用旧文件或错误链接充数。

---

## 10　每轮发给用户的简报

> 购票提醒置顶，正文列本轮结果与 L3 预订页实核价，末尾附本地完整 `.xlsx` 链接、右侧边栏预览入口及可选云端同步状态。

### 直接套用的简报格式

```text
【仅在到档时】距出发还有 {D} 天，已进入 {阈值} 天内，请尽快核价买票。
【仅在到达停止条件时】本任务已达停止条件（{原因}），已锁定停查，请前往 Automations 仪表盘关闭对应定时自动化。

航班比价｜{北京时间}｜{路线与日期}｜{完整行程 TOP10 / TOP5 或出发机场 TOP10}｜Antigravity
本轮已查最低 ¥{价格}｜上轮 {差额与百分比 / N/A（原因）}｜预订页已核最低 {BOOKING_CHECKED 最低价或暂无}
双源交叉认证  TOP{N} 中 {已认证数}/{N} 条已通过 ≥2 源交叉认证（存在单源报价时显式提醒补查 Trip.com/Google Flights）
【配置了护照或签证时】证件口径：{所持护照}｜已有签证：{已有签证或无/未填}｜【如有】未持/避开：{国家}｜策略：{ANNOTATE_ONLY / HARD_FILTER}
【有历史基线或 Price Insights 时】购票时机建议：[{BUY_NOW / BOOK_SOON / WATCH_WAIT}·{置信度}] {客观依据说明}

TOP1  ¥{全程总价}  {同程涨跌 / NEW / N/A}  {核价等级（直出/OTA）与时间}
去程  {当地日期时间、实际机场、航班号、各段路径和最终落地}
返程  {往返时填写，按需补充其余段和指定时区的截止核验}
票源  {每张票的真实链接与原币价}｜{行李、签证、分票、过夜、必要额外费与官网直出价差提示}

按同一格式逐条列完本轮所有入榜名次，条目间空一行。

最低机票 {名次}｜必要开支计入后最省 {名次与金额}｜可玩时间最长 {名次与价差}

【专题 · 零待核过境签最优 TOP5】（自动过滤含 ⚠ 过境/自转/跨机场/多签区风险的合格方案）
【专题 · 含托运行李最优 TOP5】（去重前先筛出每张票均含免费托运行李的合格方案）
历史低价  7天 / 30天 / 本条件以来 {价格}｜距低点 {比例}｜百分位 {数值与样本量}
覆盖  本轮 {完成/计划}｜L1双源交集 {交集/计划}｜24h {完成/计划}｜受阻/缺口 {CAPTCHA受阻源或缺失机场}
平台  Google Flights、Trip.com、Kiwi、官网 各列 {有价/可比/入榜/受阻}｜外币 {换算来源与数据日}
状态  {执行·票价}｜新发现 {N} 个航班，追加 {M} 条报价｜本地总账已核验｜Sheets同步 {已核验链接 / 未启用 / 待补推}
附件  [航线_机票比价_YYYYMMDD_HHmm.xlsx](file:///<workspace>/monitors/{task_key}/exports/...) ｜ 可点击 [File Preview](sidecar://file-preview/viewer/?auto_open=false) 在右侧边栏直接查看
证据  预订页核价截图目录：evidence/{run_id}/
```

### 简报取舍规则

- 完整简报逐条列出所有入榜方案，单程去返程行。链接按具体报价 > 带条件结果页 > 实际导航页 > 无直链排序；导航页标明“仅导航”，分票逐票给链，禁猜网址。
- 遇到某平台 CAPTCHA 拦截时必须直说原因与人工复查链接，不得隐瞒覆盖缺口；失败绝不沿用旧价。
- 仅查询且未要求建账时，写明“本次为单次查询，未建立定时任务与长期账本”。
- 重要变化按目标价、降幅、新机场或直出反超阈值触发；购票节点、关键来源全阻、汇率故障、全池逾期或落盘/导出失败始终全量提示。

---

## 11　如何启用、验收和停止（对齐 Antigravity Automation 规范）

### 用户明确要求监控后

1. **环境探测与防重**：确认硬条件、排程与通知偏好；扫描 `monitors/` 与现有 sidecar，查到同航线任务优先复用不重复建。核实 `python` / `openpyxl` / 内置 `browser` 子代理可用性；若用户需要 Google Sheets 同步或 Gmail 推送，检查对应插件是否已安装并启用（如已安装但禁用，提示用户启用；未连接则提示授权）。
2. **初始化工作区与手动试跑**：
   - 创建 `monitors/<task_key>/`，初始化 `config.yaml` 与 `ledger.sqlite`（调用中央确定性脚本 `flight_cli.py init`）；
   - **完整试跑一轮**：验证汇率直抓、Google Flights + Trip.com 双主源与 L3 预订页核价、时间边界与 199 国签证打标/去重、SQLite 入库、多表 `.xlsx` 生成与自检、截图留证（以及可选的 `gsheets` 建表/绑定 `sheet_id` 与回读验证）；
   - 记录本轮实际用到的**最小权限集合**（精确的 `workspace_uris`、`command(...)`、`read_file(...)`、`write_file(...)`、`mcp(...)`、`read_url(...)`，严禁使用 `command(*)` / `write_file(*)` / `mcp(*)` 等通配符）。
3. **写入定时 Sidecar 与安全启用**：
   - 创建 `<configDir>/sidecars/flight-monitor-<task_key>/sidecar.json`（`"builtin": "schedule"`，`"restart_policy": "always"`，精确 `args`: `["CRON_TZ=Asia/Shanghai 0 0,8,16 * * *", "agentapi", "new-conversation", "--", "<自包含每轮提示词>"]`，并写入最小化 `agent_permissions`）。
   - **安全铁律**：新建自动化默认 **`DISABLED`**，Agent 绝不自行修改配置强行启用！须在回复第一行醒目标注该自动化处于禁用状态、给出精确 `display_name` 和 `<automation-card sidecar-id="..."></automation-card>` 供用户审查权限后亲自点击 **Enable**。
   - 用户确认启用后，通过只读 Language Server RPC（`GetSidecars` + `GetSidecarLogs`）核实 `enabled: true`、`SIDECAR_STATUS_RUNNING` 以及下一触发绝对 UTC/北京时间，不得凭猜测声称已运行。
4. **停止与归档**：到达用户指定停止时刻、全部去程窗口失效、用户已购票或要求取消时，立即把本地状态改为 `STOPPED`（门控立即停止查票），并在仪表盘确认停用前标“待停用”，提示用户关闭 Sidecar；永久保留 `ledger.sqlite`、`exports/` 与 `evidence/`。

### 各项状态分别记录

| 状态 | 判断标准 |
|---|---|
| 本轮执行 | 计划抓取、L3 复核、SQLite 事务入库、`.xlsx` 生成与自检（及适用的提醒）全部通过才标 `SUCCESS`；有 CAPTCHA 拦截或局部覆盖缺口标 `PARTIAL`；全源不可用或落盘失败标 `FAILED`。 |
| 票价 | `FOUND` 表示有合格完整报价；`NO_FARE` 仅限全计划有效执行且无受阻缺口时确认无票；存在受阻/截断/未查全时标 `UNKNOWN`。 |
| 汇率与覆盖 | 逐币种记录换算状态与来源；逐源记录正常响应 vs `BLOCKED_BY_CAPTCHA` vs 失败，并追踪 24h 全池周期状态。 |
| 账本与同步 | 严格拆分为：`SQLite入库`、`Excel导出与断言自检`、`Google Sheets云端同步`、`提醒去重与邮件发送` 四项独立状态，互不混淆。 |

### 上线前自动化验收测试（Python 单元测试 + 实跑双验）

- **时间门控单测**：模拟 `D = 91`（00:00/16:00 跳过，仅 08:00 放行）、`D = 90`（三档全放行）、`D = 7/1`（维持 8h）、`D = 45/30/25`（各发一次，同日重试幂等不重发）、首次 `D = 24`（仅发 25 天档，45/30 标已越过）。
- **价格与核验单测**：同航班两卖方只占 1 名；外币高精度换算可追溯，缺汇率不冒充 CNY；缺一票分票禁入榜；`BOOKING_CHECKED` 必须关联实际存在的截图文件。
- **幂等与容灾单测**：首轮记航班 A；次轮 A 价格不变且新增未入榜航班 B → SQLite 与导出 `.xlsx` 保留首轮 A 并追加次轮 A、B；同 `run_id` 重试后仍仅 3 条；模拟云端 `gsheets` 断网失败，验证本地 `.xlsx` 照常生成且云端状态标 `SYNC_PENDING`。

---

## 12　由 Antigravity 维护的航线配置（`config.yaml`）

> 用户无需手填。Antigravity 将自然语言解析并落盘至 `monitors/<task_key>/config.yaml`，空值代表待确认，严禁把模板本身当成已启用任务。

```yaml
rules_version: "1.0-antigravity"
revision_date: "2026-12-21"
platform: ANTIGRAVITY
task_key: null                   # 如 shanghai-tokyo-202705（kebab-case，全局唯一）
sidecar_id: null                 # 如 flight-monitor-shanghai-tokyo-202705
workspace_dir: null              # 如 <workspace>/monitors/<task_key>
task_state: PLANNED              # PLANNED / ACTIVE / PAUSED / STOPPED
mode: null                       # QUERY / MONITOR / UPDATE / PAUSE / RESUME / STOP
trip_type: null                  # ONE_WAY / ROUND_TRIP / OPEN_JAW / MULTI_CITY
legs:                            # 每段复制一次，完整年份、当地时间与 IANA 时区
  - origin: null
    destination: null
    departure_windows:
      - {start: null, end: null, tz: null, include_start: true, include_end: false}
    arrival_window: null         # 含最早、最晚、比较符号和 IANA 时区
passengers: {adults: 1, children: 0, infants: 0}
cabin: ECONOMY
baggage: NONE                    # 不回复默认不需要托运行李额（极限背包客裸票最低价优先）；需托运设 CHECKED_INCLUDED
visa_policy: ANNOTATE_ONLY       # 默认保留低价并附简短签证提示；用户明确要求硬剔除时设 HARD_FILTER
user_visas:                      # 每次新旅途开场主动反问用户后写入（支持国家码及 SCHENGEN，绝不填证件号）
  passport: "CN"                 # 所持护照国家/地区代码（建议加引号避免挪威 "NO" 被 YAML 1.1 误解析；默认 "CN"；支持双护照如 ["CN", "US"]）
  held: []                       # 已有有效签证，如 ["SCHENGEN", "JP"]
  unsupported: []                # 明确暂未持有/想避开的需签中转国，如 ["US", "GB"]
excluded_transit_countries: []   # HARD_FILTER 模式或兼容旧配置时使用
transfer: [THROUGH, MIXED, SELF, DIY2, DIY3_IF_COMPETITIVE, OVERNIGHT, CROSS_AIRPORT]
required_stops: []
optional_stops: []
preferences: []
language: zh                     # 默认简报与 Excel 输出语言（zh 或 en；CLI 可通过 --lang en|zh 覆盖）
search_market: {country: CN, lang: zh-CN, currency: CNY}
conditions_key: null             # 由脚本对规范化硬条件计算 SHA-256 生成
price_basis: TICKET_TOTAL        # 始终以极致低价 TICKET_TOTAL 为最高排序优先级
currency: CNY                    # SQLite 内部规范底座币种恒为 CNY
display_currency: CNY            # Excel / HTML / 简报展示币种（可选 USD/EUR/GBP/JPY/HKD/SGD/AUD/CAD 等）
direct_airline_preference: {highlight_if_diff_lte_cny: 100, highlight_if_diff_lte_pct: 2.0}
fx:
  prepare_each_run: true
  sources_order: [CFETS_CNY, ECB_XML_CROSS, BOC_WHPJ]
  prefetch: [HKD, USD, EUR]
  add_local: true
sources:
  l1_primary: [Google_Flights, Trip.com]
  l2_expansion: [Kiwi, Airline_Direct]
  manual_reference_only: [Skyscanner]  # 默认用 market=US&currency=USD 供人工复核，不计入自动巡检分母
  l3_booking_check: {enabled: true, top_n: 3, verify_all_diy: true, save_screenshot: true}
  blocked: [FlightFinder, Skypicker]
  captcha_policy: CIRCUIT_BREAK_AND_REPORT  # 遇人机验证立即熔断上报并附前轮只读参考，绝不绕过
browser:
  primary_driver: EXTERNAL_CHROME_DEVTOOLS  # 强制固定外接真 Chrome（chrome_devtools MCP，list_pages + Allow，未开启则硬暂停，不自动回退 webview_browser）；严禁触碰用户原有标签页
  subagent_model: INHERIT                   # 严格与主模型一致，禁降级 flash
  stage2_0_dom_probe_recipe: dom_recipe.json
  parallel_workers: 2              # 并发上限 ≤ 2，避免 3+ 浏览器子代理连接超时
rank_mode: ITINERARY_TOP10         # 默认主榜 TOP10（并自动附带零待核过境签TOP5与含托运行李TOP5）；可选 ITINERARY_TOP5 / AIRPORT_TOP10
coverage_mode: SMART               # 可选 FULL
airport_pool: {source: null, updated_at: null, airports: [], mandatory: [], destination_airports: []}
cycle: {hours: 24, id: null, start: null, deadline: null, source_plan: null}
schedule:
  mechanism: ANTIGRAVITY_SCHEDULE_SIDECAR
  tz: Asia/Shanghai
  cron: "CRON_TZ=Asia/Shanghai 0 0,8,16 * * *"
  slot_granularity_minutes: 60     # 生产默认60；高频测试可设 20-30 防同小时 run_id 碰撞
  min_cooldown_minutes: 30         # 防风控最小冷却分钟数（建议严格小于排程间隔减单轮耗时；生产8h/24h自然满足）
  anchor_date: null
  anchor_tz: null
  far: {days_gt: 90, active_slots: ["08:00"]}
  near: {days_lte: 90, active_slots: ["00:00", "08:00", "16:00"]}
  switch_at: null
  stop_at: null
alerts: {days: [45, 30, 25], once_per_threshold: true, late: MOST_URGENT_ONLY}
notification:
  mode: EVERY_RUN
  price_triggers: []
  webhook_url: null              # 可选 HTTPS 脱敏 Webhook（支持 generic/telegram/feishu/discord/bark，via notify）
  gmail_push: {enabled: false, to: null, on_thresholds: true, on_price_trigger: true}
ledger:
  local_sqlite: "ledger.sqlite"
  excel_export: {enabled: true, scope: FULL_HISTORY, format: XLSX, verify_after_export: true}
  cloud_sync:
    google_sheets: {enabled: false, sheet_id: null, sheet_url: null, reuse: true}
```

---

## 13　可复制的每轮执行提示词（嵌入 `sidecar.json` 或手动触发）

将下方提示词填入 `<configDir>/sidecars/flight-monitor-<task_key>/sidecar.json` 的 `args` 末尾（`"--"` 之后），或用于手动单轮执行。

```text
你是 Antigravity 机票比价监控代理。严格按《机票比价监控规则 v1.0（Antigravity 版）》
执行工作目录 {WORKSPACE_DIR} 中任务 {TASK_KEY} 的本轮巡检。
只查询、核验、落盘和报告，绝不代订、不填支付凭据、不付款、不破解或绕过任何验证码/反爬门禁。

步骤 1（门控与状态检查）：
运行本地门控脚本读取 config.yaml 与 ledger.sqlite。校验任务状态（是否已停止/暂停/命中防风控冷却/
到停止时间/全部窗口失效）以及基准日剩余天数 D：
- 若已满足停止条件：锁定 task_state=STOPPED，仅首次通知用户去 Automations 关闭该 Sidecar，
  此后直接退出，不建比价轮次。
- 若返回 PAUSED 或 COOLDOWN_SKIP，或定时触发且 D > 90 且非北京时间 08:00 档：按规则静默退出，不建 run_id，不查票、不通知。
- 否则生成或复用幂等 run_id（重试仅换 attempt_id）并检查 45/30/25 天提醒去重表。

步骤 2（确定性汇率快照）：
运行本地汇率脚本抓取中国货币网中间价 / ECB 官方 XML 交叉汇率 / 中行牌价，核对日期、单位与方向，
用 Decimal 计算每 1 单位外币折合 CNY 系数，写入 fx_snapshots 并留存原始数据到 evidence/{run_id}/fx/。
各票源优先请求 CNY；查票中新遇币种立即补抓；缺可靠汇率的外币只列原币候补，绝不冒充人民币。

步骤 3（浏览器前置探活门禁、零 Key 广域海选、浏览器慢查 Google/Trip 双源认证与 L3 终核）：
由脚本根据 SMART（24h 周期 ceil(剩余缺口/剩余轮数)）或 FULL 模式冻结本轮最小统计单元清单。
0. 前置探活与选择器锁盘门禁（强制外接真 Chrome · 不回退 webview_browser）：先以 1 路同主模型（Model: inherit）子代理调 chrome_devtools:list_pages 等待用户在 chrome://inspect/#remote-debugging 点击“允许/Allow”（未开启则硬暂停等待用户开启并回复），连通后全任务仅执行 1 次约 30s DOM 选择器探针锁定 dom_recipe.json 供全波单脚本批跑复用，绝不跳过 Google Flights 或 Trip.com；
1. 零 API Key 广域海选（.\fcli.ps1 search --providers fast 或 ./fcli.sh，默认 kiwi,ryanair,wizzair，不撞 Google urllib 边缘限流）：并发直查 Kiwi（原生 adults_hold_bags / max_sector_stopovers / select_airlines / 往返联程混合）、Ryanair 与 Wizz Air（含 --open-jaw 与 --smart-diy3 三票拼接），自动生成 browser_verification_plan（含短窗 <=4 天 google_flights_urls_by_date 与核心枢纽保底 trip_com_interleaved_schedule，标 DISCOVERED）；
2. 浏览器慢速稳查双主源与 L3 终核（统一使用 Antigravity browser 子代理，禁用无头 agent-browser 跑 Google Flights/Trip.com/Kiwi，并发上限 ≤ 2，严禁触碰用户原有标签页，仅操作自身 new_page 的 pageId 白名单；严禁对 busy 或网络报错页调用 take_screenshot，非验证码瞬时超时最多 1 次 15–30s 退避重试，仍失败记 TIMEOUT_RETRY_EXHAUSTED）：
   - L1/L2 双源交叉认证（先 GF、后 Trip.com）：先按 browser_verification_plan 以三档分编（超大枢纽 ≤2 城/批、主流核心 ≤3 城/批、次级廉航独立 ≤3 城/批，短波次多日 GF ≤2 批/单日 ≤3 批，wave_audit 首键置顶）用真实 Chrome 正常会话慢速稳查 Google Flights（精准 tfs= 直链及短窗 google_flights_urls_by_date；Explore 探索地图仅作可选扩池雷达绝不缩小机场池）；GF 全波落盘后运行 .\fcli.ps1 plan-trip-shortlist 生成后置精准 Trip.com 计划（(Kiwi+GF) Top-30 枢纽 → 剩余 EUROPE_CORE，大区自动剔除非显式次级纯廉航，硬控 ≤20 城且 ≤70 次视图，3–4 城/波）并力争让入围 TOP5 每条航段获得 ≥2 独立票源交叉认证；全部波次经 merge-quotes --base <search.json> --extra wave_*.json --align-schedule-from-base --require-wave-audit --strict-wave-gate --output <merged.json> 合并验收；Skyscanner 仅保留人工参考直链（market=US&currency=USD），不计入自动巡检覆盖分母；
   - L3 终核层（会话解耦铁律）：严禁在连续执行 >24 次 Trip.com L1/L2 搜索后的同一会话紧接着点 Select/Book 进 L3 结账；进入 L3 前先关闭中间搜索标签页，每个外接 Chrome 子代理串行 L3 仅复用 1 个标签页（pageId）防内存飙升；对暂列 TOP3、异常低价、报价冲突及全部分票组合，严格按「航司官网直查 → Kiwi 原生短链 → 全新 isolatedContext/冷却后的 Trip.com 会话」顺位打开实际预订页（选定用户所需行李，严格停在付款/填证件前一步），核实含税实付总价与结算币种，调用 chrome_devtools:take_screenshot(fullPage=true) 且省略工作区外 filePath，由主 Agent 校验非空后复制落盘至 evidence/{run_id}/，交付前运行 .\fcli.ps1 compress-evidence monitors/{TASK_KEY}/evidence/{run_id} --in-place 压缩当轮截图为 WebP（如需按轮次清理旧目录，另对父目录 monitors/{TASK_KEY}/evidence 运行 --keep-latest N，勿对单轮目录使用 --keep-latest），据此定级 BOOKING_CHECKED（区分 DIRECT_AIRLINE / OTA_CHECKED / MIXED）。
禁用 FlightFinder、Skypicker 及静态起价缓存。任一来源遇 CAPTCHA/反爬拦截立即熔断标 BLOCKED_BY_CAPTCHA，绝不绕过或死循环，依靠其余未受阻来源完成本轮并如实记录缺口（简报附受阻源前轮只读参考，不混入本轮榜单）。
全部查票与 L3 截图落盘完成后，按 pageId 白名单关闭本次查票自身新开的标签页并按精确会话 ID 清理对应 browser 子代理（严禁 kill_all 或触碰用户原有标签页）。

步骤 4（单进程确定性计算、购票时机建议、落库、自检导出与双语简报）：
将全部可识别实际航班（含未入榜）、各卖方/票型报价、分票明细、Price Insights 与覆盖证据提交单进程命令 .\fcli.ps1 ingest {TASK_KEY} --run-id {run_id} --input {payload.json} --export-excel --export-html --export-ics --render-brief [--lang zh|en] [--display-currency CNY]（可选 --keep-latest N）：
1. 按 IANA 时区/UTC 严格边界与硬条件过滤，校验转机缓冲并按 user_visas（所持护照国籍与已有签证）结合全球 199 国签证库（默认封闭）自动全量打标（默认 ANNOTATE_ONLY 保留低价并附简短签证提示，仅显式 HARD_FILTER 时剔除）；
2. 始终以极致低价 TICKET_TOTAL（全员含税总价+必付费+指定行李）同航班去重并按主榜 TOP10 + 双专题 TOP5（零待核过境签最优 TOP5 / 含托运行李最优 TOP5）排序，榜外同步算 EXECUTABLE_TOTAL；
3. 从 ledger.sqlite 精确计算紧邻可比环比、交集最低价、同程同卖方变化、原币/汇率拆解、7天/30天/本条件以来低价、百分位（<5 有效历史轮次标 N/A）及确定性购票时机建议（buy-advice：BUY_NOW / BOOK_SOON / WATCH_WAIT）；
4. 同进程原子事务写入 SQLite（11 张事实表，含 search_archive 全量检索底表），自动回读核对并导出中/英文人类可读多表历史 Excel（首表 精选方案速览 / Top Picks Overview + 分票明细 / Ticket & Segment Details + 全量检索底表 / Full Search Archive + 轮次汇总内嵌走势图 LineChart 等），流式重开校验表名、行数、超链接与关键值并同步生成第 10 节简报；
5. 若配置启用 google_sheets 同步或 opt-in HTTPS Webhook（notify），执行同步/脱敏推送并记录状态。

步骤 5（输出最终简报）：
按第 10 节标准模板输出简报：到档提醒仅在首次命中轮置顶，逐条列出主榜 TOP10（或 TOP5/机场榜 TOP10）及「零待核过境签最优 TOP5」「含托运行李最优 TOP5」专题栏，含每票真实链接、
核价等级、签证提示、官网直出价差提示与风险；列清本轮覆盖、24h 周期累计去重进度、CAPTCHA 缺口与受阻源前轮参考、
历史分位、状态、证据目录、本地 .xlsx clickable 链接及 [File Preview](sidecar://file-preview/viewer/?auto_open=false)。
```

维护约定　统一使用《机票比价监控规则 v1.0（Antigravity 版）》。日常优化只更新修订日期，用户明确要求时才改版本号。
