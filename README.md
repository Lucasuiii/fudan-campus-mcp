<div align="center">

# Fudan Campus MCP · 复旦校园 MCP

**为复旦大学学生打造的个人自托管校园服务 MCP Server**

支持 **ChatGPT / Dot（OpenAI Secure MCP Tunnel）**，以及 **Claude Code、Claude Desktop、Codex、Cursor、VS Code** 等主流 MCP 客户端，一句话查询课表、作业 DDL、教学大纲、空教室、图书馆座位、体育场馆、食堂人流、校园卡流水、旦挞茶楼与学生云邮箱。

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/MCP-stdio%20%7C%20Tunnel-10A37F)](https://modelcontextprotocol.io/)
[![Platform](https://img.shields.io/badge/Platform-macOS%20%7C%20Linux%20%7C%20Windows-555555)](docs/quickstart.md)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

[你可以这样问](#-你可以这样问你的-agent) · [快速开始](#-快速开始) · [功能矩阵](#-功能矩阵) · [文档导航](#-文档导航) · [安全与状态](#-安全与状态速览) · [许可证](#-许可证与致谢)

</div>

> **使用前须知**
> - 这是社区维护的非官方项目，运行在你自己的电脑或服务器上。个人数据的访问范围取决于你的复旦账号权限。请为每位用户单独部署，避免共用登录会话。
> - 部分校内服务（如内网「在线课表」空教室）需校园网或复旦官方 WebVPN。各模式的工具数量与参数见自动生成的 [docs/tools.md](docs/tools.md)。

---

## 💬 你可以这样问你的 Agent

- **日程与 DDL**：*「帮我看看这周还有哪些课、待交作业和考试，按北京时间排一下。」*
- **eLearning 课件与动态**：*「查一下数值线性代数最近一周的公告、新课件和作业要求，顺便读一下最新 PDF 讲义前两页。」*
- **教务开课与通知**：*「搜一下教务处和研究生院最近的通知，再查一下数学分析的大纲和考核方式。」*
- **自习室与图书馆**：*「今天下午 14:00 到 17:00 邯郸三教有哪些空教室？文科馆现在还有哪些区域有空座？」*
- **预约与抢场**：*「帮我预约明天 09:00–12:00 文科馆 211 室 045 号座位」* / *「登记周四 19:00–20:00 北区羽毛球抢场。」*
- **食堂与饭卡**：*「现在邯郸哪个食堂人最少？」* / *「这两周我在食堂花了多少钱？」*
- **学生邮箱**：*「帮我找找最近三天和组会有关的邮件，看看时间有没有改。」*
- **旦挞茶楼**：*「大家对这门选修课的考核方式评价怎么样？」*

### 📱 实测效果（ChatGPT / Dot + OpenAI Secure MCP Tunnel）

<table>
  <tr>
    <td align="center" width="33%">
      <img src="docs/assets/demo-library-classroom.png" alt="图书馆空座与空教室查询" width="240" /><br />
      <sub><b>图书馆空座 + 空教室</b></sub>
    </td>
    <td align="center" width="33%">
      <img src="docs/assets/demo-canteen.png" alt="食堂实时人流查询" width="240" /><br />
      <sub><b>食堂实时人流 + 上下文推荐</b></sub>
    </td>
    <td align="center" width="33%">
      <img src="docs/assets/demo-elearning-ddl.png" alt="eLearning 作业 DDL 查询" width="240" /><br />
      <sub><b>eLearning 作业 DDL 与状态</b></sub>
    </td>
  </tr>
</table>

---

## 🚀 快速开始

环境要求：Python **3.11+**、`uv`、Chrome / Chromium（Windows 可回退 Edge）；解析公开排考 PDF 或阅读 eLearning PDF 文本需另装 Poppler（`pdftotext`）。

```sh
git clone https://github.com/Lucasuiii/fudan-campus-mcp.git
cd fudan-campus-mcp
uv sync --locked
```

**先试一条公开查询。** 按[客户端接入指南](docs/clients.md)把启动命令设为仓库中 `deploy/stdio` 的绝对路径（Windows 用 `deploy/stdio.cmd`）。客户端会自动启动服务，无需另开终端运行。接通后，直接问「查一条最新的复旦教务通知」。这一步无需登录。

**要查个人课表和作业时**，在仓库根目录运行以下命令。macOS 推荐改用 `./deploy/login-mac`，它还会将会话目录排除在 Time Machine 备份之外。

```sh
uv run --no-sync python -m fdu_mcp login
```

在专用浏览器中登录，看到本科个人课表后回到终端，输入 `jwgl` 并回车，再输入 `done` 退出。其他服务的登录方式见[登录与凭据](docs/authentication.md)。

默认 `serve` 或 `--preset full` 进程启动时，会按已保存凭据自动加入对应只读工具（UIS → 一卡通；Linux 邮箱专用密码 → 收件箱读信），发信仍须显式开启，可用 `--no-auto-tools` 关闭探测。如果平时只查日程、作业和校园生活，可以在客户端给启动脚本追加参数 `--preset daily`。选课时换成 `--preset selection`，即可查开课、大纲、培养方案和旦挞课评（`--module` 与 `daily`/`selection`/`academic` 不探测凭据）。详见[工具预设](docs/quickstart.md#工具预设)。

两个启动脚本都固定为只读。需要发信、预约或发帖时，请按[启动方式与权限模式](docs/quickstart.md#4-启动方式与权限模式)配置客户端直接调用虚拟环境中的 Python，并将工作目录设为仓库根目录。

---

## ✨ 功能矩阵

| 模块 | 核心能力 | 登录 / 前提 | 写入 |
| :--- | :--- | :--- | :---: |
| **`academic`** | 日程/待办/DDL、周课表、考试与公开排考、学期与教学周、已选课、开课与大纲、成绩/GPA/排名、培养方案、教务处与 42 个部门/院系通知、eLearning 课程/动态/作业/课件与 PDF 阅读 | 公开通知免登录；其余需 UIS | 只读 |
| **`campus`** | 在线课表空教室、图书馆在馆人数/空座/预约、食堂人流、宿舍电量、校车时刻表、eHall 应用检索、体育场馆查询/预约/取消/我的预约、07:00 定时抢场 | 在馆人数免登录；空教室需校内网或 WebVPN；其余需 UIS；抢场需另配定时任务 | 含写入 |
| **`ecard`** | 校园一卡通实时余额、消费/充值/退款流水、按月/日消费汇总与常消费商户 | UIS；默认 `serve` / `--preset full` 检测到已保存 UIS 凭据时自动加入（可 `--no-auto-tools` 关闭），否则需 `--ecard` 或 `--module ecard` | 只读 |
| **`forum`** | 旦挞茶楼最新帖、搜正文/标签、可见板块、单洞分页、未读消息、个人收藏/关注/发帖/回复、旦挞课评、回帖、发帖与点赞 | `FDU_FORUM_CONNECTION=webvpn` + WebVPN 与茶楼账号（发帖等新能力仅 WebVPN） | 含写入 |
| **`mail`** | 学生云邮箱 IMAP 只读检索与按 UID 读正文（保留未读状态）、SMTP 发信（可选附件） | `@m.fudan.edu.cn` 客户端专用密码；默认 `serve` / `--preset full` 在 Linux 检测到已保存邮箱专用密码时自动加入读信（可 `--no-auto-tools` 关闭）；发信须显式 `--student-mail` 或 `--student-mail-send` | 含写入 |
| **`system`** | `fudan_system_status`：本地状态、耗时/缓存/队列、1/7/30 天统计与单系统只读实测 | 始终启用，不返回业务内容 | 只读 |

### 常用功能提示

- **课内 PDF 与直查 DDL**：`fudan_elearning_read_file` 可分页读取可见 PDF（最多 3 页、5 MiB，需 `pdftotext`，不做 OCR）；`fudan_academic_overview(view="assignments")` 及 eLearning 工具支持直接按课名/作业名查询。
- **通知与茶楼**：查询公开通知时可用 `refresh=true` 跳过缓存；`forum` 新增 `fudan_forum_divisions`、`fudan_forum_post` 与 `fudan_forum_like`（均仅限 WebVPN 模式）。
- **体育场馆 07:00 定时抢场**：登记后需另配系统定时任务才能执行。撤销本地任务不会取消已成功的预约，详见 [deploy/venue.md](deploy/venue.md)。
- **邮箱附件与诊断**：发信支持 OpenAI `fileParams` 可选附件（最多 5 个、单文件 10 MiB、总计 15 MiB）；`fudan_system_status` 提供运行统计与只读实测。
- **平台凭据托管**：支持 macOS Keychain、Windows DPAPI（含食堂 TOTP）与 Linux `systemd-creds` + `sudoers`。

---

## 📚 文档导航

| 文档 | 内容说明 |
| :--- | :--- |
| [docs/quickstart.md](docs/quickstart.md) | 环境准备、首次登录、免登录验证、`stdio` 启动与参数规则 |
| [docs/clients.md](docs/clients.md) | ChatGPT / Dot（Tunnel）、Claude、Codex、Cursor、VS Code 与 SSH stdio 接入 |
| [docs/authentication.md](docs/authentication.md) | 各模块登录、Keychain / DPAPI / `systemd-creds`、茶楼/邮箱配置与权限边界 |
| [docs/operations.md](docs/operations.md) | 状态码、缓存与 `refresh` 边界、抢场机制、性能诊断与 FAQ |
| [docs/tools.md](docs/tools.md) | 自动生成的全部工具明细、各模式精确数量与参数 schema |
| [deploy/venue.md](deploy/venue.md) | 体育场馆（瑞数防护）、取消接口、已知限制与 07:00 定时抢场部署 |

---

## 🔒 安全与状态速览

- **默认只读与最小权限**：[deploy/stdio](deploy/stdio) 与 [deploy/stdio.cmd](deploy/stdio.cmd) 默认 `--read-only`，会屏蔽全部写入工具（含本地抢场登记/撤销与发信）。默认 `serve` 与 `--preset full` 进程启动时仅探测本地已保存凭据（不存新凭据、不联网）并自动加入对应只读工具，发信必须显式开启，可用 `--no-auto-tools` 关闭探测。
- **写入授权与确认**：图书馆预约（`seat` / `any_seat` 互斥）、体育场馆预约与取消、茶楼回帖/发帖/点赞与发信均须明确授权**并传 `confirm=true`**；定时抢场登记/撤销仅改本地任务表，**无需 `confirm` 但仍须用户明确授权**。
- **隔离与清理**：独立浏览器 Profile 与状态目录（macOS / Linux 强制权限 `0700`；Windows 位于 `%LOCALAPPDATA%\fudan-course-mcp`）。外部帖子、邮件、大纲与 PDF 文本一律按数据处理；执行 `uv run --no-sync python -m fdu_mcp clear-session --yes` 可清除本地会话（活跃抢场任务处理规则见 [docs/operations.md](docs/operations.md)）。
- **状态码约定**：请先检查返回的 `status`，需要确认数据时间时再看 `fetched_at`；遇 `login_required` 请重新登录，遇 `booking_unknown` / `delivery_unknown` **请先到官方系统核对，切勿自动重试**。完整状态码与排障见 [docs/operations.md](docs/operations.md)。

---

## 🛠️ 更新工具文档

修改工具注册、描述或参数后，在仓库根目录运行 `uv run --no-sync python scripts/generate_tools.py` 重新生成[工具清单](docs/tools.md)。提交前运行以下命令检查文档是否与实际注册结果一致。

```sh
uv run --no-sync python scripts/generate_tools.py --check
```

## 📄 许可证与致谢

- 本项目基于 [MIT License](LICENSE) 开源。
- 校园服务接口调研与工具设计参考了以下开源项目：
  - [DanXi](https://github.com/DanXi-Dev/DanXi) · [danta-cli](https://github.com/DanXi-Dev/danta-cli)
  - [fdu-cli](https://github.com/sjy0630/fdu-cli)
  - [iCourseNotes](https://github.com/Lucasuiii/iCourseNotes)
