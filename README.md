# 微信媒体助手 · Weixin Media

在个人微信 ClawBot 会话中处理带链接的分享文案，按顺序返回图片、图集或视频。程序通过 iLink 长轮询接收消息，只响应绑定用户。链接识别和媒体处理在本机完成，无需控制桌面微信或配置模型密钥。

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

单个作品最多处理 50 项媒体，源文件处理上限为 550 MiB，单张图片上限为 25 MiB。单个视频和压缩包的发送上限为 120 MiB。大视频按关键帧无重编码分段。以上均为本项目配置。

只处理有权访问和使用的内容。不要把登录凭据、Cookie、带签名的完整网址或原始聊天记录放进 issue、提交或公开日志。

## 开发与测试

项目使用 Python 3.12、FFmpeg 和 ffprobe。Python 依赖见 [requirements.txt](requirements.txt)。解析器使用 [ParseHub](https://github.com/z-mio/ParseHub)，微信客户端使用社区项目 [weixin-ilink-client](https://github.com/69gg/weixin-ilink-client)。升级解析库后需重新验证各适配器。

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
| [media.py](media.py) | 媒体校验、封装、分段和 ZIP |
| [service.py](service.py) | 发送队列、分页、失败处理和本机提醒 |
| [mac/](mac/) | 可选的 macOS 通知组件 |

## 运行状态与隐私

- `BOT_STATE_DIR` 指定独立的私有状态目录。目录归运行用户所有，权限应为 `0700`。凭据以文件保存，状态目录应位于仓库之外。
- 不要让多个轮询进程使用同一份绑定。实况进度在重启后会丢失，更新前应检查是否还有任务或未发送的内容。
- `管理后台服务.command` 的 `status` 和 `logs` 子命令用于查看已安装的 macOS LaunchAgent。该脚本依赖已有的本机安装。停止服务的选项也会停用登录自启。
- `LISTEN` 表示开始监听，`POLL_OK` 表示本次启动后首次收到有效长轮询响应。服务端接受消息和手机端实际播放需要分别验证。
- 源码使用 `main` 分支维护，版本通过 Git 标签标记。仓库不包含登录状态、个人运行日志或部署密钥。提交代码不会自动更新本地常驻服务。
