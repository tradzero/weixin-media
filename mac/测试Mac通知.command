#!/bin/zsh
set -eu
helper="$HOME/Library/Application Support/WeixinMedia/微信媒体助手.app/Contents/MacOS/Notify"
if [[ ! -x "$helper" ]]; then
    echo "请先安装 Mac 通知组件。"
    exit 1
fi
echo '仅在本机测试通知，不发送微信消息。'
"$helper" status
if ! "$helper" test; then
    echo '未能提交测试通知。请在「系统设置」的「通知」中检查「微信媒体助手」的权限。'
    exit 1
fi
