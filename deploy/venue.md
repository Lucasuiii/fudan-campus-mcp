# 体育场馆模块（booking.fudan.edu.cn）

## 站点结构

体育场馆预约挂在「专题 48」下，入口不在根路径：

```
https://booking.fudan.edu.cn/reservation/fe/site/special/special?id=48
```

根路径 `/` 返回 `404 page not found` 是正常的，不需要处理。

| 用途 | 请求 |
| :--- | :--- |
| 场馆列表 | `GET /reservation/api/topic/resource-list?id=48&pageSize=200` |
| 场馆日历 | `GET /reservation/site/resource/calendar?id=<group>&collective=0&date={"start_date":..,"end_date":..}` |
| 提交预约 | `POST /reservation/site/resource/launch`（multipart/form-data） |
| 预约记录 | `GET /reservation/site/appointment/appointment-list?p=1&pageSize=20&type=0` |
| 取消预约 | `POST /reservation/site/appointment/appointment-cancel`（multipart/form-data） |
| 登录态探测 | `GET /reservation/site/appointment/appointment-list?p=1&pageSize=1&type=0` |

响应统一是 `{"e":"OK","d":...}`；`e != "OK"` 时 `m` 里是给人看的原因（如「不在服务时间」「您有未结束的预约」）。

## 会话和回退

查询和定时任务优先验证已登录的轻量会话。只读预检不通过时改用浏览器。限流停止本批，写入结果不明先核对，禁止自动重放。预热只进行读取。

## 代理

本项目的浏览器默认 `--no-proxy-server` 直连。2026-12 实测：系统代理会把 `booking.fudan.edu.cn` 的响应整个换掉（返回空 400），直连才能拿到真实的 412 质询页。确实要走代理时设 `FDU_MCP_KEEP_PROXY=1`。

## 首次使用

```sh
uv run --no-sync python -m fdu_mcp login --venue
```

浏览器完成 UIS 登录后停在体育场馆预约页，输入 `venue` 验证会话（打印场馆数），`done` 退出。之后：

```sh
uv run --no-sync python -m fdu_mcp venue-check --day 2026-12-08
```

### 自动登录

预约系统有独立的 CAS service（`/reservation/api/login/cas`），和其它模块的 UIS 会话不是一个。未登录时 `venue.ready()` 会自己跳一次：

```
/reservation/... 未认证
  → https://id.fudan.edu.cn/authserver/login?service=<reservation/api/login/cas>
  → 用 DPAPI 里的凭据提交一次（未触发验证码时）
  → 跳回预约页，拿到 reservation_uid / reservation_vd
```

若页面出现验证码或二次验证，`submit_password` 返回 False，工具报 `login_required`——此时用 `login --venue` 人工过一次即可。自动登录每次只提交一次，失败会留下 `automatic-login.pending` 标记，人工登录成功后自动清除。

## 工具

| 调用 | 行为 |
| :--- | :--- |
| `fudan_venue_availability(day)` | 场馆列表与 ID |
| `fudan_venue_availability(day, venue_name="北区 羽毛球")` | 按名称关键词筛场馆 |
| `fudan_venue_availability(day, venue_id="938")` | 当天每个时段还有哪几片场地空着 |
| `fudan_venue_availability(day, venue_id, start_time, end_time)` | 该时段是否可约 |
| `fudan_venue_book(day, venue_id, start_time, end_time, phone, confirm=true)` | 真实提交 |
| `fudan_venue_my_bookings(size)` | 预约记录：预约号、场馆、场地、时段、状态、可否取消 |
| `fudan_venue_cancel(appointment_id, confirm=true)` | 取消预约 |

`fudan_venue_book` 在 `confirm=false`、缺手机号或缺时段时直接返回 `invalid_input`，一个请求都不发。手机号是学校预约表单的必填项，字段名「手机号」。

`fudan_venue_cancel` 也要 `confirm=true`。取消前会先读一次预约记录，只把 `can_cancel` 为真的 `detail_id` 发给服务端；没有可取消时段时返回 `unavailable` 且不发请求。

## 定时抢场

`fudan_venue_grab_schedule` 只把任务写进本地任务库，MCP 服务自己不会在 07:00 提交。真正执行的是下面这条命令，要由系统定时任务每天北京时间 06:56:30 启动：

```sh
.venv/bin/python -m fdu_mcp.grab --due
```

执行端按 07:00 放号时刻预热和提交，完成后退出。06:45 至 07:02 是可选取本批任务的扫描范围。模板给进程的总时限为 10 分钟，启动过早可能在放号前被终止，请沿用模板的启动时间。配置前先完成上面的 `login --venue`，定时任务与登录应使用同一系统账户。运行时电脑须开机、没有休眠且能联网。

定时抢场省略 phone 时复用默认号码，旧版记录只有一个有效号码时自动沿用。换号时在新任务中指定，成功登记后生效，已登记任务不变。清除会话后需重新指定一次。

登记必须在北京时间 06:56:30 和本批执行器扫描这两个时刻中较早的一个之前完成。macOS 模板按分钟调度，建议 06:56 前登记。扫描与登记通过同一个 SQLite 写锁确定先后。已有待执行任务缺手机号时，截止前可用完全相同的场馆、日期、候选时段和顺序补填号码。修改已有非空号码请先撤销再登记。

最近 26 小时未检测到扫描记录时，请核对定时器。首次安装、升级后尚未运行也会出现提示。记录只说明执行端启动并扫描过，不能保证登录有效或预约成功。超过放号窗口仍为 `scheduled` 时，请检查定时任务和运行日志。执行 `clear-session --yes` 后若有待执行任务，须在下次抢场前重新登录场馆。

### Linux（systemd）

[fudan-grab.service](fudan-grab.service) 和 [fudan-grab.timer](fudan-grab.timer) 假定项目安装在 `/opt/fudan-course-mcp`，运行账户为 `fdu-mcp`，不同时请先修改。定时器里写明了北京时间，服务器用哪个时区都可以。

```sh
sudo install -o root -g root -m 0644 deploy/fudan-grab.service deploy/fudan-grab.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now fudan-grab.timer
systemctl list-timers fudan-grab.timer
```

以上安装命令适合新装。已有同名单元时请先用 `systemctl cat fudan-grab.service fudan-grab.timer` 对照运行用户、目录、启动时间和资源优先级，保留适用的本机配置。用 `journalctl -u fudan-grab.service` 看运行记录，用 `sudo systemctl disable --now fudan-grab.timer` 停用。

### Windows（任务计划程序）

在项目根目录打开 PowerShell。时间按电脑所在时区计算，不是北京时间时要换算。

```powershell
$action = New-ScheduledTaskAction -Execute "$PWD\.venv\Scripts\python.exe" -Argument "-m fdu_mcp.grab --due" -WorkingDirectory "$PWD"
$trigger = New-ScheduledTaskTrigger -Daily -At "06:56:30"
$settings = New-ScheduledTaskSettingsSet -WakeToRun -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
Register-ScheduledTask -TaskName "fudan-grab" -Action $action -Trigger $trigger -Settings $settings
```

任务只在你已登录 Windows 时运行，锁屏不影响。运行时会出现一个命令行窗口，抢完自动关闭。用 `Unregister-ScheduledTask -TaskName "fudan-grab"` 停用。

### macOS（launchd）

在项目根目录执行。时间同样按电脑所在时区计算，launchd 只能精确到分钟。

```sh
mkdir -p ~/Library/LaunchAgents
cat > ~/Library/LaunchAgents/fudan-campus-mcp.grab.plist <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>fudan-campus-mcp.grab</string>
  <key>WorkingDirectory</key><string>$PWD</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PWD/.venv/bin/python</string>
    <string>-m</string>
    <string>fdu_mcp.grab</string>
    <string>--due</string>
  </array>
  <key>StartCalendarInterval</key>
  <dict><key>Hour</key><integer>6</integer><key>Minute</key><integer>56</integer></dict>
  <key>StandardOutPath</key><string>$HOME/Library/Logs/fudan-grab.log</string>
  <key>StandardErrorPath</key><string>$HOME/Library/Logs/fudan-grab.log</string>
</dict>
</plist>
EOF
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/fudan-campus-mcp.grab.plist
```

用 `launchctl bootout gui/$(id -u)/fudan-campus-mcp.grab` 停用。

## 取消接口

```
POST /reservation/site/appointment/appointment-cancel
  appointment_id        = "981155"
  appointment_detail_id = "[1184239]"      ← JSON 数组，逐个 detail_id
```

`can_cancel` 与 `cancel_verdict.allowed` 决定能不能取消；超过可取消时间后服务端会回「当前已超过可取消时间」。

预约记录有新旧两种结构：2026-10 起的 `appointment_time.groups[].dates[].periods[]`，以及更早的 `detail.<资源ID>[]`。两种都能解析。

提交结果无法确认时返回 `booking_unknown`，不会重试；`rejected` 表示站点明确拒绝（例如已有未结束的预约）；`unavailable` 表示该时段已满、不在受理时间（07:00–24:00），或预约被整体关闭。

## 已知状态：场馆被禁用时日历仍显示空位

2026-12-06 实测：北区体育馆（羽毛球 938 / 篮球 925 / 乒乓球 977 等）因**北区装修**整体关闭预约，任意日期、任意时段提交都返回

```
{"e":"ERR","m":"您预约的时段已被禁用"}
```

关键点：**此时 `/site/resource/calendar` 仍然把场地报成「有空」**（4/4、10/10 全空），只有 `/site/resource/launch` 会拒绝。所以「可约时段」不等于「订得到」，以提交结果为准，不要拿日历的空闲数当结论。

工具把这条映射成 `unavailable` 而不是 `rejected`，并在消息里点明是场馆被禁用，避免被误读成参数错误。场馆恢复后无需改代码。

## 参考实现

- [ehall](https://github.com/H4S2O8/ehall)：`fudan_spider/apis/booking.py`、`waf_browser.py`
- [fdu-cli](https://github.com/sjy0630/fdu-cli)：`src/services/venues.ts`
