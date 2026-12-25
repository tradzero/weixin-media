#!/bin/bash
# Run as the maintenance user. Only system operations and the bot identity need sudo.
set -euo pipefail
umask 022

base=/opt/weixin-media
app=$base/app
python=$base/runtime/bin/python
account=weixin-media
state=/var/lib/$account
cache=/var/cache/$account
unit=$account.service
installed=/etc/systemd/system/$unit
action=${1:-status}
die() { echo "$*" >&2; exit 1; }

case "$action" in
    install|login|start|stop|restart|update|status|logs) ;;
    --login) action=login ;;
    --status) action=status ;;
    *) echo '用法：linux/service.sh install|login|start|stop|restart|update|status|logs' >&2; exit 2 ;;
esac
[[ $(uname -s) == Linux && $EUID != 0 ]] || die '请在 Linux 上用普通维护账号运行，不要给脚本加 sudo。'
cd -- "$(dirname -- "$0")/.."
[[ $(pwd -P) == "$app" ]] || die "请按 README 将仓库安装到 $app。"
systemctl show --property=Version --value >/dev/null || die '请确认系统已启动 systemd。'
if [[ $action != status && $action != logs ]]; then
    exec 9<"$base"
    flock -n 9 || die '另一个服务管理操作尚未完成。'
fi

bot() {
    sudo -u "$account" -H env BOT_STATE_DIR="$state" XDG_CACHE_HOME="$cache" \
        PYTHONNOUSERSITE=1 "$python" -B "$app/bot.py" "$@"
}

install_unit() {
    sudo install -o root -g root -m 0644 "linux/$unit" "$installed"
    sudo systemctl daemon-reload
}

install_service() {
    [[ ! -e $installed && ! -L $installed ]] || die "已存在 $installed，请检查已有安装或使用 update。"
    [[ $(systemctl show "$unit" -p LoadState --value) == not-found ]] || die '已存在同名服务，请先检查。'
    for tool in python3.12 ffmpeg ffprobe git sudo systemd-analyze; do
        command -v "$tool" >/dev/null || die "缺少 $tool，请先安装系统依赖。"
    done
    if getent passwd "$account" >/dev/null; then
        [[ $(id -u "$account") != 0 && $(id -gn "$account") == "$account" &&
           $(getent passwd "$account" | cut -d: -f6-7) == "$state:/usr/sbin/nologin" ]] ||
            die '已有同名账号，身份或主目录不匹配。'
    else
        for dir in "$state" "$cache"; do
            [[ ! -e $dir && ! -L $dir ]] || die "已有 $dir，请先核对归属。"
        done
        sudo useradd --system --user-group --no-create-home --home-dir "$state" \
            --shell /usr/sbin/nologin "$account"
    fi
    for dir in "$state" "$cache"; do
        if [[ -e $dir || -L $dir ]]; then
            [[ -d $dir && ! -L $dir && $(stat -c '%u:%a' "$dir") == "$(id -u "$account"):700" ]] ||
                die "请检查 $dir 的归属和权限。"
        else
            sudo install -d -m 0700 -o "$account" -g "$account" "$dir"
        fi
    done
    python3.12 -m venv "$base/runtime"
    "$python" -m pip install --only-binary=:all: --no-binary=signerpy -r requirements.txt
    "$python" -m pip check
    "$python" -B -m unittest -q
    bot --status
    systemd-analyze verify "linux/$unit"
    install_unit
    echo '已安装。请先运行 ./linux/service.sh login 绑定，再运行 ./linux/service.sh start。'
}

update_service() {
    local old new current changes
    [[ -d .git && $(git branch --show-current) == main && -O $base ]] ||
        die '请用安装账号从 main 分支更新。'
    changes=$(git status --porcelain)
    [[ -z $changes ]] || die '工作区有本地改动，请先处理。'
    old=$(git rev-parse HEAD)
    git fetch origin main
    new=$(git rev-parse FETCH_HEAD)
    if [[ $old == "$new" ]]; then
        echo '已是最新版本，跳过重启。'
        return
    fi
    git merge-base --is-ancestor "$old" "$new" || die '本地分支无法快进，已取消。'
    if [[ ! -f $installed || -L $installed ]] || ! cmp -s "linux/$unit" "$installed"; then
        die '系统服务文件缺失或有本地修改，请先核对。'
    fi
    echo "更新前提交 $old"
    stage=$(mktemp -d "$base/.check.XXXXXXXX")
    trap 'rm -rf -- "$stage"' EXIT
    git archive "$new" | tar -x -C "$stage"
    [[ -f $stage/bot.py && -f $stage/requirements.txt && -x $stage/linux/service.sh ]] ||
        die '候选版本缺少程序文件，请检查版本和安装方式。'
    systemd-analyze verify "$stage/linux/$unit"
    local candidate=$python
    if ! cmp -s requirements.txt "$stage/requirements.txt"; then
        python3.12 -m venv "$stage/venv"
        candidate=$stage/venv/bin/python
        "$candidate" -m pip wheel --wheel-dir "$stage/wheels" --only-binary=:all: \
            --no-binary=signerpy -r "$stage/requirements.txt"
        "$candidate" -m pip install --no-index --find-links "$stage/wheels" -r "$stage/requirements.txt"
    fi
    (cd "$stage" && "$candidate" -m pip check && "$candidate" -B -m unittest -q)
    changes=$(git status --porcelain)
    [[ -z $changes && $(git rev-parse HEAD) == "$old" ]] || die '检查期间工作区发生变化，已取消。'
    current=$(systemctl show "$unit" -p ActiveState --value)
    case "$current" in
        active) sudo systemctl stop "$unit" ;;
        inactive|failed) ;;
        *) die "服务状态为 $current，请稍后重试。" ;;
    esac
    git merge --ff-only "$new"
    if [[ -d $stage/wheels ]]; then
        "$python" -m pip install --no-index --find-links "$stage/wheels" -r requirements.txt
        "$python" -m pip check
        "$python" -B -m unittest -q
    fi
    if ! cmp -s "linux/$unit" "$installed"; then
        install_unit
    fi
    if [[ $current == active ]]; then
        sudo systemctl start "$unit"
        systemctl is-active "$unit"
        echo '请查看本次启动的 LISTEN 和 POLL_OK，并在微信中发送「帮助」。'
    else
        echo '更新完成，服务保持停止。'
    fi
}

case "$action" in
    install) install_service ;;
    update) update_service ;;
    login)
        [[ $(systemctl show "$unit" -p ActiveState --value) =~ ^(inactive|failed)$ ]] ||
            die '请先停止服务再绑定。'
        bot --login
        bot --status
        ;;
    start|restart)
        sudo -u "$account" test -s "$state/credentials.json" || die '请先运行 ./linux/service.sh login。'
        if [[ $action == start ]]; then
            sudo systemctl enable --now "$unit"
        else
            sudo systemctl restart "$unit"
        fi
        systemctl is-active "$unit"
        ;;
    stop) sudo systemctl disable --now "$unit" ;;
    status)
        systemctl show "$unit" -p UnitFileState -p ActiveState -p SubState -p MainPID -p Result
        bot --status
        ;;
    logs) sudo journalctl -b -u "$unit" -n 40 --no-pager ;;
esac
