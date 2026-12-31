import os
import shutil
import threading
import time

from msd import REMOUNT_TOOL, MsdError, _log, _run

MIN_MB = 64
MAX_MB = 32768


def _msd_is_rw(path):
    try:
        with open("/proc/mounts", encoding="utf-8") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 4 and parts[1] == path:
                    return "rw" in parts[3].split(",")
    except OSError:
        pass
    return False


class ImageMaker:
    def __init__(self, directory):
        self.dir = directory
        self.lock = threading.Lock()

    def _validate(self, name, size_mb):
        if not isinstance(name, str):
            raise MsdError("文件名不合法")
        name = name.strip()
        if (not name or name != os.path.basename(name) or name.startswith(".")
                or len(name) > 64 or any(c in name for c in "/\\")
                or any(ord(c) < 32 for c in name)):
            raise MsdError("文件名不合法")
        if not name.lower().endswith(".img"):
            name += ".img"
        if isinstance(size_mb, bool) or not isinstance(size_mb, int):
            raise MsdError("大小必须是整数 MB")
        if size_mb < MIN_MB or size_mb > MAX_MB:
            raise MsdError(f"大小需在 {MIN_MB}～{MAX_MB} MB 之间")
        return name, size_mb

    def _wait_partition(self, part):
        for _ in range(30):
            if os.path.exists(part):
                return
            time.sleep(0.1)
        raise MsdError("分区设备未出现")

    def list(self):
        items = []
        try:
            with os.scandir(self.dir) as it:
                for e in it:
                    if e.is_file() and e.name.lower().endswith((".img", ".iso")):
                        st = e.stat()
                        items.append({"name": e.name, "size": st.st_size, "mtime": int(st.st_mtime)})
        except OSError as e:
            raise MsdError(f"读取镜像目录失败: {e}")
        items.sort(key=lambda x: x["name"].lower())
        du = shutil.disk_usage(self.dir)
        return {"items": items, "total": du.total, "free": du.free}

    def create(self, name, size_mb):
        name, size_mb = self._validate(name, size_mb)
        with self.lock:
            path = os.path.join(self.dir, name)
            if os.path.exists(path):
                raise MsdError(f"镜像 {name} 已存在")
            for tool in ("fallocate", "fdisk", "losetup", "mkfs.vfat"):
                if not shutil.which(tool):
                    raise MsdError(f"缺少命令: {tool}")
            need = size_mb * 1024 * 1024
            du = shutil.disk_usage(self.dir)
            if need + 16 * 1024 * 1024 > du.free:
                raise MsdError(f"空间不足：需要 {size_mb} MB，剩余 {du.free // (1024 * 1024)} MB")
            was_rw = _msd_is_rw(self.dir)
            toggled = False
            loop = None
            try:
                if not was_rw:
                    _run([REMOUNT_TOOL, "rw"])
                    toggled = True
                _log(f"image create: {path} size={size_mb}MB was_rw={was_rw}")
                p = _run(["fallocate", "-l", str(need), path], check=False)
                if p.returncode != 0:
                    _run(["truncate", "-s", str(need), path])
                _run(["fdisk", path], input="o\nn\np\n1\n\n\nt\nc\nw\n", timeout=60)
                p = _run(["losetup", "--find", "--show", "--partscan", path])
                loop = p.stdout.strip()
                part = f"{loop}p1"
                self._wait_partition(part)
                _run(["mkfs.vfat", "-F", "32", part], timeout=120)
                os.chmod(path, 0o666)
                _log(f"image create: done {path}")
                return {"ok": True, "name": name, "path": path, "size": need}
            except Exception:
                if loop:
                    _run(["losetup", "-d", loop], check=False)
                    loop = None
                try:
                    os.unlink(path)
                except OSError:
                    pass
                raise
            finally:
                if loop:
                    _run(["losetup", "-d", loop], check=False)
                if toggled:
                    _run([REMOUNT_TOOL, "ro"], check=False)