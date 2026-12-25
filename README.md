# 微信媒体助手 · Weixin Media

在个人微信 ClawBot 会话中处理带链接的分享文案，按顺序返回图片、图集或视频。程序通过 iLink 长轮询接收消息，只响应绑定用户。链接识别和媒体处理在本机完成，无需控制桌面微信或配置模型密钥。

**快速导航**　[macOS 登录自启](#macos-launchd) · [Linux systemd](#linux-systemd) · [Docker 部署](#docker-compose) · [更新与恢复](#upgrade) · [常见问题](#常见问题) · [会话指令](#会话指令)

## 项目基础与致谢

微信媒体助手基于 **梓澪的 [ParseHub](https://github.com/z-mio/ParseHub)** 和 **Null 的 [weixin-ilink-client](https://github.com/69gg/weixin-ilink-client)** 开发。感谢两位作者和上游贡献者提供多平台解析与微信接入能力。

| 直接依赖 | 本项目如何使用 | 上游许可 |
| --- | --- | --- |
| [z-mio/ParseHub 2.4.12](https://github.com/z-mio/ParseHub/tree/52ff631e0f05c787c3389f8a025f5f11cbbfb2af) | [多平台适配](aggregate.py)复用解析器和媒体类型，[小红书解析](sources.py)调用页面提取逻辑，[X 适配](xvideo.py)扩展其解析器。 | [MIT](https://github.com/z-mio/ParseHub/blob/52ff631e0f05c787c3389f8a025f5f11cbbfb2af/LICENSE) |
| [69gg/weixin-ilink-client 0.1.0](https://github.com/69gg/weixin-ilink-client/tree/e77caf0f1e0b971a85f760bc8373f34799088a2d) | [扫码绑定](login.py)、[凭据与传输](common.py)、[长轮询](bot.py)和[消息发送](service.py)使用这个非官方 Python 客户端。 | [MIT](https://github.com/69gg/weixin-ilink-client/blob/e77caf0f1e0b971a85f760bc8373f34799088a2d/LICENSE) |

**交互参考**　粘贴分享文案、直接接收图集或视频的体验，参考了梓澪的 [@ParseHubot](https://t.me/ParseHubot)（[z-mio/parse_hub_bot](https://github.com/z-mio/parse_hub_bot)）和 [@DouYintg_bot](https://t.me/DouYintg_bot)（[同名公开项目](https://github.com/gdtool/DouYintg_bot)）。本项目与 ParseHubot 共用 ParseHub 解析库，在微信端独立实现了私聊队列、分页续发、图片打包和 macOS 提醒。运行时不调用这两个 Telegram 机器人。

**媒体工具**　[FFmpeg 和 ffprobe](https://ffmpeg.org/) 负责媒体检查、封装和分段。两个核心依赖的版权声明、许可原文、其他依赖及测试样本出处见[第三方声明](THIRD_PARTY_NOTICES.md)。

## 安装与部署

| 使用环境 | 推荐方式 | 需要准备 |
| --- | --- | --- |
| 日常使用的 Mac | [macOS 登录自启](#macos-launchd) | Homebrew、当前用户的图形登录会话 |
| 原生 Linux 服务器 | [systemd 开机自启](#linux-systemd) | Ubuntu 24.04、带 sudo 权限的普通账号 |
| 已有 Docker 的服务器 | [Docker Compose](#docker-compose) | Git、Docker Engine、Compose v2 |
| 已经装好，只想升级 | [更新与恢复](#upgrade) | 先确认部署方式与状态目录 |

先在手机微信中确认可以使用 **ClawBot**。选择一种部署方式，同一份绑定只运行一个实例。请只处理有权使用的内容。登录页会显示二维码，终端打印的完整登录地址含临时密钥，请勿转发、截图公开或写入日志。

<a name="macos-launchd"></a>

### macOS · launchd 登录自启

以下步骤适合首次安装。使用当前用户打开终端，不要加 `sudo`。程序放在 `~/Library/Application Support/WeixinMedia/app`，Python 环境和绑定数据分别放在同级的 `runtime` 和 `state` 目录。已安装过的用户请直接看[更新流程](#upgrade)。

**1. 安装依赖并获取源码**

先准备 [Homebrew](https://brew.sh/)，然后在终端执行。命令会在已有同名安装时退出，避免覆盖旧数据。

```zsh
(
  set -e
  umask 077
  BASE="$HOME/Library/Application Support/WeixinMedia"
  if [ -e "$BASE" ] || [ -e "$HOME/Library/LaunchAgents/local.weixin-media.bot.plist" ]; then
    echo "检测到已有安装，请先核对目录和服务状态。"
    exit 1
  fi
  brew install git python@3.12 ffmpeg
  mkdir -p "$BASE/state"
  git clone https://github.com/tradzero/weixin-media.git "$BASE/app"
  cd "$BASE/app"
  python3.12 -m venv "$BASE/runtime"
  "$BASE/runtime/bin/python" -m pip install --only-binary=:all: --no-binary=signerpy -r requirements.txt
  "$BASE/runtime/bin/python" -m pip check
  ffprobe -version | head -1
)
```

若依赖安装中断，重新定义 `BASE="$HOME/Library/Application Support/WeixinMedia"`，进入 `"$BASE/app"`，重试虚拟环境和依赖安装步骤。不要为重试清空已有的 `state` 目录。

**2. 在本机扫码绑定**

```zsh
BASE="$HOME/Library/Application Support/WeixinMedia"
cd "$BASE/app" && BOT_STATE_DIR="$BASE/state" "$BASE/runtime/bin/python" -B bot.py --login
```

在同一台 Mac 的浏览器里打开终端打印的完整 `http://127.0.0.1:端口/#…` 地址，保留 `#` 后的内容。按页面提示扫码、确认，等登录进程退出。已有有效绑定时程序会直接返回。

**3. 创建用户级 LaunchAgent**

下方命令用 Python 生成含本机绝对路径的 plist，兼容 Apple Silicon 和 Intel Mac。生成时会检查绑定文件，已有同名配置时不会覆盖。仓库里的 `管理后台服务.command` 用于管理已安装的任务，首次使用需要先完成这一步。

<details>
<summary>展开复制一次性配置命令</summary>

```zsh
(
  set -e
  umask 077
  BASE="$HOME/Library/Application Support/WeixinMedia"
  cd "$BASE/app"
  "$BASE/runtime/bin/python" -B - <<'PY'
from pathlib import Path
import os, plistlib, shutil
base = Path.home() / "Library/Application Support/WeixinMedia"
label = "local.weixin-media.bot"
plist = Path.home() / "Library/LaunchAgents" / (label + ".plist")
if not (base / "state/credentials.json").is_file():
    raise SystemExit("未找到绑定，请先完成扫码。")
tools = [shutil.which(name) for name in ("ffmpeg", "ffprobe")]
if not all(tools):
    raise SystemExit("缺少 ffmpeg 或 ffprobe。")
path = [str(Path(tool).parent) for tool in tools] + ["/usr/bin", "/bin", "/usr/sbin", "/sbin"]
config = {
    "Label": label,
    "ProgramArguments": [str(base / "runtime/bin/python"), "-B", str(base / "app/bot.py"), "--launchd"],
    "WorkingDirectory": str(base / "app"),
    "EnvironmentVariables": {
        "PATH": os.pathsep.join(dict.fromkeys(path)),
        "BOT_STATE_DIR": str(base / "state"),
        "XDG_CACHE_HOME": str(base / "cache"),
        "PYTHONNOUSERSITE": "1",
        "PYTHONUNBUFFERED": "1",
    },
    "RunAtLoad": True,
    "KeepAlive": {"SuccessfulExit": False},
    "ThrottleInterval": 60,
    "ExitTimeOut": 25,
    "Umask": 0o077,
    "StandardErrorPath": str(base / "startup.log"),
}
plist.parent.mkdir(parents=True, exist_ok=True)
with plist.open("xb") as output:
    plistlib.dump(config, output)
PY
  /usr/bin/plutil -lint "$HOME/Library/LaunchAgents/local.weixin-media.bot.plist"
)
```

</details>

**4. 启动和检查**

```zsh
cd "$HOME/Library/Application Support/WeixinMedia/app" && ./管理后台服务.command start
```

约半分钟后，在同一目录运行 `./管理后台服务.command status`。确认本次启动依次出现 `LISTEN` 和 `POLL_OK`，再向 ClawBot 发「帮助」。正常情况下会收到指令列表。可以关闭终端，之后每次用户登录时自动启动，电脑休眠或用户退出期间暂停。

| 在安装目录中运行 | 作用 |
| --- | --- |
| `./管理后台服务.command status` | 查看进程、绑定与会话锁 |
| `./管理后台服务.command logs` | 查看最近 40 行服务日志 |
| `./管理后台服务.command stop` | 停止并停用登录自启，保留绑定 |
| `./管理后台服务.command start` | 启用登录自启并启动 |

可选的本机发送中断提醒依赖 Xcode Command Line Tools。首次安装时在 `app` 目录运行 `./mac/build.sh "$HOME/Library/Application Support/WeixinMedia"`，然后运行 `./mac/测试Mac通知.command`，按提示授权。已有同名通知组件时构建脚本会停止，日常更新无需重复安装。

<a name="linux-systemd"></a>

### Linux · systemd 开机自启

以下步骤适用于使用 systemd 的 Ubuntu 24.04。程序使用 Python 3.12，依赖版本较旧的系统可选 [Docker Compose](#docker-compose)。服务器只需主动连接微信、分享站点和媒体 CDN，无需桌面环境或开放登录端口。常规解析会检查数据分区是否至少剩余 1,300 MiB。媒体下载客户端设置了 `trust_env=False`，只设置 `HTTPS_PROXY` 不会改变这部分请求的出口。

**1. 安装系统依赖和服务**

用同一个有 sudo 权限的普通账号安装和更新。请勿以 root 身份运行[管理脚本](linux/service.sh)。脚本按需调用 sudo，使用独立的 `weixin-media` 系统账号运行机器人。已有安装请看[更新流程](#linux-update)。

```bash
(
  set -eu
  umask 022
  BASE=/opt/weixin-media
  if [ "$(id -u)" = 0 ] || [ "$(ps -p 1 -o comm=)" != systemd ]; then
    echo "请在使用 systemd 的主机上以普通账号执行。"
    exit 1
  fi
  if [ -e "$BASE" ] || [ -L "$BASE" ]; then
    echo "安装目录已存在，请先检查已有安装。"
    exit 1
  fi
  sudo apt-get update
  sudo apt-get install -y git ca-certificates python3.12-venv ffmpeg curl
  sudo install -d -o "$(id -un)" -g "$(id -gn)" -m 0755 "$BASE"
  git clone --branch main https://github.com/tradzero/weixin-media.git "$BASE/app"
  cd "$BASE/app"
  ./linux/service.sh install
)
```

`install` 创建服务账号和目录，安装 Python 依赖，运行 `pip check` 和离线测试，再校验并安装 [weixin-media.service](linux/weixin-media.service)。此时尚未启动轮询。若依赖下载中断，修复网络后可进入 `/opt/weixin-media/app` 重试 `./linux/service.sh install`。脚本会拒绝覆盖已有的同名服务。

| 路径 | 内容 |
| --- | --- |
| `/opt/weixin-media/app`、`/opt/weixin-media/runtime` | 源码与虚拟环境，由安装账号维护 |
| `/var/lib/weixin-media` | 绑定、游标、队列、会话锁和待发送媒体，权限 `0700` |
| `/var/cache/weixin-media` | 可重建的工具缓存，权限 `0700` |
| `/etc/systemd/system/weixin-media.service` | 系统级服务配置。自定义设置建议使用 `sudo systemctl edit weixin-media.service` 单独保存 |

**2. 在服务器上启动绑定，回到个人电脑扫码**

若从 Mac 或容器迁移，先完成待发任务并停止原实例。跨主机的会话锁无法阻止重复轮询。在服务器 SSH 终端运行下列命令，保持连接。

```bash
cd /opt/weixin-media/app && ./linux/service.sh login
```

服务器会打印临时地址 `http://127.0.0.1:端口/#…`。在个人电脑另开终端，将下面两处 `55123` 都替换为实际端口，并替换服务器账号与主机名。

```bash
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:55123:127.0.0.1:55123 user@server
```

在个人电脑的浏览器打开服务器打印的完整地址。保留 `127.0.0.1`、原端口和 `#` 后面的临时密钥。换成 `localhost` 或更改端口会触发登录页校验，返回 403。若本地端口被占用，结束本轮登录后重新运行 `login` 获取新端口。

用手机扫码并确认。等服务器显示「凭据已保存」和「空闲」后，按 Ctrl+C 关闭转发。已有绑定时会显示 `LOGIN saved` 并跳过扫码。若仍显示「未绑定」，重新执行本步。

**3. 启动和验收**

```bash
cd /opt/weixin-media/app && ./linux/service.sh start
```

```bash
cd /opt/weixin-media/app && ./linux/service.sh status
sudo journalctl -b -u weixin-media.service -n 40 -f
```

确认 `UnitFileState=enabled`、`ActiveState=active`。查看本次启动日志，依次出现 `LISTEN` 和 `POLL_OK` 后，在 ClawBot 发「帮助」验证收发。按 Ctrl+C 退出日志跟踪。退出 SSH 后服务继续运行，下次开机自动启动。

| 在 `/opt/weixin-media/app` 中运行 | 作用 |
| --- | --- |
| `./linux/service.sh status` | 查看进程、自启状态、本地绑定和会话锁 |
| `./linux/service.sh logs` | 查看本次开机以来最近 40 行服务日志 |
| `./linux/service.sh restart` | 重启服务，保留自启设置 |
| `./linux/service.sh stop` | 停止并停用开机自启，保留绑定 |
| `./linux/service.sh start` | 启用开机自启并启动 |
| `./linux/service.sh update` | [检查并更新](#linux-update)，保留自启设置 |

只想临时暂停时，用 `sudo systemctl stop weixin-media.service`，再用 `sudo systemctl start weixin-media.service` 恢复。Linux 上也可使用 `./管理后台服务.command status` 等同名子命令，`./启动媒体助手.command` 默认执行 `start`。Linux 不会弹出 Mac 通知，发送中断可在日志中查看 `delivery-paused`。

### Docker Compose

以下命令面向原生 Linux 上的 Docker Engine 和 Compose v2。使用同一个有 Docker 权限的普通用户完成安装、登录和更新。首次绑定需要在浏览器里打开本机地址，远程服务器可以通过 SSH 转发。宿主机无需额外安装 Python 或 FFmpeg。

**1. 克隆仓库、准备持久化目录并构建镜像**

```bash
(
  set -eu
  umask 077
  git clone https://github.com/tradzero/weixin-media.git "$HOME/weixin-media"
  cd "$HOME/weixin-media"
  STATE="$HOME/.local/share/weixin-media"
  install -d -m 700 "$STATE"
  printf 'WEIXIN_STATE_DIR=%s\nBOT_UID=%s\nBOT_GID=%s\n' \
    "$STATE" "$(id -u)" "$(id -g)" > .env
  docker compose config --quiet
  docker compose build bot
)
```

`.env` 保留本机目录和用户 ID。Compose 会将该目录挂载到容器内的 `/state`，用于保存绑定、消息游标和发送队列。请勿把它提交到 Git。若使用自定义路径，下面登录命令中的 `STATE` 也要指向该目录。

**2. 用一次性容器完成绑定**

登录页只监听 `127.0.0.1`。首次登录的容器临时使用 [host 网络](https://docs.docker.com/engine/network/drivers/host/)，让宿主机能访问回环地址。普通端口映射无法连接到容器内部的回环监听。常驻容器使用 Compose 默认网络，无需开放任何入站端口。

```bash
(
  set -eu
  cd "$HOME/weixin-media"
  STATE="$HOME/.local/share/weixin-media"
  IMAGE="$(docker compose config --images)"
  docker run --rm --network host --cap-drop ALL \
    --security-opt no-new-privileges:true \
    --user "$(id -u):$(id -g)" \
    --mount "type=bind,src=$STATE,dst=/state" \
    "$IMAGE" python -B bot.py --login
)
```

- **本机有浏览器**　打开终端打印的完整登录地址并扫码。容器保存绑定后会自动退出。
- **远程 Linux 服务器**　保留登录终端，在自己电脑上另开终端。假设实际打印的端口是 `50123`，运行 `ssh -N -L 127.0.0.1:50123:127.0.0.1:50123 user@server`，将两处端口和服务器账号替换为实际值。随后在自己电脑的浏览器打开原完整地址。绑定成功后按 Ctrl+C 关闭隧道。不要向公网开放登录端口。
- **Docker Desktop**　使用这条登录命令需要 [Docker Desktop 4.34 或更高版本并启用 host networking](https://docs.docker.com/engine/network/drivers/host/)。macOS 用户也可直接选择上面的 launchd 方式。

**3. 检查绑定并启动**

在新终端中先切换到仓库目录。运行第一组命令，确认看到「凭据已保存」和「空闲」。若提示已有进程持有会话锁，先检查是否已有实例在运行。

```bash
cd "$HOME/weixin-media" && docker compose run --rm --no-deps bot python -B bot.py --status
```

```bash
(
  set -e
  cd "$HOME/weixin-media"
  docker compose up -d --no-build bot
  docker compose ps
  docker compose logs --tail 30 -f bot
)
```

看到 `POLL_OK` 后，在 ClawBot 发「帮助」验收。按 Ctrl+C 只会退出日志跟踪。用 `docker compose stop bot` 暂停、`docker compose start bot` 恢复。

**可选的自动重启**　当前 [compose.yaml](compose.yaml) 没有设置[自动重启策略](https://docs.docker.com/engine/containers/start-containers-automatically/)。如果希望容器在 Docker 重启后恢复运行，可将下列内容合并进仓库根目录的 `compose.override.yaml`，再执行 `docker compose up -d bot`。这个本机配置无需提交。若绑定失效，应先停止容器，避免重复重启。

```yaml
services:
  bot:
    restart: unless-stopped
```

<a name="upgrade"></a>

### 更新与恢复

更新前先完成待发送的「继续」「打包」或「实况」任务。停止服务会丢失内存中的实况地址。保留当前状态目录，正常升级无需重新扫码。先运行 `git status --short` 和 `git rev-parse HEAD`，确认没有要保留的本地修改，记下更新前的提交号。以下命令适用于按本文从 Git 克隆、检出 `main` 的安装。

**macOS**　在程序停止后更新源码和依赖，再启动服务。脚本会先确认运行目录是独立的 Git 仓库。旧的手工拷贝安装请先核对来源和实际路径，勿覆盖已有状态目录。

```zsh
(
  set -e
  BASE="$HOME/Library/Application Support/WeixinMedia"
  cd "$BASE/app"
  if [ ! -d .git ] || [ "$(git branch --show-current)" != main ] || [ -n "$(git status --porcelain)" ]; then
    echo "请检查仓库路径、分支和本地改动"
    exit 1
  fi
  git rev-parse HEAD
  git fetch origin main
  git merge-base --is-ancestor HEAD origin/main
  if [ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ]; then
    echo "已是最新版本，跳过重启。"
    exit 0
  fi
  ./管理后台服务.command stop
  git merge --ff-only origin/main
  "$BASE/runtime/bin/python" -m pip install --only-binary=:all: --no-binary=signerpy -r requirements.txt
  "$BASE/runtime/bin/python" -m pip check
  "$BASE/runtime/bin/python" -B -m unittest -q
  ./管理后台服务.command start
)
```

<a name="linux-update"></a>

**Linux systemd**　使用安装时的普通账号。升级前保存 `git rev-parse HEAD` 输出的提交号。直接运行更新脚本，由它检查并拉取新版本。提前执行 `git pull` 会让脚本误以为程序已经更新，跳过依赖和服务配置同步。

```bash
(
  set -eu
  cd /opt/weixin-media/app
  git rev-parse HEAD
  ./linux/service.sh update
  ./linux/service.sh status
  ./linux/service.sh logs
)
```

- 工作区需干净、位于 `main` 分支且能快进到 `origin/main`。服务文件有本地修改时先核对差异。没有新提交时跳过重启。
- 脚本在临时目录校验新版本的服务文件并运行离线测试。依赖有变化时，先准备安装包并在独立虚拟环境中测试。预检失败不会停止原服务。
- 通过预检后才暂停正在运行的实例，快进源码，按需更新依赖和服务文件。只有更新前正在运行的实例会重新启动。已停用的实例保持停用。绑定和队列继续使用 `/var/lib/weixin-media`。
- 如果停机后某一步失败，脚本会退出。先检查报错和当前 Git 提交，修复后再启动。若要退回旧版，先停止服务，在干净的源码目录中运行 `git switch --detach <更新前提交号>`，按下面的步骤恢复该提交的依赖和服务文件。

<details>
<summary>Linux 恢复命令（已停止服务并切回目标提交后执行）</summary>

只适用于使用仓库原版服务文件的安装。先检查 `git rev-parse HEAD` 和 `systemctl cat weixin-media.service`，确认可以覆盖系统中的主服务文件。保留已有的状态目录和单独的自定义配置。原本停用的服务可以跳过最后两条启动和查看日志的命令。

```bash
(
  set -eu
  umask 022
  cd /opt/weixin-media/app
  PY=/opt/weixin-media/runtime/bin/python
  "$PY" -m pip install --only-binary=:all: --no-binary=signerpy -r requirements.txt
  "$PY" -m pip check
  "$PY" -B -m unittest -q
  systemd-analyze verify linux/weixin-media.service
  sudo install -o root -g root -m 0644 linux/weixin-media.service /etc/systemd/system/weixin-media.service
  sudo systemctl daemon-reload
  sudo systemctl start weixin-media.service
  ./linux/service.sh logs
)
```

</details>

**Docker**　先构建候选镜像，再替换容器。只执行 `docker compose restart` 不会应用新的代码。更新时继续使用原来的 `.env`、项目名和挂载目录。

```bash
(
  set -e
  cd "$HOME/weixin-media"
  if [ ! -d .git ] || [ ! -f .env ] || [ "$(git branch --show-current)" != main ] || ! git diff --quiet HEAD; then
    echo "请检查 .env、分支和本地改动"
    exit 1
  fi
  git rev-parse HEAD
  git pull --ff-only origin main
  docker compose config --quiet
  docker compose build bot
  docker run --rm --network none --user "$(id -u):$(id -g)" \
    "$(docker compose config --images)" python -B -m unittest -q
  docker compose up -d --no-build bot
  docker compose logs --since 2m --tail 30 bot
)
```

**验收与恢复**　确认新进程的日志中出现本轮 `LISTEN`、`POLL_OK`，再发送「帮助」。Mac 的 `stop` 会停用登录自启，更新中断时要在排查完成后重新 `start`。若新版无法启动，在仓库目录用 `git switch --detach <更新前提交号>` 切回已验证的代码，Mac 重新安装该版本依赖并启动，Docker 重新构建并替换容器。恢复后需用 `git switch main` 回到主分支才能继续按上述步骤更新。不要删除 `credentials.json`、`cursor.json`、`queue.sqlite` 或会话锁。

### 常见问题

| 现象 | 检查方法 |
| --- | --- |
| 扫码页打不开 | 登录进程需保持运行。每次使用新打印的完整地址，保留 `#` 后的临时密钥。远程访问检查 SSH 隧道的端口 |
| 报状态目录权限错误 | 确认目录是实际目录、归运行用户所有且权限为 `0700`。Docker 另查 `.env` 的 UID、GID 和 `docker compose config` 中的挂载路径 |
| 启动后提示未绑定 | 确认登录和常驻进程使用同一目录。macOS 检查 `BOT_STATE_DIR`，Linux systemd 检查服务账号和 `/var/lib/weixin-media`，Docker 检查宿主机目录是否挂到 `/state` |
| 有进程但没有回复 | 先检查本次启动的 `POLL_OK` 和 `HALT`。Mac 另查 `~/Library/Application Support/WeixinMedia/startup.log` 与 `state/service.log`，Linux 运行 `./linux/service.sh logs`，Docker 查看 `docker compose logs --tail 50 bot`。只响应绑定本人的文本消息 |
| systemd 提示 `start-limit-hit` | 异常退出后每隔 45 秒重试，10 分钟内最多启动 4 次。先排查绑定与网络，修复后执行 `sudo systemctl reset-failed weixin-media.service` 和 `sudo systemctl start weixin-media.service` |
| 同一绑定已被占用 | 找到并停止重复进程，不要删除锁文件。若服务在另一台机器上，也先检查该机器是否仍在轮询 |

## 会话指令

| 输入 | 行为 |
| --- | --- |
| 含作品链接的分享文案 | 自动识别并去重，单次最多 5 个链接。开始处理时回复「解析中…」 |
| 平台 | 查看已验证过样本、仍在试用和需要登录的平台 |
| 继续 | 从上次取得服务端回执的位置继续发送 |
| 打包 | 将本批图片按顺序打包成 ZIP，包含尚未逐张发出的图片 |
| 实况、实况 2 | 按批查看动态图像，或指定本批第 2 张图片 |
| 音频 | 查询最近一批抖音作品的配乐文字信息 |
| 取消 | 清除当前缓存，无法中断已经在处理的请求 |
| 帮助 | 查看常用指令 |

程序按消息到达顺序处理。每轮最多回复 9 条，包含进度、错误和分页提示。缓存保留 30 分钟。成功解析的新批次替换上一次缓存，整批失败时保留旧进度。实况临时地址只保存在内存里。

## 支持范围

支持抖音、小红书、B 站、快手、微信公众号、X 等平台的部分公开分享链接。平台登录要求、媒体有效期和页面结构会影响结果。具体站点和作品路径见 [platforms.py](platforms.py) 和 [routes.py](routes.py)。公众号文章只取配图。

分享链接仍按平台和作品路径识别。解析得到的媒体地址可以使用任意公网 CDN，图片、视频、实况、独立音轨和 X 分片都适用。媒体请求使用 HTTPS，不携带平台 Cookie。每次新建连接时检查全部 DNS 结果，遇到内网、本机或云元数据地址会拒绝整组结果。重定向和重试也执行相同检查。使用返回 `198.18.0.0/15` 等保留地址的 Fake-IP DNS 时，请让服务使用真实公网解析。

B 站视频详情或播放信息接口返回 HTTP 412 时，程序会用系统 `curl` 通过已校验的公网 IPv4 再查一次公开元数据。该次解析的后续视频接口沿用 `curl`，不携带 Cookie，不跟随跳转。若仍被拒绝，消息会标明失败的步骤。Linux 老版本安装可用 `curl --version` 检查，缺少时运行 `sudo apt-get install curl`。Docker 镜像已包含此工具。B 站媒体优先使用默认 HTTPS 地址，也支持来源返回的 HTTPS 端口 `4483` 和 `8082`。

抖音普通视频默认无需配置 Cookie。分享页返回带平台水印的播放地址时，程序优先尝试对应的无平台水印版本，获取失败时回退到原地址。最终画面取决于平台返回的文件，作者嵌入画面中的标记会保留。图集和实况沿用原来的处理方式。

单个作品最多处理 50 项媒体，源文件处理上限为 550 MiB，单张图片上限为 25 MiB。单个视频和压缩包的发送上限为 120 MiB。大视频按关键帧无重编码分段。以上均为本项目配置。

只处理有权访问和使用的内容。不要把登录凭据、Cookie、带签名的完整网址或原始聊天记录放进 issue、提交或公开日志。

## 开发与测试

项目使用 Python 3.12、FFmpeg 和 ffprobe。Python 依赖见 [requirements.txt](requirements.txt)。部分适配器调用 ParseHub 的内部接口，升级解析库后需重新验证。

在仓库根目录运行离线测试。测试使用模拟请求、临时目录和本地媒体夹具，不需要绑定微信。

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install --only-binary=:all: --no-binary=signerpy -r requirements.txt
.venv/bin/python -m pip check
.venv/bin/python -B -m unittest -q
```

| 文件 | 职责 |
| --- | --- |
| [bot.py](bot.py)、[common.py](common.py)、[login.py](login.py) | 长轮询、绑定、会话锁、消息去重和回执确认 |
| [routes.py](routes.py)、[platforms.py](platforms.py) | 指令、链接识别及站点范围 |
| [sources.py](sources.py)、[aggregate.py](aggregate.py)、[xvideo.py](xvideo.py) | 分享页解析、平台适配和媒体来源检查 |
| [public_net.py](public_net.py) | 校验公网地址，直连已检查的 IP，保留原域名进行 HTTPS 验证 |
| [media.py](media.py) | 媒体校验、封装、分段和 ZIP |
| [service.py](service.py) | 发送队列、分页、失败处理和本机提醒 |
| [mac/](mac/) | 可选的 macOS 通知组件 |
| [linux/](linux/) | systemd 服务文件和安装、管理、更新脚本 |

## 运行状态与隐私

- `BOT_STATE_DIR` 指定独立的私有状态目录。目录归运行用户所有，权限应为 `0700`。凭据以文件保存，状态目录应位于仓库之外。
- 自动拦截当前网络接口上的 IP。若云端 NAT 公网 IP 或 Docker 宿主机公网 IP 在服务内不可见，可用环境变量 `BOT_LOCAL_IPS` 补充，多个 IP 用空格分隔。systemd 可通过 `sudo systemctl edit weixin-media.service` 在 `[Service]` 下添加 `Environment="BOT_LOCAL_IPS=你的公网IP"` 并重启服务。Docker Compose 可在本地 `.env` 中设置 `BOT_LOCAL_IPS` 后重建容器。公网 IP 变化后需同步更新。
- 不要让多个轮询进程使用同一份绑定。实况进度在重启后会丢失，更新前应检查是否还有任务或未发送的内容。
- `管理后台服务.command` 在 macOS 上管理 LaunchAgent，在 Linux 上调用 `linux/service.sh`。两种方式的 `stop` 都会停用自启。
- `LISTEN` 表示开始监听，`POLL_OK` 表示本次启动后首次收到有效长轮询响应。服务端接受消息和手机端实际播放需要分别验证。
- 源码使用 `main` 分支维护，版本通过 Git 标签标记。仓库不包含登录状态、个人运行日志或部署密钥。提交代码不会自动更新本地常驻服务。

## 许可证

本项目采用 [MIT License](LICENSE) 发布。第三方组件保留各自的版权和许可，详见[第三方声明](THIRD_PARTY_NOTICES.md)。
