#!/bin/bash
set -eu
cd -- "$(dirname -- "$0")"
if [[ $(uname -s) == Linux ]]; then
  if [[ $# == 0 ]]; then
    set -- start
  fi
  exec ./linux/service.sh "$@"
fi
umask 077
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
if [[ -z "${BOT_STATE_DIR:-}" && -f "$HOME/Library/LaunchAgents/local.weixin-media.bot.plist" && -x "./管理后台服务.command" ]]; then
  if [[ $# == 0 ]]; then
    exec ./管理后台服务.command start
  fi
  export BOT_STATE_DIR="$HOME/Library/Application Support/WeixinMedia/state"
fi
if ! command -v ffmpeg >/dev/null || ! command -v ffprobe >/dev/null; then
  echo "需要 FFmpeg 和 ffprobe。"
  exit 1
fi
runtime=.venv
if [[ ! -x .venv/bin/python || ! -f .venv/dependencies-ready || requirements.txt -nt .venv/dependencies-ready ]]; then
  python3.12 -m venv .venv
  .venv/bin/python -m pip install --disable-pip-version-check --only-binary=:all: --no-binary=signerpy -r requirements.txt
  .venv/bin/python -m pip check
  touch .venv/dependencies-ready
fi
if [[ "${1:-}" == "--status" ]]; then
  exec "$runtime/bin/python" -B bot.py --status
fi
if [[ "$("$runtime/bin/python" -B bot.py --status)" == *"未绑定"* ]]; then
  echo "请在这台 Mac 的浏览器打开下方本机网址扫码，验证码仅在本机页面填写。"
  "$runtime/bin/python" -B bot.py --login
fi
echo "出现 LISTEN 后，直接在微信 ClawBot 粘贴分享文案。按 Control+C 停止。"
exec "$runtime/bin/python" -B bot.py "$@"
