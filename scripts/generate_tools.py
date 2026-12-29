#!/usr/bin/env python3
"""Generate docs/tools.md from real MCP tool registration and published schemas."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "docs" / "tools.md"

MODULE_LABELS = {
    "academic": "教务与 eLearning",
    "campus": "校园空间与生活服务",
    "forum": "旦挞茶楼与课评",
    "mail": "学生云邮箱",
    "ecard": "校园一卡通",
    "system": "服务状态与诊断",
}
DOC_HEADER = """# 工具清单与参数参考

本文档由 `scripts/generate_tools.py` 在隔离进程中加载真实注册逻辑与公开 schema 自动生成，请勿手工修改。更新命令：

```sh
uv run --no-sync python scripts/generate_tools.py
# 检查文档是否过期（过期时返回非零退出码）
uv run --no-sync python scripts/generate_tools.py --check
```

## 常用模式工具数量

| 场景 | 启动参数 | 总工具数 | 只读 | 写入 |
| :--- | :--- | :---: | :---: | :---: |"""
MODES_NOTE = (
    "> 说明：`fudan_system_status` 始终挂载，不受 `--module` 或 `--read-only` 过滤；"
    "定时抢场工具（`fudan_venue_grab_*`）随 `campus` 模块挂载，在 `--read-only` 下仅保留 `fudan_venue_grab_status`；"
    "`deploy/stdio` 脚本默认以 `serve --read-only` 启动。"
)
MODES: list[tuple[str, list[str]]] = [
    ("只读 · 仅教务与 eLearning", ["--read-only", "--module", "academic"]),
    ("只读 · 教务与校园空间", ["--read-only", "--module", "academic", "--module", "campus"]),
    ("只读 · 仅校园空间", ["--read-only", "--module", "campus"]),
    ("读写 · 仅校园空间", ["--module", "campus"]),
    ("只读 · 仅旦挞茶楼与课评", ["--read-only", "--module", "forum"]),
    ("只读 · 仅校园一卡通", ["--read-only", "--module", "ecard"]),
    ("只读 · 仅学生云邮箱", ["--read-only", "--module", "mail"]),
    ("只读 · 默认入口（`deploy/stdio`）", ["--read-only"]),
    ("只读 · 默认 + 校园一卡通", ["--read-only", "--ecard"]),
    ("只读 · 默认 + 学生云邮箱", ["--read-only", "--student-mail"]),
    ("只读 · 全部只读（含邮箱与一卡通）", ["--read-only", "--student-mail", "--ecard"]),
    ("读写 · 默认入口", []),
    ("读写 · 默认 + 校园一卡通", ["--ecard"]),
    ("读写 · 默认 + 学生云邮箱", ["--student-mail"]),
    ("读写 · 仅学生云邮箱（含发信）", ["--module", "mail", "--student-mail"]),
    ("读写 · 全功能（含邮箱与一卡通）", ["--student-mail", "--ecard"]),
]

PROBE = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
import fdu_mcp.__main__ as app

async def collect():
    await app.server.prepare(serving=True)
    tools = await app.server.list_tools()
    sys.stdout.write(json.dumps({
        "tool_modules": {k: [fn.__name__ for fn in v] for k, v in app.TOOL_MODULES.items()},
        "tools": [
            {
                "name": t.name,
                "description": t.description or "",
                "inputSchema": t.inputSchema or {},
                "annotations": t.annotations.model_dump(exclude_none=True) if t.annotations else {},
            }
            for t in tools
        ],
    }, ensure_ascii=True))

app._serve_stdio = collect
sys.argv = ["fdu_mcp", "serve", *json.loads(sys.argv[2])]
app.main()
"""


def probe_mode(cli_args: list[str], state_dir: str) -> dict[str, Any]:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": state_dir,
        "XDG_STATE_HOME": state_dir,
        "LOCALAPPDATA": state_dir,
        "TMPDIR": state_dir,
        "PYTHONUTF8": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    for key in ("SYSTEMROOT", "USERPROFILE", "TEMP", "TMP"):
        if key in os.environ:
            env[key] = os.environ[key] if key == "SYSTEMROOT" else state_dir
    proc = subprocess.run(
        [sys.executable, "-I", "-c", PROBE, str(ROOT), json.dumps(cli_args)],
        cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8", check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"注册探测失败 ({cli_args}):\n{proc.stderr.strip()}")
    return json.loads(proc.stdout)


def md_code(value: str, *, in_table: bool = False) -> str:
    text = value.replace("\r\n", "\n").replace("\n", " ")
    if in_table:
        text = text.replace("|", r"\|")
    fence = "`" * (max((len(m.group(0)) for m in re.finditer(r"`+", text)), default=0) + 1)
    pad = " " if text.startswith("`") or text.endswith("`") or (text.startswith(" ") and text.endswith(" ")) else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def md_text(text: str) -> str:
    return text.replace("\r\n", "\n").strip().replace("<", "&lt;").replace(">", "&gt;")


def md_cell(text: str) -> str:
    return md_text(text.replace("\\", r"\\").replace("|", r"\|")).replace("\n", "<br>")


def is_read_only(tool: dict[str, Any]) -> bool:
    return bool(tool.get("annotations", {}).get("readOnlyHint"))


def permission_label(tool: dict[str, Any]) -> str:
    ann = tool.get("annotations", {})
    parts = ["只读" if ann.get("readOnlyHint") else "写入"]
    if ann.get("destructiveHint"):
        parts.append("破坏性")
    if ann.get("idempotentHint") is False:
        parts.append("非幂等")
    if ann.get("openWorldHint") is False:
        parts.append("仅本地状态")
    return " · ".join(parts)


def format_type(schema: dict[str, Any]) -> str:
    if "$ref" in schema:
        return schema["$ref"].rsplit("/", 1)[-1]
    if "const" in schema:
        return json.dumps(schema["const"], ensure_ascii=False)
    if "anyOf" in schema or "oneOf" in schema:
        branches = schema.get("anyOf") or schema.get("oneOf") or []
        return " | ".join(dict.fromkeys(format_type(b) for b in branches))
    if "enum" in schema and "type" not in schema:
        return "enum"
    kind = schema.get("type")
    if isinstance(kind, list):
        return " | ".join(str(k) for k in kind)
    if kind == "array":
        inner = format_type(schema["items"]) if isinstance(schema.get("items"), dict) else "any"
        return f"array<{inner}>"
    return str(kind) if kind else "any"


def format_bound(label: str, lo: Any = None, hi: Any = None, ex_lo: Any = None, ex_hi: Any = None) -> str | None:
    if lo is not None and hi is not None:
        return f"{label} {lo}..{hi}"
    parts = [
        f"≥ {lo}" if lo is not None else f"&gt; {ex_lo}" if ex_lo is not None else "",
        f"≤ {hi}" if hi is not None else f"&lt; {ex_hi}" if ex_hi is not None else "",
    ]
    joined = " 且 ".join(p for p in parts if p)
    return f"{label} {joined}" if joined else None


def format_details(schema: dict[str, Any]) -> str:
    desc = str(schema.get("description") or "").strip()
    target = schema
    if "anyOf" in schema:
        non_null = [b for b in schema["anyOf"] if b.get("type") != "null"]
        if len(non_null) == 1:
            target = non_null[0]
            desc = desc or str(target.get("description") or "").strip()

    details: list[str] = []
    enum_vals = target["enum"] if "enum" in target else ([target["const"]] if "const" in target else None)
    if enum_vals is not None:
        details.append("枚举：" + "、".join(md_code(json.dumps(v, ensure_ascii=False), in_table=True) for v in enum_vals))
    for label, lo, hi, ex_lo, ex_hi in (
        ("范围", target.get("minimum"), target.get("maximum"), target.get("exclusiveMinimum"), target.get("exclusiveMaximum")),
        ("长度", target.get("minLength"), target.get("maxLength"), None, None),
        ("项数", target.get("minItems"), target.get("maxItems"), None, None),
    ):
        if bound := format_bound(label, lo, hi, ex_lo, ex_hi):
            details.append(bound)
    if "pattern" in target:
        details.append(f"正则 {md_code(str(target['pattern']), in_table=True)}")
    if target.get("type") == "array" and isinstance(target.get("items"), dict):
        if item_len := format_bound("元素长度", target["items"].get("minLength"), target["items"].get("maxLength")):
            details.append(item_len)
    if desc:
        details.append(md_cell(desc))
    return "；".join(details) or "—"


def render_table(props: dict[str, Any], required: set[str], heading: str, note_col: str) -> list[str]:
    lines = [f"| {heading} | 类型 | 必填 | 默认值 | {note_col} |", "| :--- | :--- | :---: | :--- | :--- |"]
    for name, prop in props.items():
        default = md_code(json.dumps(prop["default"], ensure_ascii=False), in_table=True) if "default" in prop else "—"
        req = "必填" if name in required else "可选"
        lines.append(f"| {md_code(name, in_table=True)} | {md_code(format_type(prop), in_table=True)} | {req} | {default} | {format_details(prop)} |")
    return lines


def render_schema(schema: dict[str, Any]) -> list[str]:
    props = schema.get("properties") or {}
    if not props:
        return ["参数：无。"]
    lines = render_table(props, set(schema.get("required") or ()), "参数", "枚举、约束与说明")
    for def_name, def_schema in sorted((schema.get("$defs") or {}).items()):
        if d_props := def_schema.get("properties"):
            lines.extend(["", f"嵌套对象 {md_code(def_name)} 字段：", ""])
            lines.extend(render_table(d_props, set(def_schema.get("required") or ()), "字段", "约束与说明"))
    return lines


def generate() -> str:
    cache: dict[tuple[str, ...], dict[str, Any]] = {}
    with tempfile.TemporaryDirectory(prefix="fdu-mcp-doc-") as tmp:
        mode_results = []
        for label, args in MODES:
            key = tuple(args)
            if key not in cache:
                cache[key] = probe_mode(args, tmp)
            mode_results.append((label, args, cache[key]))

    full_data = cache[("--student-mail", "--ecard")]
    default_names = {t["name"] for t in cache[()]["tools"]}
    default_ro_names = {t["name"] for t in cache[("--read-only",)]["tools"]}
    campus_extra = (
        {t["name"] for t in cache[("--module", "campus")]["tools"]}
        - {t["name"] for t in cache[("--read-only", "--module", "ecard")]["tools"]}
    )
    name_to_module = {name: mod for mod, names in full_data["tool_modules"].items() for name in names}

    grouped: dict[str, list[dict[str, Any]]] = {m: [] for m in MODULE_LABELS}
    for tool in full_data["tools"]:
        mod = name_to_module.get(tool["name"]) or ("campus" if tool["name"] in campus_extra else "system")
        grouped.setdefault(mod, []).append(tool)

    lines = [DOC_HEADER]
    for label, args, data in mode_results:
        tools = data["tools"]
        ro = sum(is_read_only(t) for t in tools)
        cmd = "serve" + (" " + " ".join(args) if args else "")
        lines.append(f"| {label} | {md_code(cmd, in_table=True)} | {len(tools)} | {ro} | {len(tools) - ro} |")

    lines.extend([
        "", MODES_NOTE, "",
        "## 模块汇总", "",
        "| 模块 | 工具数 | 只读 | 写入 | 默认加载（`serve`） | 默认只读（`serve --read-only`） |",
        "| :--- | :---: | :---: | :---: | :---: | :---: |",
    ])
    for mod, mod_label in MODULE_LABELS.items():
        if tools := grouped.get(mod):
            ro = sum(is_read_only(t) for t in tools)
            in_def = sum(t["name"] in default_names for t in tools)
            in_ro = sum(t["name"] in default_ro_names for t in tools)
            lines.append(f"| {md_code(mod, in_table=True)}（{mod_label}） | {len(tools)} | {ro} | {len(tools) - ro} | {in_def} | {in_ro} |")

    lines.extend(["", "## 工具详情"])
    for mod, mod_label in MODULE_LABELS.items():
        if tools := grouped.get(mod):
            lines.extend(["", f"### {mod} · {mod_label}（{len(tools)}）"])
            for tool in tools:
                lines.extend([
                    "", f"#### {md_code(tool['name'])}", "",
                    f"- **权限**：{permission_label(tool)}",
                    f"- **说明**：{md_text(tool['description'])}", "",
                    *render_schema(tool["inputSchema"]),
                ])

    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="从真实注册逻辑生成 docs/tools.md")
    parser.add_argument("--check", action="store_true", help="仅检查 docs/tools.md 是否为最新，过时则非零退出")
    args = parser.parse_args()

    rendered = generate()
    if args.check:
        if not OUTPUT.is_file() or OUTPUT.read_text(encoding="utf-8") != rendered:
            print("docs/tools.md 不存在或已过时，请运行 scripts/generate_tools.py 重新生成。", file=sys.stderr)
            return 1
        print("docs/tools.md 已是最新。")
        return 0

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(rendered, encoding="utf-8")
    print(f"已生成 {OUTPUT.relative_to(ROOT)}。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
