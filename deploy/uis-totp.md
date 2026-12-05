# 食堂 UIS 动态口令

Linux 自托管实例可以为食堂查询选配 UIS 已绑定的 TOTP。程序优先使用已有会话。需要重登时，只有学校提供动态口令选项才生成并提交一次六位码。其他验证方式需要在专用浏览器完成。接口参考 [iCourseNotes 的 UIS 实现](https://github.com/Lucasuiii/iCourseNotes/blob/main/src/api/webvpn.py)。

## 配置

先按 [README](../README.md) 配置专用服务账户及 UIS 密码助手。以下命令假定项目安装在 `/opt/fudan-course-mcp`，运行账户为 `fdu-mcp`。助手、sudoers 文件和助手的上级目录应由管理员持有，服务账户仅有读取与执行权限。

```sh
cd /opt/fudan-course-mcp
sudo chown root:root deploy/read-rn-otp-credential deploy/rn-credentials-admin.py
sudo chmod 755 deploy/read-rn-otp-credential deploy/rn-credentials-admin.py
sudo visudo -cf deploy/rn-otp-credential.sudoers
sudo install -o root -g root -m 0440 deploy/rn-otp-credential.sudoers /etc/sudoers.d/fdu-mcp-otp
sudo visudo -c
```

在运行服务器的交互终端输入已绑定的 Base32 种子。输入不回显，命令通过管道交给加密程序。种子会绑定到该服务器现有的托管 UIS 账号。

```sh
sudo -v
python3 -c 'import getpass, json, warnings; warnings.simplefilter("error", getpass.GetPassWarning); print(json.dumps({"secret": getpass.getpass("UIS TOTP seed: ")}))' |
  sudo -n /opt/fudan-course-mcp/deploy/rn-credentials-admin.py store-otp
```

用同一台机器的专用运行账户执行 `uv run --no-sync python -m fdu_mcp login --canteen`。在浏览器打开「食堂情况」后输入 `canteen` 验证，成功后输入 `done`。再调用 `fudan_canteen_crowd` 检查会话。

只移除已托管的种子时，运行 `sudo /opt/fudan-course-mcp/deploy/rn-credentials-admin.py remove-otp`。移除托管 UIS 密码时，种子也会一并移除。学校端此前签发的会话有独立有效期。
