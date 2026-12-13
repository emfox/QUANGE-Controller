# 巴法云桥接：让小爱/米家控制这台杯架

不需要小米开发者资质。链路是：

```
小爱同学 / 米家 App → 米家云 → 巴法云（MQTT） → tools/bemfa_bridge.py → BLE → 杯架
```

米家看到的是一只**开关**（可选再加一只**传感器**显示状态），不是"消毒器"。
背景与边界见 [mi-home.zh-CN.md](mi-home.zh-CN.md) §5.1。

---

## 1. 巴法云：私钥与主题

1. 登录 <https://cloud.bemfa.com>，进入控制台；记下**私钥**（一长串字符，等同密码）。
2. 新建主题，名字后三位决定米家品类：
   - `shajun006` → 开关（要的就是这个）
   - `shajun004` → 传感器（可选，用来回状态）

> 控制台里还能选 `010`–`024`（`013` 空气净化器、`023` 新风机……），但官方
> 《小爱同学接入》只承诺 `001`–`009` 会同步到米家，并写明「其他为普通节点，不会同步到米家」。
> `010` 以上是否在新版米家里出现，要自己建一个试；就算出现，多出来的也只是品类名和 UI，
> 对本机**能控制的仍然只有电源 on/off**——手动消杀固定 180 秒，没有风速/档位可映射。
> 所以建议先用 `006` 把链路跑通。桥同时接受 `on`/`off` 字符串和 `{"on":true}` 这类 JSON，
> 以后换 013 不用改代码，只改 `--topic`。
3. MQTT 连接参数：`bemfa.com`，普通端口 `9501`（TLS 用 `9503`），
   **client id 就是私钥**，用户名/密码留空。

## 2. 米家：绑定巴法账号

1. 米家 App → 我的 → 其他平台设备 → 添加 → 找到「巴法」→ 登录巴法云账号。
2. 设备会自动同步，出现「shajun」开关。
3. **先不接硬件**，直接在米家里点开关 / 对小爱说"打开 shajun"——此时只是虚拟设备，
   用来确认绑定链路通。巴法控制台也能手动推送 `on` / `off`。

> 名字太绕的话，在巴法控制台改主题名要从头改后缀（`006` 不能丢），米家会缓存旧名字，
> 必要时解绑重绑。

## 3. 主机：跑桥

桥需要一台**常开、且离杯架够近**（BLE 10 m 内）的 Linux/macOS/Windows 主机：
树莓派、NAS、旧笔记本、迷你主机都行。手机不行——浏览器页面不能常驻 MQTT，也不能后台连 BLE。

```bash
pip install "paho-mqtt>=2" "bleak>=3,<4"

BEMFA_KEY=<私钥> python tools/bemfa_bridge.py \
  --topic shajun006 \
  --sensor-topic shajun004 \
  --address AA:BB:CC:DD:EE:FF     # 可选，按 MAC 连更稳
```

不加 `--address` 时按 `QUANGE` / `Hi-` / `kHID` 前缀扫描（与网页版一致）。

### 先分两步验证

```bash
# 只验证 BLE：不连 MQTT，直接开一次消杀
python tools/bemfa_bridge.py --once on

# 只验证 MQTT：模拟成桥，但不碰 BLE（米家里点开关，终端会打印收到 on/off）
BEMFA_KEY=<私钥> python tools/bemfa_bridge.py --topic shajun006 --dry-run
```

两步都通过，再去掉 `--dry-run` 跑正式桥。

### 常驻（systemd 示例）

```ini
# /etc/systemd/system/quange-bemfa.service
[Unit]
Description=QUANGE BLE <-> Bemfa bridge
After=bluetooth.target network-online.target

[Service]
Environment=BEMFA_KEY=<私钥>
ExecStart=/usr/bin/python3 /home/pi/QUANGE-Controller/tools/bemfa_bridge.py \
  --topic shajun006 --sensor-topic shajun004 --address AA:BB:CC:DD:EE:FF
Restart=always
RestartSec=5
User=pi

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now quange-bemfa
journalctl -u quange-bemfa -f
```

## 4. 行为与限制

| 项 | 说明 |
| --- | --- |
| `on` | 立即消杀一次（`DB 02 04 01`） |
| `off` | 立即停止（`DB 02 04 00`） |
| 延迟 | 每条命令要扫一次再连，通常 5–15 s；设备被手机占着时会失败 |
| 状态 | 命令成功后桥会向 `shajun006/up` 回写 `on`/`off`；要定时校准加 `--poll 300`（5 分钟一次，会反复连设备） |
| 传感器 | `004` 主题只借用"开关"字段（`##on` / `##off`），米家显示可能怪，纯可选 |
| 本地定时 | 设备自己的 4 槽定时照常工作；桥不参与 |
| 日志/电量 | 桥不读日志；电量只在 `--poll` 时读，且需要额外设备名查询 |
| 独占 | BLE 连上后设备停止广播：网页版和桥不能同时控制 |

## 5. 安全与隐私

- 巴法私钥等同账号密码，不要写进仓库；用环境变量或 `EnvironmentFile=`。
- `9501` 是明文 MQTT；担心的话用 `--port 9503`（TLS）。
- 所有指令都经过米家云和巴法云；介意就把桥换成本地方案（[mi-home.zh-CN.md](mi-home.zh-CN.md) §5.1 的 C/D）。

## 6. 排查

| 现象 | 处理 |
| --- | --- |
| 米家里没有开关 | 米家 → 其他平台设备 → 巴法 → 重新同步；确认主题名后缀是 `006` |
| 点了没反应，终端无 `[RX]` | 检查私钥/topic；`--dry-run` 先确认 MQTT 通 |
| 终端有 `[RX]` 但设备不动 | 看 `[x] characteristic` / `[!] write failed`；先 `--once on` 单独验 BLE |
| 时好时坏 | 桥离设备太远、或手机蓝牙占着；加 `--address` 并靠近 |
| 米家状态不刷新 | 默认只在命令后回写；加 `--poll 300`，或接受它 |
