import json
import os
import re
import threading
import time

from msd import MSD_TOOL, STATE_DIR, MsdError, _log, _run

USB_OFF_FILE = os.path.join(STATE_DIR, "usb_off.json")
GADGET_DIR = "/sys/kernel/config/usb_gadget/kvmd"
UDC_FILE = os.path.join(GADGET_DIR, "UDC")
PROFILE_DIR = os.path.join(GADGET_DIR, "configs", "c.1")
FUNCTIONS_DIR = os.path.join(GADGET_DIR, "functions")
UDC_CLASS = "/sys/class/udc"


def _short(e):
    text = str(e).strip()
    return text.splitlines()[-1][:300] if text else "未知错误"


class UsbSwitch:
    def __init__(self, index=0, init_delay=3.0):
        self.index = index
        self.init_delay = init_delay
        self.lock = threading.RLock()

    def _read_udc(self):
        try:
            with open(UDC_FILE, encoding="utf-8") as f:
                return f.read().strip()
        except FileNotFoundError:
            raise MsdError("找不到 USB gadget（确认这是 PiKVM 且 OTG 已启用）")

    def _write_udc(self, value):
        try:
            with open(UDC_FILE, "w", encoding="utf-8") as f:
                f.write(value if value else "\n")
        except OSError as e:
            raise MsdError(f"写入 UDC 失败: {e}")

    def _find_udc_name(self):
        try:
            names = sorted(os.listdir(UDC_CLASS))
        except OSError:
            names = []
        if names:
            return names[0]
        raise MsdError("找不到可用的 UDC")

    def _profile_functions(self):
        try:
            return {
                n for n in os.listdir(PROFILE_DIR)
                if os.path.islink(os.path.join(PROFILE_DIR, n))
            }
        except OSError:
            return set()

    def _ensure_profile(self, devices):
        if not os.path.isdir(PROFILE_DIR) or not os.path.isdir(FUNCTIONS_DIR):
            raise MsdError("找不到 USB gadget 配置目录")
        for name in list(self._profile_functions()):
            path = os.path.join(PROFILE_DIR, name)
            src = os.path.join(FUNCTIONS_DIR, name)
            try:
                os.unlink(path)
                os.symlink(src, path)
            except (FileNotFoundError, FileExistsError):
                pass
        have = self._profile_functions()
        for name in devices or []:
            if name in have:
                continue
            src = os.path.join(FUNCTIONS_DIR, name)
            if os.path.isdir(src):
                try:
                    os.symlink(src, os.path.join(PROFILE_DIR, name))
                    have.add(name)
                except FileExistsError:
                    pass
        if not have:
            raise MsdError("USB 配置里没有可用功能，无法重新连接；请重启 PiKVM")
        return have

    def _msd_image(self):
        p = _run([MSD_TOOL, "-i", str(self.index)], check=False)
        m = re.search(r"Image file:\s*(\S.*)", p.stdout or "")
        if not m:
            return None
        image = m.group(1).strip()
        return image if image not in ("", "<none>", "none") else None

    def status(self):
        with self.lock:
            try:
                udc = self._read_udc()
            except MsdError as e:
                return {"available": False, "on": None, "udc": None, "error": _short(e)}
            on = bool(udc) and bool(self._profile_functions())
            return {"available": True, "on": on, "udc": udc or None}

    def _cleanup(self):
        try:
            os.unlink(USB_OFF_FILE)
        except OSError:
            pass

    def off(self):
        with self.lock:
            udc = self._read_udc()
            if not udc:
                return self.status()
            devices = sorted(self._profile_functions())
            os.makedirs(STATE_DIR, exist_ok=True)
            tmp = USB_OFF_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"udc": udc, "devices": devices}, f)
            os.replace(tmp, USB_OFF_FILE)
            last = None
            for i in range(3):
                try:
                    self._write_udc("")
                    break
                except MsdError as e:
                    last = e
                    _log(f"usb off attempt {i + 1} failed: {e}")
                    if i < 2:
                        time.sleep(1.0)
            else:
                raise MsdError(f"断开主 USB 失败：已重试 3 次。最后错误：{_short(last)}")
            time.sleep(0.3)
            if self._read_udc():
                raise MsdError("断开主 USB 失败：UDC 仍处于绑定状态")
            return self.status()

    def on(self):
        with self.lock:
            udc = self._read_udc()
            try:
                with open(USB_OFF_FILE, encoding="utf-8") as f:
                    saved = json.load(f)
            except FileNotFoundError:
                saved = {}
            if udc and self._profile_functions():
                self._cleanup()
                return self.status()
            if udc:
                self._write_udc("")
                time.sleep(0.3)
            name = saved.get("udc") or self._find_udc_name()
            devices = saved.get("devices") or []
            last = None
            for i in range(3):
                try:
                    self._ensure_profile(devices)
                    time.sleep(self.init_delay)
                    self._write_udc(name)
                    time.sleep(0.3)
                    if not self._read_udc():
                        raise MsdError("绑定后 UDC 仍为空")
                    break
                except MsdError as e:
                    last = e
                    _log(f"usb on attempt {i + 1} failed: {e}")
                    try:
                        self._write_udc("")
                    except MsdError:
                        pass
                    if i < 2:
                        time.sleep(1.0)
            else:
                raise MsdError(f"打开主 USB 失败：已重试 3 次。最后错误：{_short(last)}")
            msd = saved.get("msd") or {}
            if msd.get("image") and not self._msd_image():
                rw = 1 if msd.get("rw", True) else 0
                cdrom = 1 if msd.get("cdrom", False) else 0
                _run([
                    MSD_TOOL, "-i", str(self.index),
                    f"--set-image={msd['image']}",
                    f"--set-cdrom={cdrom}",
                    f"--set-rw={rw}",
                ], check=False)
                _log(f"usb on: restored msd {msd['image']} (cdrom={cdrom}, rw={rw})")
            self._cleanup()
            return self.status()