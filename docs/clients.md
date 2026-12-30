# 客户端接入指南

完成 [快速开始](quickstart.md) 中的依赖安装后，可按本文接入 **ChatGPT / Dot（OpenAI Secure MCP Tunnel）**，或通过标准 `stdio` 接入本地与远端 MCP 客户端。

## 通用配置约定

- **`stdio` 由客户端启动**：`deploy/stdio`、`deploy/stdio.cmd` 与 `python -m fdu_mcp serve` 均通过标准输入/输出（`stdio`）通信，**不要在终端手动启动后等待客户端自动连上**。只需按下方示例写入客户端配置，由客户端自动拉起并管理进程。
- **优先以绝对路径运行部署脚本**：将下文示例中的 `/绝对路径/to/fudan-campus-mcp` 替换为实际克隆目录的绝对路径（Windows 使用 `C:\绝对路径\to\fudan-campus-mcp\deploy\stdio.cmd`）。`deploy/stdio` 与 `deploy/stdio.cmd` 会**自动切换到仓库根目录**，并默认执行 `serve --read-only`：进程启动时仅探测本地已保存凭据（不存新凭据、不联网）并自动加入只读一卡通（UIS）与 Linux 邮箱读信；发信必须显式开启。传 `--no-auto-tools` 可禁用探测；`--module` 或 `daily`/`selection`/`academic` 预设不探测；显式扩展开关原样生效（`--student-mail-send` 不自动增加读信）。既有部署升级须按[凭据托管说明](authentication.md#进阶自动重登与凭据托管)重建 Mac `keychain-helper` 或更新 Linux 两份 helper 与 `sudoers`。
- **直接调用 `python -m fdu_mcp` 必须指定工作目录**：如需启用写入操作、邮件发信或绕开 `deploy/stdio` 默认的 `--read-only`，请将命令改为 `.venv/bin/python`（Windows 为 `.venv\Scripts\python.exe`）的绝对路径、传入 `["-m", "fdu_mcp", "serve", ...]`，**并务必将工作目录（`cwd`）设为仓库根目录**。若客户端不支持 `cwd` 字段，请写一个本地包装脚本先 `cd` 到仓库根目录再 `exec` 启动。
- **模块与确认规则**：参数组合语义见 [快速开始 · 启动方式与权限模式](quickstart.md#4-启动方式与权限模式)，精确工具数与 schema 见 [工具清单](tools.md)。注意：对外写入须 `confirm=true` 与授权；定时抢场登记/撤销**无需 `confirm` 但仍须用户明确授权**（在 `--read-only` 下均会被屏蔽）。
- **超时设置**：首次冷启动浏览器或聚合多个学校站点耗时较长，建议将客户端工具调用超时设为 **90 秒及以上**。
- **旦挞茶楼 WebVPN 模式**：茶楼发帖（`fudan_forum_post`）、回复、点赞、板块列表、标签筛选/搜索、通知消息、个人动态与旦挞课评**仅支持 `FDU_FORUM_CONNECTION=webvpn` 模式**（且不要设置 `FDU_FORUM_CLI`；Windows 必选）。可在客户端的 `env` 字段中配置。

---

## 1. ChatGPT / Dot（OpenAI Secure MCP Tunnel）

通过 **OpenAI Secure MCP Tunnel**，可以在 ChatGPT 或 Dot 中调用运行在你自有设备或常驻服务器上的实例：

```text
ChatGPT / Dot  ──▶  OpenAI Secure MCP Tunnel  ──▶  自托管主机上的 Fudan Campus MCP
```

- **无需开放公网端口**：由运行 MCP 的主机主动向 OpenAI 发起出站 HTTPS 连接；部署在常驻 Linux 主机或云服务器上时，个人电脑关机后依然可用。
- **独立实例部署**：每位使用者在自己的机器上运行 `tunnel-client`，由 `tunnel-client` 拉起本项目的 `deploy/stdio`（绝对路径，只读）或 `.venv/bin/python -m fdu_mcp serve ...`（读写，工作目录设为仓库根目录），并使用自己的复旦 UIS 会话。

### 步骤

1. **创建 Tunnel 并启动 `tunnel-client`**
   - 前往 [OpenAI Platform Tunnels 设置](https://platform.openai.com/settings/organization/tunnels) 创建一条 Tunnel，并准备仅具备 Tunnels 使用权限的运行密钥。
   - 在已完成本项目部署的主机上，参考官方 [Secure MCP Tunnel 文档](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels) 启动 `tunnel-client`，将其对接至本项目的 `/绝对路径/to/fudan-campus-mcp/deploy/stdio`（可按需追加 `--module`、`--ecard`、`--student-mail`）或读写命令（须指定工作目录为仓库根目录）。
2. **在 ChatGPT 添加自定义 MCP Server**
   - 打开 [ChatGPT Plugins 入口](https://chatgpt.com/plugins)（具体入口与移动端操作以 OpenAI 最新官方说明为准）。
   - 选择 **＋ → Add custom MCP server**：
     - **名称**：填写 `Fudan-campus`（可自定义）
     - **Connection**：选择 **Tunnel**，并选中已创建的隧道（若列表中看不到，请核对当前工作区关联情况与账号权限）
   - 点击 **Create as a plugin** 完成安装，并在详情页确认工具列表；后续增删工具时可在同一页面刷新同步。
3. **首次联调**
   - 新建对话，输入 `@` 并选择 **`Fudan-campus`**，先提问免登录工具以确认 Tunnel 链路畅通：
     - *「查一条最新的复旦教务通知。」*
   - 链路正常后再测试需登录工具（例如 *「用 Fudan-campus 查我下周的课表和考试安排。」*）。若返回 `login_required`，回到运行 MCP 的主机完成重新登录即可。

> 官方参考：[OpenAI Custom MCP Server 接入说明](https://developers.openai.com/api/docs/guides/custom-mcp-server) · [Secure MCP Tunnel 文档](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels) · [ChatGPT 自定义 MCP 接入帮助](https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt)

---

## 2. Claude Code（CLI）

使用命令行注册（推荐绝对路径调用 `deploy/stdio`）：

```sh
# 默认只读入口（教务 + 校园空间 + 茶楼；进程启动时按已保存凭据自动加入只读一卡通与 Linux 邮箱读信）
claude mcp add fudan-campus -- /绝对路径/to/fudan-campus-mcp/deploy/stdio

# 只读 · 仅教务与 eLearning
claude mcp add fudan-campus -- /绝对路径/to/fudan-campus-mcp/deploy/stdio --module academic

# 全功能读写模式：直接运行 python -m fdu_mcp 时请使用下方带 cwd 的 .mcp.json 或本地包装脚本
```

在项目根目录创建 `.mcp.json`（注意不要将个人绝对路径提交到公开仓库）：

```json
{
  "mcpServers": {
    "fudan-campus": {
      "command": "/绝对路径/to/fudan-campus-mcp/deploy/stdio",
      "args": ["--module", "academic", "--module", "campus"]
    }
  }
}
```

如需全功能读写模式，请改为直接调用 `.venv/bin/python` 并显式设置 `cwd`（按需追加 `env` 开启茶楼 WebVPN）：

```json
{
  "mcpServers": {
    "fudan-campus": {
      "command": "/绝对路径/to/fudan-campus-mcp/.venv/bin/python",
      "args": ["-m", "fdu_mcp", "serve", "--student-mail", "--ecard"],
      "cwd": "/绝对路径/to/fudan-campus-mcp",
      "env": {
        "FDU_FORUM_CONNECTION": "webvpn"
      }
    }
  }
}
```

---

## 3. Claude Desktop

打开配置文件并重启客户端：

- **macOS**：`~/Library/Application Support/Claude/claude_desktop_config.json`
- **Linux**：`~/.config/Claude/claude_desktop_config.json`
- **Windows**：配置文件位置以客户端文档为准，命令字段改为 `C:\绝对路径\to\fudan-campus-mcp\deploy\stdio.cmd`。

```json
{
  "mcpServers": {
    "fudan-campus": {
      "command": "/绝对路径/to/fudan-campus-mcp/deploy/stdio",
      "args": ["--module", "academic", "--module", "campus"]
    }
  }
}
```

> 如需在不支持 `cwd` 的客户端启用读写模式，可新建一个本地脚本（先 `cd` 到仓库根目录再 `exec .venv/bin/python -m fdu_mcp serve ...`），并把 `command` 指向该脚本的绝对路径。

---

## 4. OpenAI Codex（CLI / Desktop App）

编辑 `~/.codex/config.toml`（仓库内提供模板 [deploy/codex.toml.example](../deploy/codex.toml.example)，使用前请替换示例路径）：

```toml
[mcp_servers.fudan_campus]
command = "/绝对路径/to/fudan-campus-mcp/deploy/stdio"
args = ["--module", "academic"]
startup_timeout_sec = 20
tool_timeout_sec = 90
```

> 删除 `args` 一行后，会以默认只读模式加载 `academic`、`campus`、`forum` 模块，并按已保存凭据自动加入只读一卡通与（Linux）邮箱读信（发信须显式开启，可用 `--no-auto-tools` 关闭探测；详见 [工具清单](tools.md)）。
> 如需读写模式或邮箱发信，请将 `command` 改为 `.venv/bin/python` 绝对路径，设置 `cwd = "/绝对路径/to/fudan-campus-mcp"`，并传入 `args = ["-m", "fdu_mcp", "serve", ...]`。

---

## 5. Cursor

编辑全局配置 `~/.cursor/mcp.json`（或工作区 `.cursor/mcp.json`），在 Cursor Settings → **MCP** 中刷新启用：

```json
{
  "mcpServers": {
    "fudan-campus": {
      "command": "/绝对路径/to/fudan-campus-mcp/deploy/stdio",
      "args": ["--module", "academic", "--module", "campus"]
    }
  }
}
```

---

## 6. VS Code（GitHub Copilot Agent Mode）

在工作区创建 `.vscode/mcp.json`（或通过命令面板执行 `MCP: Open User Configuration`）：

```json
{
  "servers": {
    "fudan-campus": {
      "type": "stdio",
      "command": "/绝对路径/to/fudan-campus-mcp/deploy/stdio",
      "args": ["--module", "academic", "--module", "campus"]
    }
  }
}
```

---

## 7. Windsurf / Antigravity / Cline / Cherry Studio 等其他客户端

支持标准 `stdio` 的客户端可使用以下通用 JSON（如需启用茶楼 WebVPN 模式，可按客户端格式补充 `"env": { "FDU_FORUM_CONNECTION": "webvpn" }`）：

```json
{
  "mcpServers": {
    "fudan-campus": {
      "command": "/绝对路径/to/fudan-campus-mcp/deploy/stdio",
      "args": ["--module", "academic", "--module", "campus"]
    }
  }
}
```

图形化界面（如 **Cherry Studio**）按如下字段填写：

- **类型（Type）**：`STDIO`
- **命令（Command）**：`/绝对路径/to/fudan-campus-mcp/deploy/stdio`（Windows 用 `C:\绝对路径\to\fudan-campus-mcp\deploy\stdio.cmd`）
- **参数（Arguments）**：每行一个，例如先填 `--module`，换行填 `academic`

若直接填写 `.venv/bin/python`（或 `.venv\Scripts\python.exe`）与 `-m fdu_mcp serve ...`，请务必同时把工作目录字段设为仓库根目录。

---

## 8. 远端 Linux 主机接入（SSH stdio）

若将本项目部署在校园网内的 Linux 主机或自有服务器上，无需暴露公网 HTTP 端口，可在本地客户端直接通过 SSH 拉起远端 `stdio`：

1. 在远端主机完成依赖安装、首次桌面登录（可通过 SSH X11 转发或临时 VNC 完成），并配置本机到远端的 SSH 密钥免密登录（支持 `BatchMode=yes`）。
2. 将下方示例中的 `your-ssh-host-alias` 和远端仓库路径（示例为 `/opt/fudan-course-mcp`）替换为你的实际配置。
3. 示例使用远端 `deploy/stdio`（默认只读，会自动切换工作目录；进程启动时按已保存凭据自动加入只读一卡通与 Linux 邮箱读信，发信须显式开启，加 `--no-auto-tools` 可关闭探测）。如需直接调用远端 `python -m fdu_mcp serve ...`，必须先切换工作目录，例如将最后一项改为：`cd /你的远端仓库路径 && exec .venv/bin/python -m fdu_mcp serve --student-mail --ecard`。

**OpenAI Codex（`~/.codex/config.toml`）：**

```toml
[mcp_servers.fudan_campus]
command = "/usr/bin/ssh"
args = [
  "-T",
  "-o", "BatchMode=yes",
  "your-ssh-host-alias",
  "/opt/fudan-course-mcp/deploy/stdio"
]
startup_timeout_sec = 20
tool_timeout_sec = 90
```

**Claude Desktop / Cursor / 通用 JSON：**

```json
{
  "mcpServers": {
    "fudan-campus": {
      "command": "/usr/bin/ssh",
      "args": [
        "-T",
        "-o", "BatchMode=yes",
        "your-ssh-host-alias",
        "/opt/fudan-course-mcp/deploy/stdio"
      ]
    }
  }
}
```

---

## 联调与常见问题

- 配置保存并重载客户端后，先调用免登录的 `fudan_jw_notices` 或 `fudan_library_occupancy` 确认 MCP 通道正常，再测试需 UIS 登录的工具。
- 若遇到超时、`login_required`、空教室无法连接、茶楼功能返回 `unsupported` 或 PDF 解析缺失等问题，请查阅 [运行与排障](operations.md)；自动重登与凭据托管见 [认证与凭据](authentication.md)。
