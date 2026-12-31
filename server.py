#!/usr/bin/env python3
import base64
import hmac
import http.client
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from hidmanager import HidManager
from imageman import ImageMaker
from msd import DriveManager, MsdError
from netmon import NetMonitor
from provisioner import Provisioner
from sysmon import SysMonitor
from usbswitch import UsbSwitch

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "config.json")

with open(CONFIG_PATH, encoding="utf-8") as _f:
    CONFIG = json.load(_f)

VERSION = "2026-12-07.12"

PASSWORD = str(CONFIG.get("password") or "")
USERNAME_HINT = "admin"
MGR = DriveManager(
    image=CONFIG.get("image", "/var/lib/kvmd/msd/flash.img"),
    mountpoint=CONFIG.get("mountpoint", "/run/pikvm-fileman/mnt"),
    index=int(CONFIG.get("index", 0)),
    idle_seconds=int(CONFIG.get("idle_detach_seconds", 900)),
    target_rw=str(CONFIG.get("target_rw", "rw")).lower(),
)
USW = UsbSwitch(
    index=int(CONFIG.get("index", 0)),
    init_delay=float(CONFIG.get("usb_init_delay", 3.0)),
)
IMAGES = ImageMaker(CONFIG.get("image_dir", "/var/lib/kvmd/msd"))
NET = NetMonitor()
SYSMON = SysMonitor()
PROVISIONER = Provisioner(
    script=os.path.join(HERE, "pikvm-provision.sh"),
    msd=CONFIG.get("image_dir", "/var/lib/kvmd/msd"),
)
CONFIG_LOCK = threading.Lock()


def _root_is_rw():
    try:
        with open("/proc/mounts", encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 4 and parts[1] == "/":
                    return "rw" in parts[3].split(",")
    except OSError:
        pass
    return True


def _remount_root(mode):
    tool = shutil.which(mode)
    if tool:
        subprocess.run([tool], capture_output=True)


def save_config(updates):
    with CONFIG_LOCK:
        was_rw = _root_is_rw()
        if not was_rw:
            _remount_root("rw")
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                cfg = json.load(f)
            cfg.update(updates)
            tmp = CONFIG_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
            os.chmod(tmp, 0o600)
            os.replace(tmp, CONFIG_PATH)
        finally:
            if not was_rw:
                _remount_root("ro")
        return cfg


def save_password(new_password):
    global PASSWORD
    save_config({"password": new_password})
    PASSWORD = new_password


def log(*args):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *args, file=sys.stderr, flush=True)


USTREAMER_SOCKET = CONFIG.get("ustreamer_socket", "/run/kvmd/ustreamer.sock")
KVMD_SOCKET = CONFIG.get("kvmd_socket", "/run/kvmd/kvmd.sock")
HID = HidManager(KVMD_SOCKET, user=CONFIG.get("hid_user", "kvmd-localhid"))


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout=10):
        super().__init__("localhost", timeout=timeout)
        self._unix_path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._unix_path)
        self.sock = sock


class Handler(BaseHTTPRequestHandler):
    server_version = "pikvm-fileman/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        log(self.address_string(), fmt % args)

    def _authorized(self):
        if not PASSWORD:
            return True
        hdr = self.headers.get("Authorization", "")
        if not hdr.startswith("Basic "):
            return False
        try:
            raw = base64.b64decode(hdr[6:]).decode("utf-8", "replace")
            _, _, pwd = raw.partition(":")
            return hmac.compare_digest(pwd, PASSWORD)
        except Exception:
            return False

    def _deny(self):
        body = json.dumps({"error": "需要认证"}, ensure_ascii=False).encode()
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="pikvm-fileman"')
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _query(self):
        return urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, msg, code=400):
        self._json({"error": str(msg)}, code)

    def _status(self):
        st = MGR.status()
        if MGR.mounted:
            du = shutil.disk_usage(MGR.mnt)
            st["total"] = du.total
            st["free"] = du.free
        st["usb"] = USW.status()
        st["hid"] = HID.status()
        st["target_rw"] = MGR.target_rw
        st["version"] = VERSION
        st["username"] = USERNAME_HINT
        return st

    def do_GET(self):
        if not self._authorized():
            return self._deny()
        path = urllib.parse.urlparse(self.path).path
        q = self._query()
        try:
            if path in ("/", "/index.html"):
                return self._serve_ui()
            if path == "/api/status":
                return self._json(self._status())
            if path == "/api/images":
                return self._json(IMAGES.list())
            if path == "/api/net":
                return self._json(NET.snapshot())
            if path == "/api/sys":
                return self._json(SYSMON.snapshot())
            if path == "/api/provision/status":
                st = PROVISIONER.status()
                st["editing"] = bool(st.get("editing")) or MGR.mounted
                return self._json(st)
            if path == "/api/screen/info":
                return self._screen_info()
            if path == "/api/screen/snapshot":
                return self._screen_snapshot()
            if path == "/api/screen/stream":
                return self._screen_stream()
            if path == "/api/ls":
                return self._json(MGR.list_dir(q.get("path", [""])[0]))
            if path == "/api/get":
                return self._download(q.get("path", [""])[0])
            self._error("Not found", 404)
        except MsdError as e:
            self._error(e)
        except Exception as e:
            log("GET", path, "error:", repr(e))
            self._error("服务器错误: " + str(e), 500)

    def do_POST(self):
        if not self._authorized():
            return self._deny()
        path = urllib.parse.urlparse(self.path).path
        q = self._query()
        try:
            if path == "/api/password":
                return self._change_password()
            if path == "/api/input":
                return self._input_event()
            if path == "/api/provision/expand":
                if MGR.mounted:
                    raise MsdError("正在编辑 U 盘，请先点“完成并重新连接”")
                with MGR.lock:
                    if MGR.mounted:
                        raise MsdError("正在编辑 U 盘，请先点“完成并重新连接”")
                    return self._json(PROVISIONER.expand())
            if path == "/api/provision/identity":
                return self._json(PROVISIONER.identity())
            if path == "/api/image/create":
                data = self._read_json()
                with MGR.lock:
                    result = IMAGES.create(data.get("name"), data.get("size_mb"))
                    try:
                        save_config({"image": result["path"]})
                        MGR.image = result["path"]
                        result["selected"] = True
                    except Exception as e:
                        result["selected"] = False
                        result["warning"] = f"镜像已创建，但设为当前镜像失败: {e}"
                    return self._json(result)
            if path == "/api/attach":
                usb = USW.status()
                if usb.get("available") and usb.get("on") is False:
                    raise MsdError("主 USB 已关闭，请先点“打开主 USB”")
                MGR.attach()
                return self._json(self._status())
            if path == "/api/detach":
                MGR.detach()
                return self._json(self._status())
            if path == "/api/usb/off":
                if MGR.mounted:
                    raise MsdError("正在编辑 U 盘，请先点“完成并重新连接”")
                USW.off()
                return self._json(self._status())
            if path == "/api/usb/on":
                USW.on()
                return self._json(self._status())
            if path == "/api/mkdir":
                name = q.get("name", [""])[0]
                MGR.mkdir(q.get("path", [""])[0], name)
                return self._json({"ok": True})
            self._error("Not found", 404)
        except MsdError as e:
            self._error(e)
        except Exception as e:
            log("POST", path, "error:", repr(e))
            self._error("服务器错误: " + str(e), 500)

    def do_PUT(self):
        if not self._authorized():
            return self._deny()
        path = urllib.parse.urlparse(self.path).path
        q = self._query()
        try:
            if path != "/api/put":
                return self._error("Not found", 404)
            return self._upload(q)
        except MsdError as e:
            self.close_connection = True
            self._error(e)
        except Exception as e:
            log("PUT", path, "error:", repr(e))
            self.close_connection = True
            self._error("服务器错误: " + str(e), 500)

    def do_DELETE(self):
        if not self._authorized():
            return self._deny()
        path = urllib.parse.urlparse(self.path).path
        q = self._query()
        try:
            if path != "/api/del":
                return self._error("Not found", 404)
            MGR.delete(q.get("path", [""])[0])
            return self._json({"ok": True})
        except MsdError as e:
            self._error(e)
        except Exception as e:
            log("DELETE", path, "error:", repr(e))
            self._error("服务器错误: " + str(e), 500)

    def _read_json(self, limit=4096):
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            raise MsdError("请求格式错误")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise MsdError("请求长度无效")
        if length <= 0 or length > limit:
            raise MsdError("请求无效")
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            raise MsdError("请求内容不是合法 JSON")
        if not isinstance(data, dict):
            raise MsdError("请求内容无效")
        return data

    def _change_password(self):
        new = str(self._read_json().get("password") or "")
        if len(new) < 6:
            raise MsdError("密码至少 6 位")
        if hmac.compare_digest(new, PASSWORD):
            raise MsdError("新密码与当前密码相同")
        save_password(new)
        self._json({"ok": True})

    def _input_event(self):
        data = self._read_json()
        kind = data.get("type")
        if kind == "key":
            key = str(data.get("key") or "")
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]{0,31}", key):
                raise MsdError("按键名称无效")
            HID.send("/hid/events/send_key", {
                "key": key,
                "state": "true" if data.get("state") else "false",
            })
        elif kind == "move":
            try:
                x = int(data.get("to_x"))
                y = int(data.get("to_y"))
            except (TypeError, ValueError):
                raise MsdError("鼠标坐标无效")
            if not (-32768 <= x <= 32767 and -32768 <= y <= 32767):
                raise MsdError("鼠标坐标超出范围")
            HID.send("/hid/events/send_mouse_move", {"to_x": x, "to_y": y})
        elif kind == "button":
            button = str(data.get("button") or "")
            if button not in ("left", "right", "middle", "up", "down"):
                raise MsdError("鼠标按键无效")
            HID.send("/hid/events/send_mouse_button", {
                "button": button,
                "state": "true" if data.get("state") else "false",
            })
        elif kind == "wheel":
            try:
                dx = int(data.get("delta_x") or 0)
                dy = int(data.get("delta_y") or 0)
            except (TypeError, ValueError):
                raise MsdError("滚轮参数无效")
            HID.send("/hid/events/send_mouse_wheel", {
                "delta_x": max(-127, min(127, dx)),
                "delta_y": max(-127, min(127, dy)),
            })
        else:
            raise MsdError("不支持的输入类型")
        self._json({"ok": True})

    def _ustreamer_open(self, path, timeout):
        conn = _UnixHTTPConnection(USTREAMER_SOCKET, timeout=timeout)
        try:
            conn.request("GET", path)
            resp = conn.getresponse()
        except Exception:
            conn.close()
            raise
        if resp.status != 200:
            conn.close()
            raise MsdError(f"取画面失败（ustreamer HTTP {resp.status}）")
        return conn, resp

    def _screen_info(self):
        try:
            conn, resp = self._ustreamer_open("/state", 5)
        except (OSError, http.client.HTTPException) as e:
            raise MsdError(f"画面不可用：{e}")
        try:
            data = json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            raise MsdError(f"画面状态解析失败：{e}")
        finally:
            conn.close()
        self._json(data.get("result", data))

    def _screen_snapshot(self):
        try:
            conn, resp = self._ustreamer_open("/snapshot", 10)
        except (OSError, http.client.HTTPException) as e:
            raise MsdError(f"画面不可用：{e}")
        try:
            body = resp.read()
            ctype = resp.getheader("Content-Type") or "image/jpeg"
            online = resp.getheader("X-UStreamer-Online") or "false"
        finally:
            conn.close()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-UStreamer-Online", online)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _screen_stream(self):
        try:
            conn, resp = self._ustreamer_open("/stream?extra_headers=1", 60)
        except (OSError, http.client.HTTPException) as e:
            raise MsdError(f"画面不可用：{e}")
        ctype = resp.getheader("Content-Type") or "multipart/x-mixed-replace"
        try:
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            while True:
                try:
                    chunk = resp.read(65536)
                except (socket.timeout, TimeoutError):
                    break
                if not chunk:
                    break
                self.wfile.write(("%X\r\n" % len(chunk)).encode() + chunk + b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as e:
            log("screen stream error:", repr(e))
            self.close_connection = True
        finally:
            conn.close()

    def _serve_ui(self):
        with open(os.path.join(HERE, "ui.html"), "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _download(self, rel):
        with MGR.lock:
            MGR.require_mounted()
            target = MGR.resolve(rel)
            if not os.path.isfile(target):
                raise MsdError("文件不存在")
            size = os.path.getsize(target)
            name = os.path.basename(target)
            quoted = urllib.parse.quote(name)
            ascii_name = name.encode("ascii", "replace").decode().replace('"', "")
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-store")
            self.send_header(
                "Content-Disposition",
                f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quoted}",
            )
            self.end_headers()
            with open(target, "rb") as f:
                while True:
                    chunk = f.read(256 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            MGR.touch()

    def _upload(self, q):
        length = self.headers.get("Content-Length")
        if not length:
            raise MsdError("需要 Content-Length（不支持分块上传）")
        length = int(length)
        d = q.get("path", [""])[0]
        name = MGR._check_name(q.get("name", [""])[0])
        with MGR.lock:
            MGR.require_mounted()
            MGR.check_upload_size(length)
            dest = MGR.resolve(os.path.join(d, name))
            tmp = dest + ".fileman-part"
            try:
                with open(tmp, "wb") as f:
                    remaining = length
                    while remaining > 0:
                        chunk = self.rfile.read(min(1024 * 1024, remaining))
                        if not chunk:
                            raise MsdError("上传中断")
                        f.write(chunk)
                        remaining -= len(chunk)
                os.replace(tmp, dest)
            except Exception:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            MGR.touch()
            self._json({"ok": True, "name": name, "size": length})


def _graceful(signum, frame):
    raise KeyboardInterrupt


def main():
    signal.signal(signal.SIGTERM, _graceful)
    had_session = MGR.recover()
    if had_session:
        log("检测到上次未正常结束的编辑会话，已恢复并重新连接 U 盘")
    try:
        HID.start()
    except Exception as e:
        log("HID 代理启动失败:", e)
    MGR.start_watchdog()
    bind = CONFIG.get("bind", "0.0.0.0")
    port = int(CONFIG.get("port", 8081))
    if not PASSWORD:
        log("警告: 未设置密码，任何人可访问")
    httpd = ThreadingHTTPServer((bind, port), Handler)
    log(f"pikvm-fileman 已启动: http://{bind}:{port}/")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            HID.stop()
        except Exception:
            pass
        try:
            MGR.detach()
        except Exception:
            pass
        httpd.server_close()


if __name__ == "__main__":
    main()