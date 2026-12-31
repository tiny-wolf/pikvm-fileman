import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

MSD_TOOL = shutil.which("kvmd-otgmsd") or "/usr/bin/kvmd-otgmsd"
REMOUNT_TOOL = shutil.which("kvmd-helper-otgmsd-remount") or "/usr/bin/kvmd-helper-otgmsd-remount"
STATE_DIR = "/run/pikvm-fileman"
SESSION_FILE = os.path.join(STATE_DIR, "session.json")


class MsdError(Exception):
    pass


def _log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), "msd:", msg, file=sys.stderr, flush=True)


def _fmt_timings(timings):
    return " ".join(f"{k}={v:.2f}s" for k, v in timings.items())


def _run(args, check=True, timeout=30, input=None):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, input=input)
    except FileNotFoundError:
        raise MsdError(f"找不到命令: {args[0]}")
    except subprocess.TimeoutExpired:
        raise MsdError(f"命令超时: {' '.join(args)}")
    if check and p.returncode != 0:
        detail = (p.stderr or p.stdout or "").strip()
        raise MsdError(f"{' '.join(args)} 失败: {detail or '未知错误'}")
    return p


class DriveManager:
    def __init__(self, image, mountpoint, index=0, idle_seconds=900, target_rw="rw"):
        self.image = image
        self.mnt = mountpoint
        self.index = index
        self.idle_seconds = idle_seconds
        self.target_rw = target_rw if target_rw in ("rw", "ro", "keep") else "rw"
        self.lock = threading.RLock()
        self.loop = None
        self.mounted = False
        self.saved = None
        self.last_activity = time.time()

    def touch(self):
        self.last_activity = time.time()

    def state(self):
        p = _run([MSD_TOOL, "-i", str(self.index)], check=False)
        out = p.stdout or ""
        image = None
        m = re.search(r"Image file:\s*(\S.*)", out)
        if m:
            image = m.group(1).strip()
            if image in ("", "<none>", "none"):
                image = None
        cdrom = None
        m = re.search(r"CD/DVD flag:\s*(yes|no)", out)
        if m:
            cdrom = m.group(1) == "yes"
        rw = None
        m = re.search(r"RW flag:\s*(yes|no)", out)
        if m:
            rw = m.group(1) == "yes"
        return {"image": image, "cdrom": cdrom, "rw": rw, "raw": out, "rc": p.returncode}

    def status(self):
        with self.lock:
            try:
                st = self.state()
            except MsdError:
                st = {"image": None, "cdrom": None, "rw": None}
            return {
                "mounted": self.mounted,
                "loop": self.loop,
                "image": self.saved["image"] if self.saved else (st["image"] or self.image),
                "cdrom": st["cdrom"],
                "rw": st["rw"],
                "session_started": self.session_started_ts(),
            }

    def session_started_ts(self):
        if not self.mounted:
            return None
        try:
            return int(self.last_activity * 1000)
        except Exception:
            return None

    def _save_session(self):
        os.makedirs(STATE_DIR, exist_ok=True)
        tmp = SESSION_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"saved": self.saved, "loop": self.loop}, f)
        os.replace(tmp, SESSION_FILE)

    def _clear_session(self):
        try:
            os.unlink(SESSION_FILE)
        except FileNotFoundError:
            pass

    def _target_rw(self):
        if self.target_rw == "rw":
            return 1
        if self.target_rw == "ro":
            return 0
        saved = self.saved or {}
        return 0 if saved.get("rw") is False else 1

    def _reconnect(self, verify=False):
        saved = self.saved or {}
        image = saved.get("image") or self.image
        cdrom = 1 if saved.get("cdrom") else 0
        rw = self._target_rw()
        if rw == 1:
            _run([REMOUNT_TOOL, "rw"], check=False)
        _run([
            MSD_TOOL, "-i", str(self.index),
            f"--set-image={image}",
            f"--set-cdrom={cdrom}",
            f"--set-rw={rw}",
        ], check=False)
        if not verify or rw != 1:
            return
        time.sleep(0.3)
        st = self.state()
        if st.get("rw") is False:
            _log("reconnect: RW flag is still no, retrying")
            _run([REMOUNT_TOOL, "rw"], check=False)
            _run([
                MSD_TOOL, "-i", str(self.index),
                f"--set-image={image}",
                f"--set-cdrom={cdrom}",
                "--set-rw=1",
            ], check=False)
            time.sleep(0.3)
            st = self.state()
        if st.get("rw") is False:
            _log("WARNING: target drive remains read-only (RW flag=no)")
        else:
            _log("reconnect: target drive is writable")

    def _detach_stale_loops(self):
        p = _run(["losetup", "-j", self.image], check=False)
        for line in (p.stdout or "").splitlines():
            dev = line.split(":", 1)[0].strip()
            if dev:
                _run(["losetup", "-d", dev], check=False)

    def _cleanup_loop(self):
        if self.loop:
            _run(["losetup", "-d", self.loop], check=False)
            self.loop = None

    def _mount_any(self):
        for dev in (f"{self.loop}p1", self.loop):
            for opts in ("rw,iocharset=utf8", "rw"):
                p = _run(["mount", "-o", opts, dev, self.mnt], check=False)
                if p.returncode == 0:
                    if opts == "rw":
                        _log(f"mount {dev}: iocharset=utf8 unavailable, Chinese filenames may be garbled")
                    return dev
        return None

    def recover(self):
        with self.lock:
            for step in (
                lambda: _run(["umount", "-l", self.mnt], check=False) if os.path.ismount(self.mnt) else None,
                self._detach_stale_loops,
                lambda: _run([REMOUNT_TOOL, "ro"], check=False),
            ):
                try:
                    step()
                except Exception:
                    pass
            had_session = os.path.exists(SESSION_FILE)
            if had_session:
                try:
                    with open(SESSION_FILE, encoding="utf-8") as f:
                        data = json.load(f)
                    self.saved = data.get("saved")
                    self._reconnect()
                except Exception:
                    pass
                self._clear_session()
            self.mounted = False
            self.loop = None
            return had_session

    def _resolve_image(self, st):
        if self.image and os.path.isfile(self.image):
            return self.image
        connected = st.get("image")
        if connected and os.path.isfile(connected):
            return connected
        directory = os.path.dirname(self.image) if self.image else ""
        try:
            candidates = [
                os.path.join(directory, name)
                for name in sorted(os.listdir(directory))
                if name.lower().endswith((".img", ".iso"))
                and os.path.isfile(os.path.join(directory, name))
            ]
        except OSError:
            candidates = []
        if len(candidates) == 1:
            return candidates[0]
        if not candidates:
            raise MsdError(f"找不到镜像文件: {self.image or '未配置'}")
        names = "\n".join("  " + os.path.basename(c) for c in candidates)
        raise MsdError("配置的镜像不存在，目录里有多张镜像，请先选择/连接其中一张:\n" + names)

    def attach(self):
        with self.lock:
            if self.mounted:
                self.touch()
                return self.saved
            started = time.monotonic()
            timings = {}
            t = time.monotonic()
            st = self.state()
            timings["state"] = time.monotonic() - t
            if st["rc"] != 0:
                raise MsdError((st["raw"] or "无法读取 KVMD MSD 状态").strip())
            if st["cdrom"]:
                raise MsdError("当前镜像以光驱(CD-ROM)模式连接，不能按文件编辑。请先在 Drive 菜单切换到 Flash 并重新连接。")
            image = self._resolve_image(st)
            if image != self.image:
                _log(f"attach: using image {image}")
                self.image = image
            self.saved = {
                "image": image,
                "cdrom": bool(st["cdrom"]) if st["cdrom"] is not None else False,
                "rw": bool(st["rw"]) if st["rw"] is not None else True,
            }
            t = time.monotonic()
            self._detach_stale_loops()
            timings["stale_loops"] = time.monotonic() - t
            t = time.monotonic()
            _run([MSD_TOOL, "-i", str(self.index), "--unlock", "--eject"], check=False)
            timings["eject"] = time.monotonic() - t
            time.sleep(0.3)
            timings["gap"] = 0.3
            try:
                t = time.monotonic()
                _run([REMOUNT_TOOL, "rw"])
                timings["remount_rw"] = time.monotonic() - t
                t = time.monotonic()
                p = _run(["losetup", "--find", "--show", "--partscan", image])
                self.loop = p.stdout.strip()
                timings["losetup"] = time.monotonic() - t
                os.makedirs(self.mnt, exist_ok=True)
                t = time.monotonic()
                dev = self._mount_any()
                timings["mount"] = time.monotonic() - t
                if not dev:
                    raise MsdError("挂载失败：镜像没有分区表或文件系统不受支持（需要 FAT32/exFAT/ext4）")
                self.mounted = True
                self.touch()
                self._save_session()
                _log(f"attach ok total={time.monotonic() - started:.2f}s {_fmt_timings(timings)}")
                return self.saved
            except Exception:
                _log(f"attach failed total={time.monotonic() - started:.2f}s {_fmt_timings(timings)}")
                if os.path.ismount(self.mnt):
                    _run(["umount", "-l", self.mnt], check=False)
                self._cleanup_loop()
                _run([REMOUNT_TOOL, "ro"], check=False)
                self.saved = self.saved or {}
                self._reconnect()
                self._clear_session()
                raise

    def detach(self):
        with self.lock:
            if not self.mounted and not self.loop:
                return False
            started = time.monotonic()
            timings = {}
            t = time.monotonic()
            os.sync()
            timings["sync"] = time.monotonic() - t
            if os.path.ismount(self.mnt):
                t = time.monotonic()
                p = _run(["umount", self.mnt], check=False)
                if p.returncode != 0:
                    _run(["umount", "-l", self.mnt], check=False)
                timings["umount"] = time.monotonic() - t
            self.mounted = False
            t = time.monotonic()
            self._cleanup_loop()
            timings["loop_detach"] = time.monotonic() - t
            t = time.monotonic()
            if self._target_rw() == 0:
                _run([REMOUNT_TOOL, "ro"], check=False)
            timings["remount_ro"] = time.monotonic() - t
            t = time.monotonic()
            self._reconnect(verify=True)
            timings["reconnect"] = time.monotonic() - t
            self._clear_session()
            _log(f"detach ok total={time.monotonic() - started:.2f}s {_fmt_timings(timings)}")
            return True

    def require_mounted(self):
        if not self.mounted:
            raise MsdError("U 盘未进入编辑模式，请先点“开始编辑”")

    def resolve(self, rel):
        rel = (rel or "").replace("\\", "/").lstrip("/")
        root = os.path.realpath(self.mnt)
        full = os.path.realpath(os.path.join(root, rel))
        if full != root and not full.startswith(root + os.sep):
            raise MsdError("非法路径")
        return full

    def list_dir(self, rel):
        with self.lock:
            self.require_mounted()
            path = self.resolve(rel)
            if not os.path.isdir(path):
                raise MsdError("目录不存在")
            items = []
            with os.scandir(path) as it:
                for e in it:
                    try:
                        st = e.stat(follow_symlinks=False)
                        items.append({
                            "name": e.name,
                            "dir": e.is_dir(follow_symlinks=False),
                            "size": None if e.is_dir(follow_symlinks=False) else st.st_size,
                            "mtime": int(st.st_mtime),
                        })
                    except OSError:
                        continue
            items.sort(key=lambda x: (not x["dir"], x["name"].lower()))
            du = shutil.disk_usage(self.mnt)
            self.touch()
            return {"path": (rel or "").strip("/"), "items": items,
                    "total": du.total, "free": du.free}

    def mkdir(self, rel, name):
        with self.lock:
            self.require_mounted()
            name = self._check_name(name)
            target = self.resolve(os.path.join(rel or "", name))
            os.mkdir(target)
            self.touch()
            return name

    def delete(self, rel):
        with self.lock:
            self.require_mounted()
            target = self.resolve(rel)
            if target == os.path.realpath(self.mnt):
                raise MsdError("不能删除根目录")
            if os.path.isdir(target):
                os.rmdir(target)
            else:
                os.unlink(target)
            self.touch()

    def check_upload_size(self, size):
        if size is None or size < 0:
            raise MsdError("缺少 Content-Length")
        if size > 4294967295:
            raise MsdError("单个文件超过 FAT32 的 4GB 上限")
        du = shutil.disk_usage(self.mnt)
        if size > du.free:
            raise MsdError(f"空间不足：剩余 {du.free} 字节")

    @staticmethod
    def _check_name(name):
        name = (name or "").strip()
        if not name or name in (".", "..") or "/" in name or "\\" in name:
            raise MsdError("文件名不合法")
        return name

    def start_watchdog(self):
        if self.idle_seconds <= 0:
            return

        def loop():
            while True:
                time.sleep(30)
                try:
                    if self.mounted and time.time() - self.last_activity > self.idle_seconds:
                        self.detach()
                except Exception:
                    pass

        threading.Thread(target=loop, daemon=True).start()