#!/usr/bin/python3
"""Admin-only provisioning for the host-encrypted RN UIS credential."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

STATE = Path("/var/lib/fudan-mcp-secrets")
ENCRYPTED = STATE / "fudan-uis.cred"
CACHE_MARKER = "Signature: 8a477f597d28d172789f06886806bc55\n"


def provision(name):
    payload = json.loads(sys.stdin.buffer.read(4097))
    if set(payload) != {"username", "password"}:
        raise ValueError
    for key, limit in (("username", 100), ("password", 512)):
        value = payload[key]
        if not isinstance(value, str) or not 1 <= len(value) <= limit:
            raise ValueError
    STATE.mkdir(mode=0o700, exist_ok=True)
    (STATE / "CACHEDIR.TAG").write_text(CACHE_MARKER, encoding="utf-8")
    with tempfile.TemporaryDirectory(dir=STATE) as directory:
        output = Path(directory) / f"{name}.cred"
        subprocess.run(
            ["/usr/bin/systemd-creds", "--with-key=host", f"--name={name}", "encrypt", "-", str(output)],
            input=json.dumps(payload).encode(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            check=True, timeout=15,
        )
        output.chmod(0o600)
        output.replace(STATE / f"{name}.cred")


def main():
    if os.geteuid() != 0 or len(sys.argv) != 2:
        raise SystemExit(64)
    os.umask(0o077)
    if sys.argv[1] == "store":
        provision("fudan-uis")
        print("RN 登录资料已加密保存。")
    elif sys.argv[1] == "remove":
        ENCRYPTED.unlink(missing_ok=True)
        print("RN 托管资料已移除。")
    elif sys.argv[1] == "store-mail":
        provision("fudan-mail")
        print("RN 学生邮箱客户端凭据已加密保存。")
    elif sys.argv[1] == "remove-mail":
        (STATE / "fudan-mail.cred").unlink(missing_ok=True)
        print("RN 学生邮箱客户端凭据已移除。")
    else:
        raise SystemExit(64)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        print("RN 凭据操作失败。", file=sys.stderr)
        raise SystemExit(1) from None
