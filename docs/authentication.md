# 登录、凭据托管与权限安全

[返回 README](../README.md) · [快速开始](quickstart.md) · [客户端接入](clients.md) · [运维与诊断](operations.md) · [工具参考](tools.md) · [场馆专项文档](../deploy/venue.md)

本项目为自托管工具，使用独立专用浏览器 Profile 保存会话，不读取日常浏览器的 Cookie 或密码。下文 `/opt/fudan-course-mcp` 与 `fdu-mcp` 为 [deploy/](../deploy/) 模板默认路径和服务账户，请按实际环境替换。

---

## 权限模式与写入确认

[deploy/stdio](../deploy/stdio) 与 [deploy/stdio.cmd](../deploy/stdio.cmd) **默认以 `serve --read-only` 启动**，并透传额外参数：

| 参数 | 作用 |
| :--- | :--- |
| `--read-only` | 屏蔽全部写入工具，仅注册查询工具 |
| `--module <name>` | 按需加载模块，可重复指定（`academic`、`campus`、`forum`、`mail`、`ecard`）；指定时不探测凭据。默认 `serve` 与 `--preset full` 加载前三者并按已保存凭据自动加入只读 `ecard` 与（Linux）`mail` 读信 |
| `--no-auto-tools` | 禁用默认 `serve` 与 `--preset full` 进程启动时的凭据自动探测（显式扩展开关不受影响） |
| `--ecard` | 显式增开校园一卡通（`fudan_ecard`） |
| `--student-mail` | 显式启用收件箱与读信；未加 `--read-only` 时同时开放发信 |
| `--student-mail-send` | 仅启用发信工具（**不自动增加读信**，即使已保存邮箱专用密码或同时传了 `--module mail`；受 `--read-only` 屏蔽） |

常用启动组合（精确工具数量与 schema 见 [tools.md](tools.md)）：

```sh
./deploy/stdio                                         # 只读默认入口（按已保存凭据自动加入只读一卡通与 Linux 邮箱读信）
./deploy/stdio --no-auto-tools                         # 只读默认入口，禁用凭据自动探测
uv run --no-sync python -m fdu_mcp serve --read-only --module academic  # 最推荐新手：仅教务与 eLearning（不探测）
./deploy/stdio --ecard --student-mail                  # 只读显式增开校园一卡通与邮箱读信
uv run --no-sync python -m fdu_mcp serve               # 读写模式（开放预约、取消、抢场登记/撤销、茶楼发帖/回帖/点赞；发信须显式开启）
uv run --no-sync python -m fdu_mcp serve --student-mail --ecard  # 全功能读写（含发信）
```

### `--read-only` 屏蔽范围与 `confirm` 规则

启用 `--read-only` 时，以下 9 个写入工具均不会注册：
- 外部真实写入（**7 个，未开 `--read-only` 时均在工具层强制校验 `confirm=true`**）：
  - `fudan_library_book_seat`：`seat`（指定座号）与 `any_seat=true`（区域与时段内任意空座）互斥，只提交一次。
  - `fudan_venue_book`：须先展示场馆、日期、时段和空闲场地并获确认；`phone`（6–20 位数字）必填。
  - `fudan_venue_cancel`：须先展示预约号、场馆与时段并获确认；仅取消 `can_cancel` 为真的时段。
  - `fudan_forum_reply`：须先展示目标洞号和完整回复正文并获确认。
  - `fudan_forum_post`：须先展示目标板块、标签和完整正文并获确认。
  - `fudan_forum_like`：须先展示目标洞号、楼层和正文摘要并获确认；`liked=false` 取消自己的赞。
  - `fudan_student_mail_send`：须先展示收件人、抄送、主题、正文及附件名并获确认。
- 本地任务库写入（**2 个，仅修改本地抢场队列，不接受 `confirm` 参数**）：
  - `fudan_venue_grab_schedule` 与 `fudan_venue_grab_cancel`（均无 `confirm` 参数；`fudan_venue_grab_status` 在 `--read-only` 下保留）。

---

## 首次登录与会话初始化

```sh
./deploy/login-mac                       # macOS 推荐：自动创建 0700 目录并排除 Time Machine 备份
uv run --no-sync python -m fdu_mcp login # Linux / Windows / 通用方式
```

按需搭配以下互斥参数打开指定系统，完成后在终端输入 `done` 关闭浏览器：

| 入口参数 | 用途 | 终端确认命令 |
| :--- | :--- | :--- |
| （无参数） | 教务与 eLearning | 页面显示**本科个人课表**后输入 `jwgl`（清除 `automatic-login.pending`） |
| `--webvpn` | 校外通过 WebVPN 查空教室或登录旦挞茶楼 | 查空教室须保持浏览器开启先查一次；茶楼看到 WebVPN 首页后输入 `forum` |
| `--library` | 图书馆空间预约系统 | 进入首页后输入 `library`（清除 `library-login.pending`） |
| `--canteen` | 复旦「食堂情况」 | 看到「食堂情况」后输入 `canteen`（清除 `canteen-login.pending`） |
| `--ecard` | 校园一卡通消费查询 | 看到「消费查询」即可直接查询 |
| `--venue` | 体育场馆预约系统（专题 48） | 停在预约页后输入 `venue` 验证（打印场馆数；不直接清除冷却标记） |

- 体育场馆登录后可用 `uv run --no-sync python -m fdu_mcp venue-check --day YYYY-MM-DD` 校验会话；详细说明见 [deploy/venue.md](../deploy/venue.md)。
- 会话有效期内无需保持浏览器开启；过期且未配自动重登，或学校要求验证码 / 二次验证时，重跑对应 `login` 人工完成即可。

---

## 进阶：自动重登与凭据托管

会话过期且跳回官方 UIS 登录页时，如已托管凭据、无验证码/二次验证且不存在对应失败冷却标记（如 `automatic-login.pending`、`elearning-login.pending`、`library-login.pending`、`canteen-login.pending`、`ecard-login.pending`、`ehall-login.pending`、`notices-login.pending`、`forum/uis-manual-login-required`），程序会尝试自动提交一次；失败即写入标记避免重复尝试。

默认 `serve` 或 `--preset full`（未传 `--module`、`--no-auto-tools` 且未同时显式指定 `--ecard` 与邮箱开关）进程启动时，会**仅探测本地已保存凭据是否存在**（不存新凭据、不联网、不解密），按结果自动加入只读工具：UIS 凭据 → 一卡通（`ecard`）；Linux 邮箱专用密码 → 收件箱读信（不启用发信，且 `--student-mail-send` 不会自动增加读信）。`daily`/`selection`/`academic` 预设与 `--module` 不探测。

- **macOS（系统钥匙串）**：先运行 `./deploy/build-keychain-mac`，再用 `uv run --no-sync python -m fdu_mcp store-login` 无回显存入（同时清除 `automatic-login.pending`）；移除用 `forget-login`。状态目录为 `~/Library/Application Support/fudan-course-mcp`，[deploy/login-mac](../deploy/login-mac) 会自动执行 `tmutil addexclusion`。**升级时须重新运行 `./deploy/build-keychain-mac` 重建 `keychain-helper`**，以支持无弹窗的 `exists` 探测。
- **Windows（DPAPI）**：需 `pywin32`，状态目录为 `%LOCALAPPDATA%\fudan-course-mcp`。探测仅检查 `uis-credential.dpapi` 文件是否存在且非空（不解密、不联网）。运行 `store-login` 保存 UIS 凭据（`uis-credential.dpapi`），可选 `store-otp` 保存食堂动态口令种子（`uis-otp.dpapi`，会清除 `canteen-login.pending`）；`forget-otp` 仅删种子，`forget-login` 一并删除两者。退出浏览器时 `win-session-cookies.dpapi` 仅保存带明确有效期且未过期的复旦域 Cookie（恢复时即消费删除）；未装 Chrome 时回退 Edge 并保持 `--disable-sync`。
- **Linux（`systemd-creds` + `sudoers`）**：[deploy/rn-credentials-admin.py](../deploy/rn-credentials-admin.py) 仅限 `root` 运行，以 `systemd-creds --with-key=host` 将凭据写入 `/var/lib/fudan-mcp-secrets/`（目录 `0700`、文件 `0600`），配套只读解密脚本 `deploy/read-rn-*` 与 `NOPASSWD: NOLOG_INPUT: NOLOG_OUTPUT:` 的 `sudoers` 模板（配置后用 `visudo -cf` 与 `visudo -c` 校验）。**升级时须同步更新两份 helper（[deploy/read-rn-credential](../deploy/read-rn-credential)、[deploy/read-rn-mail-credential](../deploy/read-rn-mail-credential)，含 `# fdu-mcp-supports-check`）以及对应的两份 sudoers（[deploy/rn-credentials.sudoers](../deploy/rn-credentials.sudoers)、[deploy/rn-mail-credential.sudoers](../deploy/rn-mail-credential.sudoers)）以支持精确的 `--check` 参数**，否则默认模式不会自动探测对应只读工具。以下命令按需单独运行，管理员通过标准输入提供一行 JSON，输入后按 Ctrl+D 结束（如 `{"username":"学号","password":"密码"}`）：
  ```sh
  sudo /usr/bin/python3 /opt/fudan-course-mcp/deploy/rn-credentials-admin.py store        # UIS 凭据
  sudo /usr/bin/python3 /opt/fudan-course-mcp/deploy/rn-credentials-admin.py store-forum  # 茶楼凭据（自动带 revision）
  ```
  停用时把子命令换为 `remove`（同时移除 UIS 与 TOTP）或 `remove-forum`。
  食堂 TOTP 配置见 [deploy/uis-totp.md](../deploy/uis-totp.md)。助手脚本及其上级目录须归管理员所有，服务账户仅具读执行权限。
- **体育场馆独立 CAS**：`booking.fudan.edu.cn` 使用独立 CAS service；未登录自动重登一次失败会留下 `automatic-login.pending` 并返回 `login_required`，此时需重跑 `login --venue`（自动恢复通过 `venue.ready()` 成功后清除标记）。详见 [deploy/venue.md](../deploy/venue.md)。

---

## 旦挞茶楼与学生云邮箱配置

### 旦挞茶楼（`forum` 模块）

1. **WebVPN 模式（推荐）**：启动前设置 `FDU_FORUM_CONNECTION=webvpn`（经 [fdu_mcp/campus_gateway.py](../fdu_mcp/campus_gateway.py) 固定白名单路由访问，不接受任意主机）。
   - 网关 Cookie 存 `forum/gateway-session.json`（确认时间存 `forum/gateway-last-success.json`），茶楼令牌存 `forum/webvpn-token.json`。
   - 可运行 `uv run --no-sync python -m fdu_mcp forum-login` 登录，或用 `forum-session-status` 查看 `cookie_file_updated_at`、`observed_access_at`、`cookie_expirations`、`session_cookies`（不输出 Cookie 值或凭据）。
   - 若 Linux 托管了茶楼凭据且被拒，会将该次 `revision` 写入 `forum/rejected-forum-revision`，避免反复重试错误凭据。
2. **本地 CLI 模式（非 Windows）**：设置 `FDU_FORUM_CLI` 为 `danta` 绝对路径。但标签筛选/搜索、板块列表（`fudan_forum_divisions`）、个人消息/收藏/关注/发帖回复记录、课评、回复、发帖与点赞仅支持 WebVPN 模式；CLI 模式下调用这些能力返回 `unsupported`。
3. 请遵守 [旦挞社区服务使用协议](https://danxi.fduhole.com/doc/community-user-agreement)；帖子、消息与课评均为外部用户内容，仅作数据展示。

### 学生云邮箱（`@m.fudan.edu.cn`）

1. 在网页端开启 **IMAP/SMTP 服务**并生成**客户端专用密码**（勿用 UIS 主密码）。收信为 `imap.exmail.qq.com:993`（SSL/TLS），发信为 `smtp.exmail.qq.com:465`（SSL/TLS）。
2. 当前仅通过 Linux 凭据助手读取 `@m.fudan.edu.cn` 邮箱与客户端专用密码：
   ```sh
   sudo /usr/bin/python3 /opt/fudan-course-mcp/deploy/rn-credentials-admin.py store-mail   # stdin 传 {"username":"学号@m.fudan.edu.cn","password":"专用密码"}
   ```
   停用时将子命令换成 `remove-mail`，也可在网页端撤销专用密码。
3. 启用方式：默认 `serve` 或 `--preset full` 在 Linux 检测到已保存邮箱专用密码（且未传 `--no-auto-tools` 或 `--student-mail-send`）时自动加入收件箱读信，不开放发信；`--module` 或 `daily`/`selection`/`academic` 预设不探测。显式传 `--student-mail`（或仅读信时传 `--module mail`）开启读信；发信必须显式传 `--student-mail` 或 `--student-mail-send` 且未加 `--read-only`（`--student-mail-send` 不自动增加读信）。
4. **隐私与附件边界**：
   - 收件箱查询与读信使用 `INBOX` 只读模式和 `BODY.PEEK`，不修改未读状态。关键词检索单次最多核对 `200` 封及每封前 `64 KiB`；触及上限或正文截断时返回 `partial`。
   - `fudan_student_mail_send` 支持通过 OpenAI `fileParams` 传入可选附件：最多 `5` 个，单文件 ≤ `10 MiB`，总计 ≤ `15 MiB`；下载要求不含凭据且解析为公网 IP 的 HTTPS 链接，固定 IP 连接、不走环境代理（`trust_env=False`）、最多 `3` 次重定向、仅允许 `identity` 编码且不复用 Cookie。

---

## 本地沙箱与隐私安全

- **状态目录与权限**：macOS `~/Library/Application Support/fudan-course-mcp`，Linux `~/.local/state/fudan-course-mcp`，Windows `%LOCALAPPDATA%\fudan-course-mcp`。POSIX 下拒绝 `root` 启动浏览器，设置 `umask 077` 并校验目录与 `chromium/` 为当前用户独占、非符号链接且权限 `0700`。
- **浏览器与 IPC 隔离**：已禁用密码保存、自动填充、云同步、后台联网、崩溃上报、Service Worker 与下载，固定 `Asia/Shanghai` / `zh-CN`。登录浏览器 IPC 在 POSIX 使用 `0600` 的 `browser.sock`，Windows 使用 `127.0.0.1` 随机端口并凭 `browser.tcp.json` 令牌经 `hmac.compare_digest` 校验。
- **出站与数据边界**：eLearning PDF 仅访问 `elearning.fudan.edu.cn` 时带 Cookie，跳转 `elearning.obs.fudan.edu.cn` 时不转发 Cookie，并校验 `%PDF-` 文件头与 `5 MiB` 上限。`performance-v2.sqlite3` 不存储 URL、用户输入、业务正文或异常文本；`public-notices-v1.sqlite3` 仅缓存公开通知/在馆索引与学期/教学周/开课/大纲目录，不存成绩、个人课表或作业。
- 清除会话与保留范围（含 `clear-session --yes` 不会删除的文件）见 [operations.md](operations.md#数据保留与清理)。
