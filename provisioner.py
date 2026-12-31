import os
import re
import subprocess
import threading

from msd import MsdError


def _cmd(args, timeout=8):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode != 0:
        return None
    return (p.stdout or "").strip()


def _int_file(path):
    try:
        with open(path, encoding="utf-8") as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


class Provisioner:
    def __init__(self, script, msd="/var/lib/kvmd/msd"):
        self.script = script
        self.msd = msd
        self.lock = threading.Lock()

    def _msd_image(self):
        out = _cmd(["kvmd-otgmsd", "-i", "0"])
        if not out:
            return None
        m = re.search(r"Image file:\s*(\S.*)", out)
        if not m:
            return None
        image = m.group(1).strip()
        return None if image in ("", "<none>", "none") else image

    def _loops_present(self):
        out = _cmd(["losetup", "-a"])
        return bool(out and (self.msd.rstrip("/") + "/") in out)

    def status(self):
        if not os.path.isfile(self.script):
            return {"available": False, "error": "找不到 pikvm-provision.sh"}
        part = _cmd(["findmnt", "-n", "-o", "SOURCE", "--target", self.msd])
        if not part or not part.startswith("/dev/"):
            return {"available": False, "error": f"找不到 MSD 分区（{self.msd} 未挂载）"}
        disk_name = _cmd(["lsblk", "-no", "PKNAME", part])
        npart = _cmd(["lsblk", "-no", "PARTN", part])
        if not disk_name or not npart:
            return {"available": False, "error": "无法识别磁盘或分区号"}
        disk = "/dev/" + disk_name.strip()
        last = None
        parts = _cmd(["lsblk", "-ln", "-o", "PARTN", disk]) or ""
        for value in re.findall(r"\d+", parts):
            last = max(last or 0, int(value))
        root_src = _cmd(["findmnt", "-n", "-o", "SOURCE", "/"])
        root_disk = None
        if root_src:
            pk = _cmd(["lsblk", "-no", "PKNAME", root_src])
            if pk:
                root_disk = "/dev/" + pk.strip()
        fstype = _cmd(["blkid", "-o", "value", "-s", "TYPE", part])
        base = os.path.basename(part)
        disk_sec = _int_file(f"/sys/class/block/{os.path.basename(disk)}/size")
        p_start = _int_file(f"/sys/class/block/{base}/start")
        p_size = _int_file(f"/sys/class/block/{base}/size")
        if disk_sec is None or p_start is None or p_size is None:
            return {"available": False, "error": "无法读取分区大小"}
        free_sec = disk_sec - p_start - p_size
        image = self._msd_image()
        loops = self._loops_present()
        certs = ["/etc/kvmd/nginx/ssl/server.crt", "/etc/kvmd/vnc/ssl/server.crt"]
        return {
            "available": True,
            "msd": part,
            "disk": disk,
            "partition": int(npart.strip()),
            "last_partition": last,
            "root_disk": root_disk,
            "same_disk": root_disk == disk if root_disk else None,
            "fstype": fstype,
            "card_mb": disk_sec // 2048,
            "partition_mb": p_size // 2048,
            "free_mb": max(0, free_sec // 2048),
            "needs_expand": free_sec > 2048,
            "already_expanded": free_sec <= 2048,
            "msd_image": image,
            "loops": loops,
            "editing": bool(image) or loops,
            "certs_symlink": any(os.path.islink(p) for p in certs),
        }

    def _run_action(self, flag):
        try:
            p = subprocess.run(
                ["bash", self.script, flag],
                capture_output=True, text=True, timeout=600,
            )
        except subprocess.TimeoutExpired:
            raise MsdError("脚本执行超时")
        except OSError as e:
            raise MsdError(f"无法执行脚本: {e}")
        output = (p.stdout or "") + (p.stderr or "")
        output = output[-4000:]
        if p.returncode != 0:
            raise MsdError(output.strip() or f"脚本退出码 {p.returncode}")
        return {"ok": True, "output": output}

    def expand(self):
        with self.lock:
            st = self.status()
            if not st.get("available"):
                raise MsdError(st.get("error") or "预检失败")
            if st["needs_expand"] is False:
                raise MsdError("已经扩容，无需再次扩容")
            if st.get("editing"):
                raise MsdError("虚拟盘仍连接或镜像仍被挂载，请先断开/完成编辑")
            return self._run_action("--expand-only")

    def identity(self):
        with self.lock:
            st = self.status()
            if not st.get("available"):
                raise MsdError(st.get("error") or "预检失败")
            if st.get("certs_symlink"):
                raise MsdError("检测到证书是符号链接，已拒绝重置身份")
            return self._run_action("--identity-only")