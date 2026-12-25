# 第三方声明与参考资料

微信媒体助手本身采用 [MIT License](LICENSE)。以下署名和许可分别适用于对应的上游项目。

## 核心依赖

下方按 [requirements.txt](requirements.txt) 固定的版本列出。许可文本取自对应上游源码的 `LICENSE` 文件。

### ParseHub 2.4.12

[梓澪（z-mio）](https://github.com/z-mio) · [项目源码](https://github.com/z-mio/ParseHub/tree/52ff631e0f05c787c3389f8a025f5f11cbbfb2af) · [原始许可](https://github.com/z-mio/ParseHub/blob/52ff631e0f05c787c3389f8a025f5f11cbbfb2af/LICENSE)

```text
MIT License

Copyright (c) 2024 梓澪

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

### weixin-ilink-client 0.1.0

[Null（69gg）](https://github.com/69gg) · [项目源码](https://github.com/69gg/weixin-ilink-client/tree/e77caf0f1e0b971a85f760bc8373f34799088a2d) · [原始许可](https://github.com/69gg/weixin-ilink-client/blob/e77caf0f1e0b971a85f760bc8373f34799088a2d/LICENSE)

该 SDK 的[第三方声明](https://github.com/69gg/weixin-ilink-client/blob/e77caf0f1e0b971a85f760bc8373f34799088a2d/THIRD_PARTY_NOTICES.md)说明，其独立的 Python 实现研究了腾讯 [openclaw-weixin](https://github.com/Tencent/openclaw-weixin) 2.4.6 的协议行为。该参考项目版权归腾讯所有，采用 [MIT 许可](https://github.com/Tencent/openclaw-weixin/blob/ffc7ae1686e84da944579af37f4fbef522183688/LICENSE)。

```text
MIT License

Copyright (c) 2026 Null <pylindex@qq.com>

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## 其他组件

| 组件 | 用途 |
| --- | --- |
| [FFmpeg / ffprobe](https://ffmpeg.org/legal.html) | 独立命令行工具，用于媒体检查、封装和分段。许可取决于所用构建及其启用的组件。 |
| [curl](https://curl.se/docs/copyright.html) | B 站视频公开元数据的备用 HTTP 客户端 |
| [HTTPX](https://github.com/encode/httpx) | 异步网络请求 |
| [httpcore](https://github.com/encode/httpcore) | HTTP 连接池与 TCP 连接控制 |
| [ifaddr](https://github.com/pydron/ifaddr) | 枚举本机网络接口地址 |
| [aiohttp](https://github.com/aio-libs/aiohttp) | 本机扫码登录页面 |
| [python-qrcode](https://github.com/lincolnloop/python-qrcode) | 登录二维码生成 |
| [Pillow](https://github.com/python-pillow/Pillow) | 图片读取、校验与格式转换 |
| [Beautiful Soup](https://pypi.org/project/beautifulsoup4/) | 页面解析，由 ParseHub 的依赖一并安装 |

## 交互参考与测试样本

- 交互设计参考 [z-mio/parse_hub_bot](https://github.com/z-mio/parse_hub_bot)（[MIT 许可](https://github.com/z-mio/parse_hub_bot/blob/ce4ae8362b84b4dd13bdc977cf43bef47e7b788f/LICENSE)）与 [@DouYintg_bot](https://t.me/DouYintg_bot)。调研时也查阅了 [gdtool/DouYintg_bot](https://github.com/gdtool/DouYintg_bot) 的公开代码，未核实它与线上实例当前部署的版本关系。
- 多平台兼容性验证使用了 [ucmao/media-parser 的公开样本集](https://github.com/ucmao/media-parser/blob/main/tests/live_parser_samples.json)、[ParseHub 测试用例](https://github.com/z-mio/ParseHub/blob/52ff631e0f05c787c3389f8a025f5f11cbbfb2af/test/test_core_offline.py)和 [yt-dlp 的 Twitter 测试用例](https://github.com/yt-dlp/yt-dlp/blob/master/yt_dlp/extractor/twitter.py)中的公开链接。
- 小红书分享链接调研还参考了 [xhs-data-helper #21](https://github.com/PeanutSplash/xhs-data-helper/issues/21)、[parse-video #81](https://github.com/wujunwei928/parse-video/issues/81) 和 [XHS-Downloader #328](https://github.com/JoeanAmier/XHS-Downloader/issues/328) 的公开讨论。感谢提供复现样本的贡献者。
