# Fudan Campus MCP · 复旦校园 MCP

个人自托管 MCP，通过 stdio 向 Codex 等客户端提供复旦校园服务。每位使用者在自己的运行环境登录，使用独立浏览器会话。

这是社区自用项目，与复旦大学官方服务的使用权限各自独立。部分功能需要校园网或学校 WebVPN。

## 功能

| 功能 | 工具 |
| --- | --- |
| 教务与日程 | 周课表、普通考试、学期及教学周、公开教务通知、本科开课、个人课程、教学大纲、今日与本周汇总 |
| eLearning | 当前课程、作业截止及详情、课程公告、课件 |
| 校园空间 | 教室排课和空教室、图书馆空座、经确认的座位预约 |
| 校园生活 | 食堂人数 |
| 学生云邮箱 | 最近邮件、按北京时间收件日期和关键词筛选、按 UID 读信、经确认的纯文本发信 |

空教室指查询时段未显示排课的教室，现场开放情况以学校安排为准。邮箱检索和正文查询使用 IMAP 只读模式，保留邮件已读状态。查询会区分无记录、需要登录、来源未配置、请求失败、结构变化和部分结果。

空教室每次读取并核对当前排课页，楼名和楼栋代码可在专用状态目录复用 6 小时。返回页与已知楼栋映射不符时会重新读取楼栋目录。

用 `fudan_academic_overview(view="todo")` 查本周考试与待交作业，平台无法确认提交状态的作业会标为待核对。原日程使用 `view="agenda"`。可用 `window="next_7_days"` 查看含今天的未来 7 天，或用 `window="overdue"` 查看最近 30 天已经逾期的待交与待核对作业。可按课程名或课程代码筛选。

`fudan_elearning_course_updates` 按课程 ID 合并近期公告和作业更新，返回来源链接及各来源状态。课程更新汇总的公告查询最多等待 4 秒，超时可保留已读取的作业。

`fudan_elearning_course_files` 可按文件名和分页查课件元数据与 Canvas 预览页。`fudan_elearning_assignment_detail` 使用作业列表里的 ID 获取说明、开放和关闭时间、提交方式、平台提供的可提交状态和课程内附件预览页。

公开排考 PDF 文本缓存 6 小时，响应返回真实抓取时间。

公开教务通知列表支持标题关键词、发布日期和分页。使用 `fudan_jw_notice_detail` 打开列表中的通知，读取正文和站内附件链接。部分正文需要 UIS。开课查询还可返回课程代码、限选与已选人数、考核方式、授课语言及课程类型，字段以学校公布为准。

## 安装和启动

需要 macOS 或 Linux、Python 3.11 以上、uv 和系统安装的 Google Chrome。Linux 还支持位于 `/usr/bin/chromium` 的 Chromium。公开排考的 PDF 补充查询依赖 Poppler 的 `pdftotext`。

```sh
uv sync --locked
uv run --no-sync python -m unittest discover -s tests
./deploy/stdio
```

把 [Codex 示例](deploy/codex.toml.example) 合并到客户端配置，并将其中的路径改为本机项目路径。SSH 使用同一个 stdio 入口，将项目和浏览器安装在远端，由该运行账户保存会话。远端首次登录需要一个通过私有连接可访问的桌面。

Codex 示例只加载 `academic`，包含教务和 eLearning 的 16 个查询工具。可重复传入 `--module` 加载更多模块，例如 `./deploy/stdio --module academic --module campus`。

| 模块 | 范围 |
| --- | --- |
| `academic` | 教务、课务汇总和 eLearning |
| `campus` | 空教室、图书馆座位和食堂 |
| `mail` | 学生云邮箱查询，需要独立的客户端专用凭据 |

示例启动脚本只注册只读工具。省略模块参数可加载所有默认查询工具，另可用 `--student-mail` 在全量入口同时启用查信和读信。自用实例需要写入能力时，从项目目录运行 `uv run --no-sync python -m fdu_mcp serve --student-mail`，使用前确认预约详情或收件人、主题和正文。

## 登录和会话

1. 在实际运行 MCP 的机器上执行 `uv run --no-sync python -m fdu_mcp login`。Mac 可改用 `./deploy/login-mac`，脚本会把专用状态目录加入 Time Machine 排除范围。
2. 在弹出的专用浏览器完成复旦 UIS 登录。看到本科个人课表后回到终端输入 `jwgl`。
3. 内网空教室需要 WebVPN 时，以 `login --webvpn` 启动，在学校页面登录。浏览器保持打开时先通过 MCP 成功查询一次空教室，以保存 WebVPN 会话。图书馆以 `login --library` 启动，进入首页后输入 `library`。
4. 输入 `done` 关闭登录浏览器。服务器优先复用仍有效的会话；学校要求验证码或二次验证时请在专用浏览器中完成。

专用状态目录在 macOS 为 `~/Library/Application Support/fudan-course-mcp`，在 Linux 为 `~/.local/state/fudan-course-mcp`。该目录应由运行账户独占，并排除在备份和共享范围之外。清除专用浏览器会话可运行 `uv run --no-sync python -m fdu_mcp clear-session --yes`。凭据和会话各自管理。

Linux 的可选加密凭据助手在 [deploy](deploy/)。助手按专用账户 `fdu-mcp` 与安装路径 `/opt/fudan-course-mcp` 配置。配置时应由管理员保管助手及 sudoers 文件，以 `visudo` 校验权限配置。邮箱用学校邮箱客户端专用密码，使用 `rn-credentials-admin.py store-mail` 接收账户与密码的 JSON 标准输入。通过受控的交互输入提供资料，避免写入命令行参数、日志和文件。可在邮箱侧撤销客户端专用密码，也可由管理员运行 `remove-mail` 移除本机加密凭据。

## 许可证

本项目采用 [MIT 许可证](LICENSE)。

## 致谢

感谢 [DanXi](https://github.com/DanXi-Dev/DanXi) 和 [fdu-cli](https://github.com/sjy0630/fdu-cli) 提供校园服务接入和工具设计参考。
