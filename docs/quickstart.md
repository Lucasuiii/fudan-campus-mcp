# 快速开始

本文介绍 Fudan Campus MCP 的环境准备、安装、首次登录与启动参数规则。各模块完整工具清单与精确数量见 [工具清单](tools.md)，客户端接入见 [客户端接入](clients.md)，自动重登、凭据托管与会话清除见 [认证与凭据](authentication.md)，返回状态码、缓存与排障见 [运行与排障](operations.md)。

> **网络前提**
> 本项目为自托管工具，在你自己的设备或服务器上运行并保存独立复旦 UIS 会话。部分校内服务（如内网「在线课表」空教室查询）需在校园网或复旦官方 WebVPN 下访问。

---

## 1. 准备运行环境

| 依赖项 | 最低要求 | macOS | Ubuntu / Debian | Windows |
| :--- | :--- | :--- | :--- | :--- |
| **Python** | 3.11 及以上 | `brew install python@3.12` | `sudo apt install python3 python3-venv` | 安装官方 Python 3.11+ |
| **uv** | 包管理器 | `brew install uv` | `curl -LsSf https://astral.sh/uv/install.sh \| sh` | 按 uv 官方方式安装 |
| **浏览器** | Chrome / Chromium / Edge | 安装桌面版 [Google Chrome](https://www.google.com/chrome/) | 安装 Google Chrome 或 `sudo apt install chromium` | 安装 Google Chrome，或直接使用系统自带 Microsoft Edge |
| **Poppler**（可选） | 提供 `pdftotext` | `brew install poppler` | `sudo apt install poppler-utils` | 可选安装 Poppler 并加入 `PATH` |
| **Node.js**（可选） | 提供 `node` | `brew install node` | 按需安装 | 按需安装 |

**浏览器检测与回退规则**（对应 `fdu_mcp/browser.py`）：

- **macOS**：使用系统安装的 Google Chrome（`channel="chrome"`）。
- **Linux**：若存在 `/usr/bin/google-chrome`，优先使用 Chrome；否则使用 `/usr/bin/chromium`。
- **Windows**：依次检查 `%LOCALAPPDATA%`、`%PROGRAMFILES%`、`%PROGRAMFILES(X86)%`（当 MCP 客户端未传入 `PROGRAMFILES` 时，补充检查 `%HOMEDRIVE%\Program Files` 与 `%HOMEDRIVE%\Program Files (x86)`）下的 `Google\Chrome\Application\chrome.exe`。检测到则使用 Chrome，未检测到则自动回退到系统自带的 **Microsoft Edge**（`channel="msedge"`），并保留 `--disable-sync` 以避免同步 Windows 账号。

**可选依赖说明**：

- **Poppler（`pdftotext`）**：用于 `fudan_course_exams` 补充解析教务公开排考 PDF，以及 `fudan_elearning_read_file` 提取 eLearning 课程 PDF 文本（单文件上限 5 MiB、每次最多 3 页，不支持 OCR）。缺少 `pdftotext` 不影响个人课表与教务「我的考试」等核心功能。
- **Node.js（`node`）**：体育场馆模块优先尝试通过轻量 HTTP 会话处理站点质询；未安装 `node` 时仍可回退到专用浏览器路径。体育场馆预约与定时抢场详情见 [deploy/venue.md](../deploy/venue.md)。

---

## 2. 克隆仓库并同步依赖

```sh
git clone https://github.com/Lucasuiii/fudan-campus-mcp.git
cd fudan-campus-mcp
uv sync --locked
```

可选：执行单元测试确认本地依赖就绪：

```sh
uv run --no-sync python -m unittest discover -s tests
```

---

## 3. 首次登录与会话初始化

如果只想验证公开通知查询，可以直接跳到[客户端接入](clients.md)，暂时跳过登录。

本项目使用独立的专用浏览器 Profile 保存学校会话，不会读取日常浏览器的 Cookie 或密码：

- **macOS**：`~/Library/Application Support/fudan-course-mcp`（强制当前用户独占与权限 `0700`）
- **Linux**：`~/.local/state/fudan-course-mcp`（强制当前用户独占与权限 `0700`）
- **Windows**：`%LOCALAPPDATA%\fudan-course-mcp`（若未设置 `LOCALAPPDATA`，回退到 `~\AppData\Local\fudan-course-mcp`）

### 启动登录浏览器

在项目根目录执行：

```sh
# macOS（推荐：自动创建 0700 状态目录、添加 Time Machine 备份排除，并透传全部参数）
./deploy/login-mac

# Linux / Windows / 通用方式
uv run --no-sync python -m fdu_mcp login
```

`login` 支持以下互斥启动参数（`./deploy/login-mac` 同样支持透传，例如 `./deploy/login-mac --venue`）：

| 启动参数 | 打开的入口页 | 完成后的终端命令 | 说明 |
| :--- | :--- | :--- | :--- |
| *（无参数）* | 教务个人课表页（`fdjwgl.fudan.edu.cn` 或已登记入口） | `jwgl` | 待页面显示**本科个人课表**后输入 `jwgl`，看到 `已确认入口` 即登记成功 |
| `--webvpn` | 学校官方 WebVPN（`webvpn.fudan.edu.cn`） | `forum` / 查一次空教室 | 校外访问内网「在线课表」时，**保持专用浏览器开启**并通过 MCP 查一次空教室以建立网关会话；访问旦挞茶楼时可输入 `forum` |
| `--library` | 图书馆空间预约首页（`libsrs.fudan.edu.cn`） | `library` | 完成 UIS 登录并进入图书馆预约首页后，输入 `library` 验证并保存会话 |
| `--canteen` | 复旦「食堂情况」页面 | `canteen` | 完成 UIS 登录与学校要求的认证后，看到「食堂情况」时输入 `canteen` 验证并保存会话 |
| `--ecard` | 校园一卡通消费查询（`ecard.fudan.edu.cn`） | *（无需确认命令）* | 完成 UIS 登录并看到「消费查询」页面后，即可直接通过 MCP 查询 |
| `--venue` | 体育场馆预约专题页（`booking.fudan.edu.cn`，专题 48） | `venue` | 完成 UIS 登录并加载体育场馆预约页后，输入 `venue` 验证会话（仅 `--venue` 模式支持该命令） |

> 在同一登录终端内输入 `done` 并回车即可关闭专用浏览器。

### 常用附加命令

- **体育场馆会话校验**（登录完成并退出后执行）：

  ```sh
  uv run --no-sync python -m fdu_mcp venue-check --day YYYY-MM-DD
  ```

- **旦挞茶楼独立登录与状态查看**（需先配置 `FDU_FORUM_CONNECTION=webvpn`，且具备可用 WebVPN 会话或已托管 UIS 凭据）：

  ```sh
  # 在交互终端输入茶楼邮箱与密码（密码无回显）
  uv run --no-sync python -m fdu_mcp forum-login

  # 查看网关 Cookie 更新与到期时间（不输出 Cookie 或凭据值）
  uv run --no-sync python -m fdu_mcp forum-session-status
  ```

  > 茶楼发帖（`fudan_forum_post`）、回复、点赞、板块列表、标签筛选/搜索、通知消息、个人动态与旦挞课评均**仅支持 `FDU_FORUM_CONNECTION=webvpn` 模式**（且不要设置 `FDU_FORUM_CLI`）。Windows 暂不支持本地 `danta` CLI。

- **保持与重登**：关闭专用浏览器后，只要学校会话仍有效即可直接查询。若遇到 `login_required` 且未配置自动重登或触发验证码/二次验证，重新运行对应 `login` 命令人工完成即可。自动重登（macOS Keychain、Windows DPAPI / TOTP、Linux `systemd-creds`）与 `clear-session --yes` 见 [认证与凭据](authentication.md)。

---

## 4. 启动方式与权限模式

> **重要：`stdio` 由 MCP 客户端启动**
> `deploy/stdio`、`deploy/stdio.cmd` 与 `python -m fdu_mcp serve` 都是通过标准输入/输出（`stdio`）通信的 MCP 进程，**请勿在终端手动启动并等待客户端“自动连上”**。正确做法是将启动命令配置到客户端（见 [客户端接入](clients.md)），由客户端自动拉起并管理进程生命周期。

### 部署脚本与直接调用 `python -m fdu_mcp`

仓库提供的两个启动脚本会自动切换工作目录到仓库根目录，并默认以 **只读模式（`--read-only`）** 启动（进程启动时仍按下方规则根据已保存凭据自动加入只读工具，发信保持关闭）：

- **macOS / Linux**：[deploy/stdio](../deploy/stdio)
  ```sh
  exec .venv/bin/python -m fdu_mcp serve --read-only "$@"
  ```
- **Windows**：[deploy/stdio.cmd](../deploy/stdio.cmd)
  ```bat
  "%PROJECT_DIR%\.venv\Scripts\python.exe" -m fdu_mcp serve --read-only %*
  ```

在客户端配置中推荐直接填写上述脚本的**绝对路径**。如需启用写入操作或学生云邮箱发信，请**不要**使用 `deploy/stdio` / `deploy/stdio.cmd`，而应改为直接调用 `.venv/bin/python`（Windows 为 `.venv\Scripts\python.exe`）运行 `python -m fdu_mcp serve ...`，**同时必须将工作目录（`cwd`）设为仓库根目录**。

### 工具预设

在客户端的启动参数中加入 `["--preset", "daily"]`，重新连接后，模型只会看到日常查询需要的工具和服务状态。可选预设如下。

| 预设 | 适用范围 |
| --- | --- |
| `daily` | 日程与作业、周课表、考试、空教室、图书馆人数和空座、食堂人流、校车 |
| `selection` | 学期、已选课程、开课查询、大纲、培养方案、周课表、旦挞课评 |
| `academic` | 教务与 eLearning，工具范围同 `--module academic` |
| `full` | 等同于不指定预设，加载教务、校园、旦挞，并按已保存凭据自动加入只读一卡通与（Linux）邮箱读信；发信仍须显式开启 |

`--preset` 与 `--module` 不能同时使用。预设不会改变启动脚本的只读限制。工具数见[自动生成的清单](tools.md)。

**默认自动探测仅在未指定 `--module` 的 `serve` 或 `--preset full` 下执行**：仅检查本地已保存凭据是否存在（不存新凭据、不联网），UIS 对应一卡通只读，Linux 邮箱专用密码对应收件箱读信，发信仍须显式开启；可加 `--no-auto-tools` 禁用探测。`daily`、`selection`、`academic` 预设与 `--module` **不探测**，如需同时查饭卡和读邮件，请显式传入扩展开关，例如 `["--preset", "daily", "--ecard", "--student-mail"]`。一卡通使用 UIS 登录，学生邮箱另需[客户端专用密码](authentication.md)。

### `serve` 参数规则

以下规则对应 `fdu_mcp/__main__.py` 的 `configure_tools` 与 `grab.register`：

- **`--read-only`**：移除全部写入工具（图书馆预约、体育场馆预约/取消、定时抢场登记/撤销、茶楼回帖、发帖与点赞、邮件发送），并在定时抢场工具中仅保留查询状态（`fudan_venue_grab_status`）。
- **`--module <模块>`**（可重复，可选值：`academic`、`campus`、`forum`、`mail`、`ecard`）：指定后**不探测**已保存凭据。未指定模块或预设（或使用 `--preset full`）时默认加载 `academic`、`campus`、`forum`，并按已保存凭据自动加入只读 `ecard` 与（Linux）`mail` 读信。`fudan_system_status` 始终注册；`fudan_venue_grab_status` 在默认模式、`full` 预设或显式选择 `campus` 模块时注册。
- **`--no-auto-tools`**：在默认 `serve` 或 `--preset full` 下禁用凭据自动探测（显式扩展开关不受影响）。
- **`--ecard`**：在当前模块集合上显式增开 `ecard` 模块（即使 `--module` 未列出 `ecard` 也会加入）。
- **`--student-mail`**：显式启用学生云邮箱工具（配合 `--read-only` 时仅开放只读检索与读信；不加 `--read-only` 时同时开放发信）。**注意**：若同时传入了 `--module`，`--student-mail` **不会**自动添加 `mail` 模块，必须同时写上 `--module mail`（或省略 `--module`）。
- **`--student-mail-send`**：仅启用邮件发信工具（**不自动增加读信**，即使已保存邮箱专用密码或同时传了 `--module mail`；若同时加了 `--read-only`，发信工具仍会被移除）。

> **升级提示**：自动探测依赖本地无弹窗检查——macOS 需重建 `keychain-helper`，Windows 直接检查 `uis-credential.dpapi`，Linux 需同步更新两份 `read-rn-*` helper 与对应 `sudoers` 以支持精确 `--check`。详见[自动重登与凭据托管](authentication.md#进阶自动重登与凭据托管)。

### 常见启动场景对照

所有场景的精确工具数、明细与读写属性请查阅 [工具清单](tools.md)。

| 使用场景 | 客户端启动命令（macOS / Linux） | 权限说明 |
| :--- | :--- | :--- |
| **只读 · 仅教务与 eLearning（推荐起步）** | `/绝对路径/to/fudan-campus-mcp/deploy/stdio --module academic` | 仅加载教务、eLearning 和服务状态 |
| **只读 · 教务 + 校园空间** | `/绝对路径/to/fudan-campus-mcp/deploy/stdio --module academic --module campus` | 含空教室、图书馆空座、食堂、宿舍电量、校车、体育馆可约时段与抢场状态查询 |
| **只读 · 默认入口（教务 + 校园空间 + 茶楼）** | `/绝对路径/to/fudan-campus-mcp/deploy/stdio` | 默认只读；按已保存凭据自动加入只读一卡通与（Linux）邮箱读信，发信保持关闭；加 `--no-auto-tools` 可关闭探测 |
| **只读 · 仅旦挞茶楼** | `/绝对路径/to/fudan-campus-mcp/deploy/stdio --module forum` | 仅茶楼与课评只读工具（新能力需 `FDU_FORUM_CONNECTION=webvpn`） |
| **只读 · 默认 + 校园一卡通** | `/绝对路径/to/fudan-campus-mcp/deploy/stdio --ecard` | 显式增开饭卡余额、流水与汇总（适合未探测或需强制开启时） |
| **只读 · 仅校园一卡通** | `/绝对路径/to/fudan-campus-mcp/deploy/stdio --module ecard` | 仅校园一卡通工具 |
| **只读 · 含邮箱与饭卡** | `/绝对路径/to/fudan-campus-mcp/deploy/stdio --student-mail --ecard` | 开放全部只读工具（邮箱仅收件箱检索与读信） |
| **读写 · 含预约与茶楼发布** | `.venv/bin/python -m fdu_mcp serve`（须设 `cwd` 为仓库根目录） | 在默认模块上开放预约、取消、茶楼回帖/发帖/点赞与定时抢场登记/撤销（见下方确认规则） |
| **读写 · 全功能（含发信与饭卡）** | `.venv/bin/python -m fdu_mcp serve --student-mail --ecard`（须设 `cwd` 为仓库根目录） | 开放全部模块读写能力 |

> **写入确认规则**：
> - 对外写入（`fudan_library_book_seat`、`fudan_venue_book`、`fudan_venue_cancel`、`fudan_forum_reply`、`fudan_forum_post`、`fudan_forum_like`、`fudan_student_mail_send`）须先取得用户明确授权**并传 `confirm=true`**。
> - 定时抢场登记/撤销（`fudan_venue_grab_schedule`、`fudan_venue_grab_cancel`）仅修改本地任务表，**无需 `confirm=true`，但仍须用户明确授权**（如明确场地、时段或待撤销任务）；在 `--read-only` 下同样会被屏蔽。
>
> Windows 下将 `deploy/stdio` 替换为 `deploy\stdio.cmd`，将 `.venv/bin/python` 替换为 `.venv\Scripts\python.exe`。
> 使用学生云邮箱前，请按 [认证与凭据](authentication.md) 配置 `@m.fudan.edu.cn` 客户端专用密码。
> 使用体育场馆定时抢场功能前，请按 [deploy/venue.md](../deploy/venue.md) 配置系统定时任务。

## 5. 接入后先做免登录验证

完成 [客户端接入](clients.md) 后，建议**先不登录 UIS**，直接在客户端里向 Agent 提问以确认 MCP 通道已通：

- *「查一条最新的复旦教务通知。」*（`fudan_jw_notices`，免登录）
- *「列出支持查询的学校部门和院系，再看一条研究生院最新通知。」*（`fudan_school_notices`，免登录）
- 若已加载 `campus` 模块，也可免登录查询各图书馆实时在馆人数（`fudan_library_occupancy`）。

下一步请前往 [客户端接入](clients.md) 将服务注册到你的 AI Agent / MCP 客户端。
