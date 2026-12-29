# Astroneer 服务端面板 · Linux 部署

> **重要：官方 Astroneer Dedicated Server 目前只有 Windows 版本，没有官方原生 Linux 二进制。**
> 本目录提供的是 **Linux 控制面板 + Wine 运行官方 Windows 服务器** 的部署方式。面板、进程检测、
> 网络诊断、存档管理和 systemd 服务本身都在 Linux 上原生运行；游戏服务器仍由 Wine 执行。
>
> 如果 Wine 环境中无法正常登录/联机，请使用 **Wine 10.6 或更新版本**，或改用社区维护的
> Docker 镜像（见文末“其他选择”）。旧版 Wine 需要关闭 Astroneer 加密，且客户端也必须同步关闭，
> 这不在本面板的默认配置中。

## 架构

```
浏览器 ──HTTP──> Python 面板（Linux 原生，标准库）
                       │ RCON / 进程管理 / INI 编辑
                       ▼
                官方 Windows AstroServer.exe
                       │ Wine 10.6+
                       ▼
              UDP 游戏端口 + IPv6 / IPv4
```

- 面板默认监听 `127.0.0.1:8765`；远程使用建议 SSH 隧道。
- 服务端配置位于 `<服务器目录>/Astro/Saved/Config/WindowsServer/`。
- 实际存档目录为 `<服务器目录>/Astro/Saved/SaveGames`。
  `-SAVEFOLDER` 在 1.47.x 中不会生效；面板在 Linux 上已固定使用这个真实目录。
- 没有存档也能启动服务器：房主首次进服后需要在 **Server Admin** 里创建新游戏。此前出现过
  “加载太阳系后退回主菜单”，真正原因是加入流程不完整，而不是缺少存档。

## 前置要求

- Linux x86_64（Ubuntu 22.04/24.04、Debian 等均可）
- Python **3.10+**（无第三方 Python 依赖）
- **Wine 10.6+**（推荐；支持 Astroneer 的加密网络）与可用的 64 位前缀
- SteamCMD，用于下载/更新官方 Dedicated Server（Steam app **728470**）
- 一个 **公网 IPv4**：官方服务器的 `PublicIP` 必须是公网 IPv4（不能是 `127.0.0.1`、
  内网地址或 IPv6 字面量）。如果服务器在 NAT 后，还需要把游戏 UDP 端口转发/放行。
- 客户端支持 IPv6 时，Astroneer 可以直接走IPv6；否则走服务器的公网 IPv4。

> 面板会把 `PublicIP` 写成公网 IPv4，同时写入 `net.DisableIPv6=0`。
> 游戏内的服务器发现来自 Astroneer 的服务器注册信息；**联机域名不是必须的**，
> 游戏内不需要输入域名。域名只用于 AAAA 检查和 DDNS。
> 仅 IPv4 的客户端能直连时使用公网 IPv4；如果公网 IPv4 不可达，则需要原生 IPv6 或其他网络方案。

## 安装（以 Ubuntu/Debian 为例）

以下命令假定：

- 系统用户：`astroneer`（家目录 `/home/astroneer`）
- 面板目录：`/opt/astroneer-panel`
- 服务器目录：`/home/astroneer/AstroneerServer`
- Wine 前缀：`/home/astroneer/.wine-astroneer`
- 面板数据：`/var/lib/astroneer-panel`

### 1. 创建用户和目录

```bash
sudo useradd --system --create-home --home-dir /home/astroneer --shell /usr/sbin/nologin astroneer
sudo mkdir -p /opt/astroneer-panel /var/lib/astroneer-panel
```

把本项目复制到 `/opt/astroneer-panel`（如果你直接从源码目录运行，可跳过系统安装，直接在当前目录使用）。

```bash
sudo cp -a /path/to/astroneer-panel/. /opt/astroneer-panel/
sudo chown -R astroneer:astroneer /opt/astroneer-panel /var/lib/astroneer-panel
sudo chmod +x /opt/astroneer-panel/start-panel.sh /opt/astroneer-panel/linux/*.sh
```

### 2. 安装基础软件

```bash
sudo dpkg --add-architecture i386
sudo apt update
sudo apt install -y python3 steamcmd ca-certificates curl
```

Ubuntu 上 `steamcmd` 可能在 multiverse 源中：

```bash
sudo apt install -y software-properties-common
sudo add-apt-repository multiverse
sudo apt update
sudo apt install -y steamcmd
```

### 3. 安装 Wine 10.6 或更新版本

先检查：

```bash
wine --version
```

如果显示版本低于 10.6，请安装较新的 Wine。WineHQ 的 Debian 仓库（Debian 12/13）示例：

```bash
sudo dpkg --add-architecture i386
sudo mkdir -pm755 /etc/apt/keyrings
wget -O - https://dl.winehq.org/wine-builds/winehq.key \
  | sudo gpg --dearmor -o /etc/apt/keyrings/winehq-archive.key -
CODENAME=$(. /etc/os-release; echo "$VERSION_CODENAME")
sudo wget -NP /etc/apt/sources.list.d/ \
  "https://dl.winehq.org/wine-builds/debian/dists/${CODENAME}/winehq-${CODENAME}.sources"
sudo apt update
sudo apt install --install-recommends winehq-stable
```

确认安装后版本号 >= 10.6：

```bash
wine --version
```

> 如果该仓库提供的稳定版仍低于 10.6，可改用 `winehq-devel`/较新版本，或使用社区 Docker 镜像。
> 低于 10.6 的 Wine 运行服务器时，客户端可能因加密不兼容而无法进入世界。

#### Debian 12 的 64 位 Wine 备选

Astroneer 服务端的两个核心可执行文件（`AstroServer.exe` 和
`AstroServer-Win64-Shipping.exe`）都是 **x64**。如果 Debian 12/fnOS 上 i386 的 Wine
依赖（例如 `libavcodec59:i386`、`libavutil57:i386`）无法安装，可以只安装 64 位 Wine 部分：

```bash
sudo apt install --install-recommends wine-stable-amd64
/opt/wine-stable/bin/wine64 --version
```

然后让面板使用这个 64 位加载器：

```bash
export ASTRO_WINE=/opt/wine-stable/bin/wine64
export WINEPREFIX="$HOME/.wine-astroneer"
export WINEARCH=win64
bash linux/prepare-wine.sh
```

`/etc/astroneer-panel.env` 中也要写：

```ini
ASTRO_WINE=/opt/wine-stable/bin/wine64
```

这不会安装 `winehq-stable` 元包，也不提供 32 位 Windows 程序支持；它只针对 Astroneer 的
64 位服务端。如果服务器启动仍然失败，或需要使用 32 位 Windows 工具，请改用 Debian 13、
完整的 Wine i386 依赖或社区 Docker 镜像。Debian 12 的 GnuTLS 仍可能影响加密联机。

### 4. 下载/更新官方服务器（Windows 版）

用 `astroneer` 用户运行（`sudo -u astroneer -H bash -lc '...'` 可以切换到该用户的家目录）：

```bash
sudo -u astroneer -H bash -lc '
cd /opt/astroneer-panel
bash linux/install-server.sh /home/astroneer/AstroneerServer
'
```

该脚本会调用 SteamCMD，并强制下载 **Windows depot**：

```bash
steamcmd +@sSteamCmdForcePlatformType windows \
  +force_install_dir /home/astroneer/AstroneerServer \
  +login anonymous +app_update 728470 validate +quit
```

如果下载失败：

- app 728470 在个别 Steam 账号状态下需要登录，请先在 SteamCMD 中登录再更新；
- 也可以在 Windows 上安装官方 Dedicated Server，然后将其中的
  `Astroneer Dedicated Server` 整个目录复制到 Linux 主机（保留 `AstroServer.exe` 和
  `Astro/Saved/Config/WindowsServer/` 等文件）。

安装脚本成功后会检查 `<目录>/AstroServer.exe` 是否存在。

### 5. 初始化 Wine 前缀

```bash
sudo -u astroneer -H bash -lc '
export WINEPREFIX=/home/astroneer/.wine-astroneer
cd /opt/astroneer-panel
bash linux/prepare-wine.sh
'
```

该脚本使用 64 位前缀并执行 `wineboot -u`。以后面板必须使用同一个 `WINEPREFIX`。

### 6. 配置 systemd 服务

```bash
sudo cp /opt/astroneer-panel/linux/astroneer-panel.env.example /etc/astroneer-panel.env
sudo nano /etc/astroneer-panel.env
sudo chmod 600 /etc/astroneer-panel.env
sudo cp /opt/astroneer-panel/linux/astroneer-panel.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now astroneer-panel
```

`/etc/astroneer-panel.env` 至少应包含：

```ini
ASTRONEER_SERVER_DIR=/home/astroneer/AstroneerServer
WINEPREFIX=/home/astroneer/.wine-astroneer
ASTRO_WINE=/usr/bin/wine
```

如果你的 Wine 可执行文件不在 `/usr/bin/wine`，把它改成实际路径（例如
`/usr/bin/wine64`）。面板启动游戏服务器时会读取 `ASTRO_WINE`、`WINEPREFIX`。

查看服务状态：

```bash
sudo systemctl status astroneer-panel
sudo journalctl -u astroneer-panel -f
```

### 7. 访问面板

默认只绑定回环地址，推荐在本地电脑建立 SSH 隧道：

```bash
ssh -L 8765:127.0.0.1:8765 your-user@你的服务器
```

然后访问 <http://127.0.0.1:8765/>。

如果确实需要跨网络访问面板：

1. 将 systemd 服务中的 `--host 127.0.0.1` 改为 `--host 0.0.0.0`；
2. 在 `/etc/astroneer-panel.env` 中设置强密码：
   `ASTRO_PANEL_PASSWORD=...`；
3. 在防火墙中只放行面板端口，并把面板置于 HTTPS 反向代理之后。

**不要把 RCON 端口（默认 39001/TCP）直接暴露到公网。**

### 8. 在面板里配置并启动

1. 打开“配置”，确认服务器目录是 `/home/astroneer/AstroneerServer`，
   游戏端口和 RCON 端口正确，**启用 IPv6**。
2. 打开“联机”页面，确认“服务器公网 IPv4（PublicIP）”：
   - 面板会自动探测；
   - 如果探测失败或结果不对，手动填入这台服务器的公网 IPv4；
   - 点击“保存并写入 PublicIP”。
3. “联机域名（可选）”可留空；需要 AAAA 检查或自动 DDNS 时再填写。
4. 点击启动服务器。面板在 Linux 上实际执行：

   ```text
   wine <服务器目录>/AstroServer.exe -log
   ```

   这与社区 AstroTuxLauncher 的 Linux 启动参数一致。`PublicIP`、`ServerName` 等写入
   `AstroServerSettings.ini`，`net.DisableIPv6=0` 写入 `Engine.ini`。
5. 防火墙放行游戏 UDP 端口（面板默认 7777；本机原配置为 8777，按实际端口放行）：

   ```bash
   sudo ufw allow 7777/udp
   # 或： sudo ufw allow 8777/udp
   ```

   UFW 默认规则同时作用于 IPv4/IPv6。请确认云服务商的安全组也放行同一 UDP 端口。
   RCON 只需要从本机访问，无需对公网放行。

### 9. 玩家加入

1. 玩家在 Astroneer 的服务器列表/添加服务器中，使用面板显示的“游戏内连接地址”
   （通常是 `<公网 IPv4>:<端口>`）。
2. 点击“加入游戏”。
3. **如果加载太阳系后自动退回主菜单**，请打开 **合作 / CO-OP** 标签，
   再点一次“加入游戏”。这是本机实测通过的加入流程，不是存档损坏。
4. 首次进入时没有存档是正常的；由房主在游戏内通过 Server Admin 创建新游戏。

## 存档与备份

- 默认、也是实际使用的目录：

  ```text
  /home/astroneer/AstroneerServer/Astro/Saved/SaveGames
  ```

- 可在面板的“存档”页面下载/上传 `.savegame`、切换活动存档、创建 ZIP 备份。
- 面板的备份保存在 `/var/lib/astroneer-panel/saves-backups/`。
- 不要把 Windows 路径（如 `D:\Astors\...`）当作 Linux 的 `save_folder`；
  面板在 Linux 上会忽略它并回到实际目录，并给出提示。
- 备份时请先停止游戏服务器，或在面板中执行保存后再备份。

## 更新服务器

先停止服务器，然后重复安装命令：

```bash
sudo -u astroneer -H bash -lc '
cd /opt/astroneer-panel
bash linux/install-server.sh /home/astroneer/AstroneerServer
'
sudo systemctl restart astroneer-panel
```

SteamCMD 的 `validate` 会校验文件。更新后建议重新确认 `Engine.ini` 和存档活动名称。

## 常见问题

**Q：面板里提示未找到 Wine？**  
安装 Wine 10.6+，并确保 `astroneer` 用户的服务环境中能找到 `wine`/`wine64`；
或者在 `/etc/astroneer-panel.env` 中设置 `ASTRO_WINE=/path/to/wine`。

**Q：Wine 日志出现 `Application tried to create a window, but no driver could be loaded`？**  
这说明 Wine 需要一个 X11 显示驱动。可以先安装 `xvfb`，然后让面板通过一个包装脚本启动 Wine，例如
`exec xvfb-run -a /usr/bin/wine "$@"`，并把 `/etc/astroneer-panel.env` 中的
`ASTRO_WINE` 指向该包装脚本。服务端常规启动通常不需要实际显示器；这个报错也可能只是
服务器在无法联网/无法注册时弹出的错误窗口。若能使用社区 Docker 镜像，也可以直接采用该方案。

**Q：服务器启动后马上退出？**  
最常见原因是 `PublicIP` 不是公网 IPv4（例如被手工设为 `127.0.0.1` 或留空）。
请在“联机”页面填写公网 IPv4 并重新保存、启动。其次检查 RCON/配置文件和 Wine 前缀。

**Q：客户端加载后回到主菜单？**  
使用 **合作 / CO-OP → 加入游戏**（见第 9 节）。

**Q：客户端无法通过 IPv6 连接？**  
确认服务器系统有公网 IPv6，防火墙/安全组放行 UDP，`Engine.ini` 中
`net.DisableIPv6=0`，并且玩家客户端支持 IPv6。面板的“链路检查”会显示 UDP 端口是否绑定 `[::]`。

**Q：我只有 IPv6、没有公网 IPv4 怎么办？**  
当前官方服务器的 `PublicIP` 必须写公网 IPv4；IPv6 原生连接不改变这个字段要求。
可以通过有公网 IPv4 的出口/NAT 映射，或改用 IPv4 到 IPv6 的额外网络方案；
本面板不把一个伪造/内网 IPv4 写入 `PublicIP`，因为服务器会启动失败或无法被客户端连接。

**Q：需要跑一个 AstroBridge 客户端吗？**  
不需要。现代 Astroneer 客户端支持原生 IPv6，服务器启用 IPv6 后由服务器注册信息发现。
旧的 `AstroBridge` 源代码/exe 仍保留在项目中供历史参考，但客户端面板不再把它作为联机前提；
将 `PublicIP` 写成 `127.0.0.1` 会让专用服务器自动退出。

**Q：面板端口 8765 被占用/重复启动？**  
同一个面板进程只应运行一次。先 `sudo systemctl stop astroneer-panel`，或在命令行用
`--port 8766` 启动另一个测试实例；不要在同一个实例上并行启动两个面板去管理同一台服务器。

## 测试

Linux 环境下：

```bash
python3 -m unittest discover -s tests -v
```

Linux 专用测试覆盖：

- `/proc` 进程检测（模拟 Wine 命令行包含 `AstroServer.exe`）；
- 通过 `/proc/net/udp6` 识别 IPv6 UDP 监听；
- 通过 `StateStore` 把 Windows 的 `D:\...` 存档路径迁移到 Linux 的实际目录；
- 直接（IPv6 原生）模式写入公网 IPv4。

Windows 环境同样运行该命令，Linux-only 测试会自动跳过。

## 其他选择：社区 Docker 镜像

如果当前发行版的 Wine 版本难以满足要求，社区维护的镜像已经处理了 Wine、图形依赖和
Astroneer 服务器运行环境，例如：

- <https://github.com/birdhimself/astroneer-docker>（镜像 `ghcr.io/birdhimself/astroneer-server:latest`）

该镜像通常提供 `PUBLIC_IP`、`DISABLE_ENCRYPTION` 等环境变量，以及 `/dev/ntsync` 设备和
`./saved:/astrotux/AstroneerServer/Astro/Saved` 挂载。**它是独立的运行方案，不由本面板的
启动/停止按钮控制**；如果你选用它，请用 Docker Compose/`docker` 命令管理游戏服务器，
本面板则适合作为独立的 RCON/状态/存档辅助工具，或直接改用本目录的 Wine 方案以获得完整的
面板生命周期管理。
