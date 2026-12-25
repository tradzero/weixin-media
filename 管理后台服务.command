#!/bin/bash
# Use the native service manager on each platform.
set -eu
if [[ $(uname -s) == Linux ]]; then
    exec "$(dirname -- "$0")/linux/service.sh" "$@"
fi
umask 077
label=local.weixin-media.bot
domain="gui/$(id -u)"
job="$domain/$label"
base="$HOME/Library/Application Support/WeixinMedia"
plist="$HOME/Library/LaunchAgents/$label.plist"
if [[ ! -f "$plist" || ! -x "$base/runtime/bin/python" || ! -f "$base/app/bot.py" ]]; then
    echo '本机尚未安装微信媒体助手后台服务。'
    exit 1
fi
show_service_status() {
    local details
    if details="$(launchctl print "$job" 2>/dev/null)"; then
        printf '%s\n' "$details" | awk '/^[[:space:]]*(state|pid|last exit code|runs) = / && !seen[$1]++ {print}'
    else
        echo '当前未加载。'
    fi
    launchctl print-disabled "$domain" | awk -v key="$label" 'index($0,key) && /disabled/ {print "登录自启已停用"}'
    BOT_STATE_DIR="$base/state" "$base/runtime/bin/python" -B "$base/app/bot.py" --status
    if [[ -r "$base/state/service.log" ]]; then
        tail -n 6 "$base/state/service.log"
    fi
}
action="${1:-menu}"
if [[ "$action" == menu ]]; then
    show_service_status
    printf '\n1 启用并启动   2 停止并停用自启   3 查看日志   回车退出\n'
    read -r action || exit 0
fi
case "$action" in
    start|1)
        launchctl enable "$job"
        if ! launchctl print "$job" >/dev/null 2>&1; then
            launchctl bootstrap "$domain" "$plist"
        elif ! launchctl print "$job" | grep -Eq '^[[:space:]]*pid = [0-9]+'; then
            launchctl kickstart "$job"
        fi
        sleep 2
        show_service_status
        ;;
    stop|2)
        launchctl disable "$job"
        if launchctl print "$job" >/dev/null 2>&1; then
            launchctl bootout "$job"
        fi
        echo '已停用登录自启并停止服务。保留本机微信绑定。'
        ;;
    logs|3) tail -n 40 "$base/state/service.log" ;;
    status|--status) show_service_status ;;
    '') exit 0 ;;
    *) echo '可用参数为 status、logs、start、stop。'; exit 2 ;;
esac
