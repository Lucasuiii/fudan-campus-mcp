# 运维、诊断与常见问题

[返回 README](../README.md) · [快速开始](quickstart.md) · [客户端接入](clients.md) · [登录与权限安全](authentication.md) · [工具参考](tools.md) · [场馆专项文档](../deploy/venue.md) · [未签到自动取消](../deploy/auto-cancel.md)

本文档先列出最常用的状态码与排查问题，再简述体育场馆定时抢场风险、近期功能要点、缓存与数据清理，以及 `fudan_system_status` 诊断用法。

---

## 返回状态码

业务工具返回结构化状态码（多数附带北京时间 `fetched_at`）：

| 状态码 | 含义与建议 |
| :--- | :--- |
| `ok` / `empty` | 请求成功；`empty` 表示当前范围内无记录（如扫描件 PDF 无可提取文本） |
| `login_required` | 会话过期或需人工验证，请按 [authentication.md](authentication.md) 重新登录 |
| `unsupported` | 模块、凭据或依赖未配置（如未配邮箱密码、缺 `pdftotext`、非 WebVPN 茶楼模式、文件超 5 MiB） |
| `unavailable` | 时段已满、未开放、不可取消或场馆预约被整体禁用 |
| `rejected` | 站点明确拒绝写入（如已有未结束场馆预约） |
| `request_failed` | 超时、HTTP 异常（含 429 限流）、低内存拒启浏览器或 Profile 被占用 |
| `structure_changed` | 学校页面或接口字段变化导致解析失败 |
| `invalid_input` | 参数格式有误、互斥参数冲突，或外部写入未传 `confirm=true` |
| `partial` | 仅部分源成功（如邮箱关键词扫描达 200 封上限或部分收件人被拒） |
| `delivery_unknown` / `booking_unknown` | 提交时连接中断或返回不可识别数据；**先到官方系统核对，勿重复提交** |

`fudan_system_status` 诊断记录中还可能出现调度层状态：`queue_timeout`（排队超 15 秒）、`cooldown`（连续 3 次失败暂缓 20 秒）、`read_timeout`（超出总时限）、`tool_error`（未捕获异常）。

---

## 常见问题（FAQ）

1. **首次调用经常超时？** 冷启动浏览器或聚合查询（如 `fudan_academic_overview`）可能耗时 15–35 秒，请将客户端超时设为 **90 秒及以上**（服务端普通读 45 秒、长读 75 秒）。
2. **提示 `login_required` 或遇到验证码？** 在运行 MCP 的机器上重新执行 `./deploy/login-mac`（或 `uv run --no-sync python -m fdu_mcp login` 加 `--webvpn` / `--library` / `--canteen` / `--ecard` / `--venue`），人工完成验证并在终端输入对应确认命令后 `done` 退出。
3. **校外查空教室失败？** 内网「在线课表」需校内网或 WebVPN：先运行 `login --webvpn`，保持浏览器开启让 Agent 查一次空教室以建立会话。
4. **缺公开排考补充信息，或 PDF 读不出文本？** 两者均依赖 Poppler `pdftotext`（macOS：`brew install poppler`；Ubuntu/Debian：`sudo apt install poppler-utils`），缺失不影响个人课表与「我的考试」。`read_file` 返回 `empty` 多为扫描件（不支持 OCR），`unsupported` 请检查是否为 PDF 且 ≤ 5 MiB。
5. **体育场馆日历有空但提交失败，或返回空 HTTP 400？** 提示「您预约的时段已被禁用」通常是场馆维护/关闭，以提交结果为准。若代理导致空 `400`，确保未设 `FDU_MCP_KEEP_PROXY=1`（默认直连）。遇 `booking_unknown` 请先用 `fudan_venue_my_bookings` 核对，勿重复提交。
6. **抢场任务停留在 `scheduled` 或提示「26 小时未检测到扫描记录」？** `fudan_venue_grab_schedule` 只写本地任务库，需按 [deploy/venue.md](../deploy/venue.md#定时抢场) 启用系统定时任务，并确保放号时主机开机未休眠且联网。
7. **提示「连续三次连接失败，已暂缓请求」或「服务器可用内存不足」？** 连续 3 次 `request_failed` 触发 20 秒冷却（公开通知不传 `refresh` 仍可读缓存）。Linux 下 `MemAvailable < 160 MiB` 会拒启浏览器防 OOM，可用 `fudan_system_status(days=1)` 排查。
8. **茶楼发帖、课评或个人消息返回 `unsupported`？** 仅支持 WebVPN 模式：请设 `FDU_FORUM_CONNECTION=webvpn`，勿设 `FDU_FORUM_CLI`；发帖、回帖与点赞还须关闭 `--read-only`。

---

## 体育场馆与定时抢场

完整接口表、取消说明、代理说明与 Linux / Windows / macOS 定时任务模板见 [deploy/venue.md](../deploy/venue.md)，本节只保留运维要点与风险提示：

- **只读校验**：使用 `login --venue` 人工登录后，可用 `uv run --no-sync python -m fdu_mcp venue-check --day YYYY-MM-DD` 校验会话，查询场馆与本人预约请用 `fudan_venue_availability` / `fudan_venue_my_bookings`。场馆维护禁用时日历仍可能显示空位，以提交结果为准。
- **真实提交风险（重要）**：执行端 `python -m fdu_mcp.grab` 即使省略参数也会扫描到期任务，可能向学校提交真实预约，切勿当作只读检查命令随意运行；仅查看队列请用 `--list`，仅预热确认时段而不提交请务必带上 `--dry`。
- **本地队列工具（无 `confirm` 参数）**：`campus` 模块在读写模式下注册 `fudan_venue_grab_schedule` 与 `fudan_venue_grab_cancel`，两者只修改本地 `grab/tasks.sqlite3` 且**不接受 `confirm` 参数**；`--read-only` 下仅保留只读的 `fudan_venue_grab_status`（返回时清空 `phone`）。
- **登记规则**：`day` 支持 `YYYY-MM-DD`、`auto`/`next`、`今天`/`明天`/`后天`；`times` 支持 1–6 个 `HH:MM-HH:MM`。`phone` 可省略以复用默认号码（换号时在新任务传入，成功新登记后更新默认号码；修改已有非空号码须先撤销再登记）。须在北京时间 **06:56:30** 与本批执行器扫描较早者前完成登记（macOS 建议 06:56 前）。
- **执行与告警**：最近 **26 小时**无扫描记录（`grab_scan` 表）时，登记会附带提醒；超过放号窗口仍为 `scheduled` 时请检查系统定时任务与日志。遇 HTTP `429` 立即停止整批；`unknown` / `interrupted` 仅做一次只读订单核对，绝不自动重放。

---

## 近期常用能力速览

- **日程与 DDL（`fudan_academic_overview`）**：`window` 支持 `today` / `tomorrow` / `week` / `next_week` / `next_7_days` / `overdue`（最近 30 天）；`view` 支持 `agenda`（默认 `today`）、`todo`（过滤已交/无需提交，默认 `week`）、`assignments`（直查 DDL 列表，含已交）。支持 `course_keyword` 按课名或代码筛选。
- **eLearning 按名直查与课件**：`fudan_elearning_course_updates` 与 `fudan_elearning_assignment_detail` 支持直接传 `course_name` / `assignment_title`（重名返回候选）。`fudan_elearning_course_files` 遇未开放文件目录时回退读取已发布课程单元（Modules）；`fudan_elearning_read_file` 仅支持 PDF，最多 **3 页**、**5 MiB**、每页 **4000 字**，需 `pdftotext`，不支持 OCR。
- **图书馆预约与回执**：`fudan_library_book_seat` 支持 `seat` 或 `any_seat=true`（互斥，单次提交）；成功后在 3 秒内只读匹配预约记录回填 `appointment`，查回执失败**绝不重试预约**。
- **旦挞茶楼板块与发帖**：须设 `FDU_FORUM_CONNECTION=webvpn`，发帖还需启用写入。先用 `fudan_forum_divisions` 查板块 ID、`fudan_forum_search(scope="tags")` 查标签；`fudan_forum_post` 正文 1–10000 字，标签 1–10 个（省略补 `["默认"]`，单标签 ≤ 20 字且无控制字符，新建标签通常 ≤ 10 字且不以 `#`/`@`/`*` 开头）。发帖含新标签成功后失效 `forum/tags-cache.json`；结果未知时请检查「我发的洞」，**切勿自动重发**。
- **旦挞茶楼点赞**：`fudan_forum_like(floor_id=…)` 给一个楼层点赞，`liked=false` 取消。`floor_id` 取自 `fudan_forum_thread`，主楼也是一层；各楼层的 `likes` 是赞数，`liked` 是自己有没有赞过。只提交一次，重复调用结果不变；结果未知时请重新读取该楼层核对。

---

## 缓存、`refresh` 与数据清理

### 共享缓存（`public-notices-v1.sqlite3`）

硬上限 **1536 KiB**、最多 **24** 个键、单条 **32 KiB**；仅对以下工具启用：

| 工具 | TTL | 作用域 | 支持 `refresh` |
| :--- | :---: | :--- | :---: |
| `fudan_jw_notices` / `fudan_school_notices`（有 `source`） | 90 秒 | 公共索引 | 是 |
| `fudan_library_occupancy` | 10 秒 | 公共 | 否 |
| `fudan_jw_semesters` | 6 小时 | Profile + 路由 + 北京日期 | 是 |
| `fudan_jw_syllabus` | 1 小时 | Profile + 路由 + 北京日期 | 是 |
| `fudan_jw_teaching_week` | 30 分钟 | Profile + 路由 + 北京日期 | 是 |
| `fudan_jw_lessons` | 5 分钟 | Profile + 路由 + 北京日期 | 是 |

- **`refresh` 边界**：须为布尔值；`refresh=true` 仅在收到确定响应时更新（`ok`）或清除（`empty`/`login_required`）缓存，刷新超时或出错保留未过期旧缓存；冷却期内传 `refresh=true` 会跳过缓存回退直接提示冷却。个人实时数据与 6 小时独立 JSON 缓存（空教室楼栋目录、公开排考索引、eHall 目录、茶楼标签与课评组）均无 `refresh` 参数。

### 数据保留与清理

状态目录位于 macOS `~/Library/Application Support/fudan-course-mcp`、Linux `~/.local/state/fudan-course-mcp`、Windows `%LOCALAPPDATA%\fudan-course-mcp`：

| 文件 / 目录 | `clear-session --yes` 行为 |
| :--- | :--- |
| `chromium/`、`routes.json`、`.routes.tmp`、`win-session-cookies.dpapi` | **删除** |
| 模块会话与缓存（`venue-session.json`、`jwgl-direct.json`、`canteen-session.json`、`library-session.token`、`ecard-session.json`、`elearning-session.json`、`gateway-session.json`、`forum/gateway-*`、`classroom-building-catalog.json`、`published-exams-text.json`、`ehall-apps-cache.json`、`forum/tags-cache.json`、`forum/danke-courses-cache.json`） | **删除** |
| 模块冷却标记（`library-` / `canteen-` / `ecard-` / `ehall-` / `notices-` / `elearning-login.pending`、`canteen-otp-window.pending`、`webvpn-manual-login-required`、`forum/uis-manual-login-required`） | **删除** |
| `automatic-login.pending`（UIS/教务/场馆共用冷却标记） | **保留**（需 `store-login`、人工 `jwgl` 或 `venue.ready()` 成功后清除） |
| `forum/webvpn-token.json`、`forum/rejected-forum-revision` | **保留** |
| `public-notices-v1.sqlite3`（上限 1536 KiB / 24 键）、`performance-v2.sqlite3`（上限 1024 KiB / 2000 条 / 30 天） | **保留** |
| 托管凭据（钥匙串 / DPAPI / `/var/lib/fudan-mcp-secrets/`） | **保留**（需单独执行下述移除命令） |
| `grab/tasks.sqlite3` | 删除已结束任务、清空默认手机号与遗留 `tasks.json` 并 `VACUUM`；**保留活跃任务（含手机号）及待核对记录（已清手机号）** |
| `auto-cancel.sqlite3` | **保留**（未签到自动取消与最后一分钟兜底防重账本，详见 [deploy/auto-cancel.md](../deploy/auto-cancel.md)；仅存摘要与状态，保留 7 天） |

需要清除会话时，先关闭专用登录浏览器，再运行 `uv run --no-sync python -m fdu_mcp clear-session --yes`。要同时停用自动登录，请按[凭据托管说明](authentication.md)单独移除对应凭据。

- 清理后若仍有待执行抢场任务，须在下次抢场前重新运行 `login --venue`（不需要的先用 `fudan_venue_grab_cancel` 撤销）。
- 停用定时器：Linux `sudo systemctl disable --now fudan-grab.timer`（日志 `journalctl -u fudan-grab.service`）；Windows `Unregister-ScheduledTask -TaskName "fudan-grab"`；macOS `launchctl bootout gui/$(id -u)/fudan-campus-mcp.grab`。

---

## 诊断与资源保护（`fudan_system_status`）

`fudan_system_status(probe=None, days=None)` 始终启用且只读，不返回业务内容：
- **默认调用**：返回版本、`rss_kib`、`browser_active`、`pending`、`cached`、`task_counts` 与近 30 天各已启用工具汇总（`recent`）。
- **`days=1 | 7 | 30`**：额外返回最近最多 **2000** 次记录的 `diagnostics`（含可用内存、`service_memory_kib`、两座 SQLite 库大小、`p50`/`p95`/`max_ms`、`after_idle` vs `repeat` 实查耗时、`last_live.phases_ms` 图书馆分阶段耗时等）。
- **`probe`**：可选 `academic` / `library` / `canteen` / `elearning` / `venue` / `forum` / `ecard`，只读实测单个已启用系统并返回 `tool`/`status`/`ms`（未启用返回 `disabled`，锁忙返回 `busy`）。
- **资源保护**：并发只读查询自动合并（绝不合并写入）；排队上限 **15 秒**，普通读 **45 秒**、长读（`fudan_elearning_read_file`、`fudan_academic_overview`）**75 秒**；连续 3 次瞬时失败冷却 **20 秒**；Linux `MemAvailable < 240 MiB` 回收空闲浏览器池，`< 160 MiB` 拒启新浏览器；诊断库 `performance-v2.sqlite3` 最多保存 30 天、2000 条、1024 KiB，不含 URL、输入、正文或异常文本。
