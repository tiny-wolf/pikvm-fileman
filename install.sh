#!/bin/bash
# 在 PiKVM 上以 root 执行：
#   首次安装: bash /root/pikvm-fileman/install.sh
#   更新:     bash /root/pikvm-fileman/install.sh --update
set -e

DIR="$(cd "$(dirname "$0")" && pwd)"
UNIT=/etc/systemd/system/pikvm-fileman.service
BACKUP=/root/pikvm-fileman.bak
UNIT_BAK=/root/pikvm-fileman.bak.service
MODE=install

if [ "$(id -u)" != "0" ]; then
    echo "请用 root 运行"; exit 1
fi

if [ "$1" = "--uninstall" ]; then
    systemctl disable --now pikvm-fileman 2>/dev/null || true
    rm -f "$UNIT"
    systemctl daemon-reload
    echo "已卸载服务（$DIR 下的文件保留）"
    exit 0
fi

if [ "$1" = "--update" ]; then
    MODE=update
fi

command -v python3 >/dev/null || { echo "缺少 python3"; exit 1; }
command -v kvmd-otgmsd >/dev/null || echo "警告: 未找到 kvmd-otgmsd，确认这是 PiKVM"

rw

cleanup() {
    rc=$?
    if [ "$rc" != "0" ] && [ -f "$UNIT_BAK" ]; then
        cp -f "$UNIT_BAK" "$UNIT"
        systemctl daemon-reload 2>/dev/null || true
    fi
    if [ "$rc" != "0" ] && [ -d "$BACKUP" ]; then
        echo "更新失败（退出码 $rc），正在回滚到 $BACKUP ..."
        cp -a "$BACKUP/." "$DIR/"
        systemctl restart pikvm-fileman 2>/dev/null || true
    fi
    sync
    ro
}
trap cleanup EXIT

if [ "$MODE" = "update" ]; then
    if [ ! -d "$BACKUP" ]; then
        echo "提示: 没有上一版本备份，本次失败将无法自动回滚"
    fi
else
    rm -rf "$BACKUP"
fi

python3 -m py_compile "$DIR/server.py" "$DIR/msd.py" "$DIR/usbswitch.py" "$DIR/imageman.py" "$DIR/netmon.py" "$DIR/sysmon.py" "$DIR/provisioner.py" "$DIR/hidmanager.py" "$DIR/hidproxy.py"

if [ ! -f "$DIR/config.json" ]; then
    PASS="$(python3 -c 'import secrets; print(secrets.token_urlsafe(12))')"
    cat > "$DIR/config.json" <<EOF
{
  "password": "$PASS",
  "image": "/var/lib/kvmd/msd/flash.img",
  "image_dir": "/var/lib/kvmd/msd",
  "mountpoint": "/run/pikvm-fileman/mnt",
  "index": 0,
  "target_rw": "rw",
  "usb_init_delay": 3.0,
  "ustreamer_socket": "/run/kvmd/ustreamer.sock",
  "kvmd_socket": "/run/kvmd/kvmd.sock",
  "port": 8081,
  "bind": "0.0.0.0",
  "idle_detach_seconds": 900
}
EOF
    chmod 600 "$DIR/config.json"
fi
chmod 755 "$DIR/install.sh"
chmod 644 "$DIR/server.py" "$DIR/msd.py" "$DIR/usbswitch.py" "$DIR/imageman.py" "$DIR/netmon.py" "$DIR/sysmon.py" "$DIR/provisioner.py" "$DIR/hidmanager.py" "$DIR/hidproxy.py" "$DIR/ui.html"
if [ -f "$DIR/pikvm-provision.sh" ]; then
    chmod 755 "$DIR/pikvm-provision.sh"
fi

if [ -f "$UNIT" ]; then
    cp -f "$UNIT" "$UNIT_BAK"
fi

cat > "$UNIT" <<EOF
[Unit]
Description=PiKVM virtual drive file manager
After=kvmd.service network-online.target
Wants=kvmd.service

[Service]
Type=simple
User=root
WorkingDirectory=$DIR
Environment=PYTHONDONTWRITEBYTECODE=1
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 $DIR/server.py
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable pikvm-fileman >/dev/null 2>&1 || true
systemctl restart pikvm-fileman

for i in $(seq 1 15); do
    if systemctl is-active --quiet pikvm-fileman; then break; fi
    sleep 1
done

if ! DIR="$DIR" python3 - <<'PY'
import json, os, sys, time, urllib.request, urllib.error
cfg = json.load(open(os.path.join(os.environ["DIR"], "config.json"), encoding="utf-8"))
port = cfg.get("port", 8081)
bind = cfg.get("bind", "0.0.0.0")
host = "127.0.0.1" if bind in ("0.0.0.0", "::", "") else bind
url = "http://%s:%s/" % (host, port)
for _ in range(15):
    try:
        urllib.request.urlopen(url, timeout=2)
        sys.exit(0)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            sys.exit(0)
    except Exception:
        pass
    time.sleep(1)
sys.exit(1)
PY
then
    echo "健康检查失败，最近日志："
    journalctl -u pikvm-fileman -n 30 --no-pager || true
    exit 1
fi

rm -rf "$BACKUP"
cp -a "$DIR" "$BACKUP"
rm -f "$BACKUP/config.json"
rm -rf "$BACKUP/__pycache__"
chmod 700 "$BACKUP"
cp -f "$UNIT" "$UNIT_BAK" 2>/dev/null || true

VER="$(grep -m1 '^VERSION = ' "$DIR/server.py" | sed 's/.*"\(.*\)"/\1/' || true)"
PORT="$(python3 -c 'import json;print(json.load(open("'"$DIR"'/config.json")).get("port",8081))')"
PASS="$(python3 -c 'import json;print(json.load(open("'"$DIR"'/config.json"))["password"])')"
IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
echo
echo "==== 完成（$MODE） ===="
echo "版本:   ${VER:-unknown}"
echo "地址:   http://${IP:-<pikvm-ip>}:$PORT/"
echo "用户:   admin"
echo "密码:   $PASS"
echo "日志:   journalctl -u pikvm-fileman -f"
echo "扩容/身份预检: bash $DIR/pikvm-provision.sh --check"
echo "备份:   $BACKUP（不含 config.json）"
echo "卸载:   bash $DIR/install.sh --uninstall"