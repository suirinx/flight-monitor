# 更新记录 · What’s new

## [1.1.0] · 2026-12-25

### 中文

- **全新统一的离线比价网页（双版本体验一致）**：无论使用 Google Antigravity 还是 Gemini App，查完机票都会拿到同一套更好用的离线比价网页——可以在「主榜」「免折腾过境签」「含托运行李」「按机场看最低」「全部查到的航班」和「被筛掉的航班及原因」之间一键切换；同一班飞机在不同平台的价格放在一起折叠对比；还能查看历史价格走势图、把最多 3 套方案并排对比，以及一键打开 Google Flights / Trip.com 自己复核。
- **自动提醒并可隐藏“弃程/甩尾票”**：遇到要求中途下机、不能托运行李的甩尾低价票，会自动打上醒目红色标签并移出“含托运行李”榜单，也可以在网页里一键隐藏。
- **更严格的出发时间筛选（Antigravity 版同步升级）**：当你指定“某天晚上几点后再飞”等出发时间要求时，从全区扫价、周边高铁衔接，到最终排榜都会全程严格遵守，不再混入早班机。
- **Google Flights 直达链接更稳定**：针对部分网络环境下打开 Google Flights 容易报错的情况，优化了默认链接并附带备用入口，点开更省心。
- **更诚实的价格核验标签**：列表里的“已核实到付款前”和“航司官网”标签只对应当前显示的低价渠道，不会把其他渠道的核验结果张冠李戴。

### English

- **One unified offline deal webpage across both editions**: Both Google Antigravity and Gemini App now generate the same upgraded, single-file offline webpage — switch between **Top Picks**, **Hassle-Free Transit**, **Checked-Bag Included**, **Best by Airport**, **All Searched**, and **Excluded (with reasons)**; compare prices for the same flight across booking sites; view interactive price-trend charts; compare up to 3 options side by side; and open Google Flights or Trip.com directly to double-check any fare.
- **Clear throwaway ("hidden-city") fare warnings**: Automatically highlights tickets that require skipping the last leg (where checked baggage is prohibited), keeps them out of Checked-Bag rankings, and adds a one-click hide toggle.
- **Stricter earliest-departure filtering (Antigravity Edition)**: Departure time limits such as *"only fly after 9 PM"* are now enforced consistently from initial region-wide search through nearby rail connections and final ranking, so early flights never slip in.
- **More reliable Google Flights links**: Improved default links and added fallback links to reduce region- or currency-related error pages when opening Google Flights.
- **Honest verification labels**: "Checkout Verified" and "Airline Direct" badges on each card strictly reflect the displayed lead offer rather than borrowing verification status from another seller on the same flight.

---

## [1.0.0] · 2026-12-25

### 中文

- **按 AI 工具分开打包，解压即用**：分别推出独立的 **Google Antigravity 专用包**与 **Gemini App 专用包**，只包含对应工具需要的文件，零多余内容。
- **整片区域一次扫完，支持复杂飞法**：无需申请任何 API Key，一次并发扫完欧洲近 40 座热门机场及多个大区；支持单程、往返、不同城市进出（开口程）、分段拼票，以及周边城市高铁/洲际出发衔接。
- **真实浏览器交叉核价与付款前截图留底**：自动对照 Google Flights、Trip.com 与航司官网核实实时价格，合并同一架飞机的重复报价、提醒疑似过期低价，并把靠前方案核实到付款前一步保存截图（严格只查不订、不填证件、不绕过验证码）。
- **54 家航司托运参考 + 40 多种护照 / 199 国签证提醒**：提前算清加上托运行李后的预估总价，按你手里的护照和已有签证自动标出中转签、入境签、换机场与自转重托风险。
- **离线比价网页、多表 Excel、手机日历与长期盯价**：每次查票自动生成断网可用的比价网页、多币种 Excel 总账（带全量记录与走势图）及带值机提醒的 `.ics` 航班日历；长期盯价还会给出「建议入手 / 近期留意 / 继续观望」参考与可选降价推送。

### English

- **Separate standalone bundles for each AI tool**: Ships dedicated, slim `.zip` downloads for **Google Antigravity** and **Gemini App** with zero unrelated files.
- **Whole-region search with flexible trip styles**: Searches nearly 40 European hubs and multiple global regions without any API keys, supporting one-way, round-trip, open-jaw (different arrival/departure cities), multi-ticket combos, and optional nearby rail/air hubs.
- **Real-browser cross-checks & pre-payment proof**: Verifies live fares across Google Flights, Trip.com, and airlines, merges duplicate codeshare flights, warns on suspiciously cheap stale fares, and saves pre-payment screenshots for top picks (strictly read-only, never books, never bypasses CAPTCHAs).
- **54-airline baggage estimates & multi-passport visa alerts**: Shows transparent checked-bag estimates and checks visa, airport-swap, and self-transfer rules for 40+ passports (including 199 destinations for PRC passports).
- **Offline webpage, multi-sheet Excel, `.ics` calendar & price watch**: Delivers a single-file offline deal webpage, multi-currency Excel workbook with price-trend charts, airport-timezone `.ics` reminders, buy-timing guidance, and optional price-drop notifications.
