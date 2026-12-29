# ASTRO // CONTROL

Astroneer Dedicated Server 可视化控制面板（Windows 原生 / Linux + Wine）。

它不重写游戏服务器，而是在官方 **Astroneer Dedicated Server** 之上提供一层管理工具：
启动/停止/重启、编辑配置、RCON 玩家与存档管理、日志、IPv6 连通性检查、公网 IPv4 与 DDNS。

> **Linux 说明**：官方专用服务器目前只有 Windows 版本。Linux 版本由“原生 Python 面板 +
> Wine 运行官方 Windows 服务端”组成，详见 [linux/README.md](linux/README.md)。
> 这不是 System Era 官方提供的原生 Linux 服务端。

> **联机方式**：当前游戏客户端支持 IPv6 时可以直接使用服务器的 IPv6 端点，不需要玩家运行
> 本地转换客户端。`PublicIP` 仍必须填写服务器的 **公网 IPv4**；把它写成 `127.0.0.1` 会让专用
> 服务器自动退出。旧的 AstroBridge 桥接方案已经从面板流程中移除。

## 功能

- **服务器生命周期**：启动、优雅保存并停止、强制停止、重启；检测外部启动的服务器进程。
- **配置编辑**：编辑 `AstroServerSettings.ini` 与 `Engine.ini`，保留注释和未知配置项，写入前自动备份。
  - 正确写入 `[/Script/Astro.AstroServerSettings]` 节；
  - 自动写入 `PublicIP`、`ServerName`、游戏端口和 `net.DisableIPv6`。
- **RCON 管理**：持久 TCP 连接，读取玩家、踢出、修改权限、白名单、保存、切换存档、发送原始 DS 命令。
- **存档管理**：扫描实际存档目录，上传 `.savegame`、切换/加载存档、下载、ZIP 备份和删除备份。
- **网络诊断**：检查 AAAA、本机/外网 IPv6、服务器 UDP 端口是否 IPv6 监听、PublicIP 是否正确、
  RCON 公告 URL 是否匹配，以及自动探测公网 IPv4。
- **DDNS**：DuckDNS 与 Cloudflare AAAA 记录同步；Cloudflare 记录强制 `proxied=false`（DNS only）。
- **日志与 RCON 控制台**：实时事件流、按来源筛选、直接向服务器发送 `DS...` 命令。
- **安全**：默认只监听 `127.0.0.1`；远程访问必须显式设置访问密码。
- **Linux**：原生面板、Linux 进程/网卡/`/proc` 检测、Wine 启动、systemd 服务模板与安装脚本。
- **兼容**：现有 Windows 面板仍然可用。

## 网络模型

```text
支持 IPv6 的玩家客户端 ─────── IPv6（服务器注册信息中的 IPv6 端点）──────┐
                                                                        ▼
只有 IPv4 的玩家客户端 ── 公网 IPv4:游戏端口 ──> Astroneer Dedicated Server
                                                     UDP 监听 [::]（IPv6）
                                                     RCON 127.0.0.1:39001
```

- 服务器 `PublicIP` = 服务器公网 IPv4（不是域名、不是回环地址）。
- `Engine.ini`：`[SystemSettings] net.DisableIPv6=0` 打开 IPv6。
- 实测服务器开启 IPv6 后会绑定 `[::]:端口`，并不会在同一端口监听 IPv4；IPv6 客户端直接使用 IPv6。
- 游戏内通过服务器列表选择服务器，不需要输入联机域名；联机域名只用于 AAAA 检查和 DDNS。
- 仅 IPv4 的客户端能否连接取决于服务器的公网 IPv4 和 UDP 防火墙/端口转发。

## 环境要求

| 项目 | Windows | Linux |
|---|---|---|
| 官方 Astroneer Dedicated Server | 必需 | 必需（Windows 版，经 Wine 运行） |
| Python 3.10+ | 必需（标准库即可） | 必需（标准库即可） |
| Wine 10.6+ | 不需要 | **推荐/需要**，用于支持 Astroneer 加密网络 |
| 公网 IPv4 | 必需（或至少用于服务器注册） | 必需（或至少用于服务器注册） |
| 客户端 | Astroneer | Astroneer |
| 域名 | 可选 | 可选 |

## 快速开始

### Windows

双击项目根目录的 `start-panel.bat`，或：

```powershell
python app.py --open
```

面板默认在 <http://127.0.0.1:8765/> 打开。首次启动会自动寻找服务器目录；如果没有找到，
在 **配置 → 安装与存档路径** 中手动填写，或点击“自动检测”。

### Linux

完整步骤见 [linux/README.md](linux/README.md)。最小流程：

```bash
# 需要 Python 3.10+、Wine 10.6+、SteamCMD，以及官方服务器文件
sudo -u astroneer -H bash -lc 'cd /opt/astroneer-panel && bash linux/prepare-wine.sh'
sudo systemctl enable --now astroneer-panel
ssh -L 8765:127.0.0.1:8765 user@server
```

也可以在前台启动：

```bash
bash start-panel.sh
```

Linux 版本通过 Wine 启动官方 Windows 服务端。面板的 `/proc` 检测会识别 Wine 进程命令行中的
`AstroServer.exe` / `AstroServer-Win64-Shipping.exe`，并按路径匹配服务器目录。

## 配置要点

进入 **配置 → 联机与 IPv6**：

1. 填写服务器目录和游戏端口（默认 7777；可按需改为 8777）；
2. 启用 IPv6；
3. 保存后到 **联机** 页面确认“服务器公网 IPv4（PublicIP）”，自动探测失败时手动填写；
4. 点击“保存并写入 PublicIP”；
5. 防火墙放行游戏 UDP 端口；RCON TCP 端口（默认 39001）只允许本机/受信来源。

`AstroServerSettings.ini` 的关键字段：

```ini
[/Script/Astro.AstroServerSettings]
ServerName=xyang
PublicIP=203.0.113.10        ; 必须是真实公网 IPv4或者是radmin的联机地址
ConsolePort=39001
ConsolePassword=...
```

`Engine.ini`：

```ini
[URL]
Port=8777

[SystemSettings]
net.DisableIPv6=0
```

## 存档

- 实际、可靠的位置：`<服务器目录>/Astro/Saved/SaveGames`。
- 1.47.x 的 `-SAVEFOLDER` 不会生效；面板固定使用上述真实目录，不再保留自定义的 Windows 路径。
- 没有存档也可以启动服务器。房主首次进服后需要在游戏内 **Server Admin** 新建游戏；
  之前的“加载太阳系后退回主菜单”问题根因是加入流程不完整，不是缺少存档。
- 玩家加入流程：添加/选择服务器 → **加入游戏**；如果退回主菜单，打开 **合作 / CO-OP** →
  再点一次 **加入游戏**。

## 玩家联机流程

1. 服务器启动，`PublicIP` 是公网 IPv4，IPv6 已启用；
2. 玩家在游戏中添加服务器地址（面板显示的公网 IPv4:端口）；
3. 点击“加入游戏”；
4. 如回到主菜单，切到 **合作 / CO-OP** 再按“加入游戏”。

旧的 `AstroBridge` 源代码与 `dist/AstroBridge.exe` 仍然保留在仓库中作为历史原型，
但当前联机不需要它；它的 `PublicIP=127.0.0.1` 设计会让专用服务器自动退出。

## 防火墙

Linux（UFW 同时作用于 IPv4/IPv6）：

```bash
sudo ufw allow 7777/udp
# 如果游戏端口设置为 8777：
# sudo ufw allow 8777/udp
```

Windows 可用：

```bat
tools\open-firewall.bat 8777 39001
```

**不要对公网放行 RCON 端口（39001/TCP）。** 面板默认只监听 `127.0.0.1:8765`；远程使用建议 SSH 隧道。
如果必须远程访问面板，必须设置 `--password`/`ASTRO_PANEL_PASSWORD` 并使用强密码。

## 目录

```text
.
├─ app.py                        面板入口
├─ astroneer_panel/
│  ├─ ini.py                     保留注释的 INI 编辑器
│  ├─ state.py                   安装检测、面板状态、路径迁移
│  ├─ procs.py                   Windows Toolhelp / Linux /proc 进程检测
│  ├─ netinfo.py                 公网 IPv4 探测与校验
│  ├─ server.py                  生命周期、Wine 启动、RCON 监控、日志
│  ├─ network.py                 IPv6/DNS/DDNS、Linux /proc 网络检测
│  ├─ config_service.py          配置读写、PublicIP 规则
│  ├─ rcon.py                    RCON 单次与持久连接
│  └─ web.py                     HTTP API 与静态资源
├─ static/                       深色太空风格前端
├─ linux/
│  ├─ README.md                  Linux 完整部署步骤
│  ├─ install-server.sh          SteamCMD 下载 Windows 版服务器
│  ├─ prepare-wine.sh            创建/更新 Wine 前缀
│  ├─ astroneer-panel.service    systemd 服务模板
│  └─ astroneer-panel.env.example
├─ client/AstroBridge.cs         旧版客户端源码（历史原型）
├─ dist/AstroBridge.exe          旧版客户端（历史原型）
├─ tools/                        Windows 构建/防火墙/客户端 IPv6 脚本
├─ tests/                        单元测试（含 Linux 专用测试）
├─ start-panel.bat               Windows 启动面板
├─ start-panel.sh                Linux/macOS 启动面板
└─ README.md
```

## 接口

面板使用同源 Cookie 会话，API 位于 `/api/`：

- 状态：`GET /api/status`
- 生命周期：`POST /api/server/start|stop|restart|save`
- 配置：`GET/POST /api/config`、`GET /api/config/detect`
- RCON：`POST /api/rcon/test`、`POST /api/rcon/command`
- 玩家：`POST /api/players/kick|category|whitelist`
- 存档：`GET /api/saves`、`POST /api/saves/upload|load|backup`、`GET /api/saves/download`
- 联机：`GET /api/network`、`POST /api/network/connection`、`POST /api/network/ddns|ddns/sync`
- 日志：`GET /api/logs?since=...`

旧版客户端打包接口（历史兼容）仍保留：`/api/client/download`、`/api/client/package`。

## 测试

```bash
python -m unittest discover -s tests -v
```

- Windows 上运行全部平台通用测试，Linux 专用测试自动跳过。
- Linux 上额外验证 `/proc` 进程检测、`/proc/net/udp6` 解析和 Windows 路径迁移。
- 可用 Docker 验证面板 Linux 逻辑（不需要运行游戏服务器）：

```bash
docker run --rm -v "$(pwd):/app" -w /app python:3.12-slim \
  python -m unittest discover -s tests -v
```

> Linux 专用测试用模拟的 Wine 进程验证启动/停止/`/proc` 检测；真实游戏服务器在 Wine 中的
> 端到端联机仍需在目标 Linux 主机上用官方安装文件和客户端验证。Windows 上已用
> Astroneer Dedicated Server 1.47.12.0 验证过原生 IPv6、RCON 和游戏内进入世界流程。

## 已知限制

- 官方服务端不是原生 Linux 程序；Linux 依赖 Wine 或社区容器方案。
- 旧版 Wine（<10.6）可能需要关闭服务器和客户端加密，本面板不默认设置该选项。
- 无法把域名作为游戏内直连地址；联机域名只用于 AAAA/DDNS/诊断。
- 公网 IPv4 是服务器 `PublicIP` 的必要值；纯 IPv6 且没有公网 IPv4 的主机需要额外网络方案。
- 真实 Linux 游戏服务器的 Wine 兼容性受 Wine 版本、前缀和发行版依赖影响。

## 参考

- [Astroneer 官方：自建专用服务器设置](https://blog.astroneer.space/p/astroneer-dedicated-server-details/)
- [Astroneer 官方：Dedicated Servers](https://astroneer.space/dedicatedserver/)
- [Esinko/AstroneerRconClient：RCON 命令与响应格式](https://github.com/Esinko/AstroneerRconClient)
- [birdhimself/astroneer-docker：社区 Linux Docker 方案](https://github.com/birdhimself/astroneer-docker)

本项目与 System Era Softworks 无关联；Astroneer、ASTRONEER 及相关素材归其各自权利人所有。
