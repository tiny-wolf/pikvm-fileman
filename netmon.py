import os
import threading
import time

SKIP_PREFIXES = ("lo", "veth", "docker", "br-", "virbr", "tailscale", "tun", "tap")


class NetMonitor:
    def __init__(self, base="/sys/class/net"):
        self.base = base
        self.lock = threading.Lock()
        self.prev = {}

    @staticmethod
    def _read_int(path):
        try:
            with open(path, encoding="utf-8") as f:
                return int(f.read().strip())
        except (OSError, ValueError):
            return None

    @staticmethod
    def _read_str(path):
        try:
            with open(path, encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            return None

    def snapshot(self):
        with self.lock:
            now = time.monotonic()
            try:
                names = sorted(os.listdir(self.base))
            except OSError as e:
                raise RuntimeError(f"无法读取网卡目录: {e}")
            interfaces = []
            for name in names:
                if name.startswith(SKIP_PREFIXES):
                    continue
                root = os.path.join(self.base, name)
                rx = self._read_int(os.path.join(root, "statistics", "rx_bytes"))
                tx = self._read_int(os.path.join(root, "statistics", "tx_bytes"))
                if rx is None or tx is None:
                    continue
                speed = self._read_int(os.path.join(root, "speed"))
                if speed is not None and speed <= 0:
                    speed = None
                oper = self._read_str(os.path.join(root, "operstate")) or "unknown"
                item = {
                    "name": name,
                    "up": oper == "up",
                    "state": oper,
                    "speed_mbps": speed,
                    "rx_bytes": rx,
                    "tx_bytes": tx,
                    "rx_rate": None,
                    "tx_rate": None,
                }
                prev = self.prev.get(name)
                if prev:
                    dt = now - prev[0]
                    if dt > 0:
                        drx = rx - prev[1]
                        dtx = tx - prev[2]
                        if drx >= 0 and dtx >= 0:
                            item["rx_rate"] = drx / dt
                            item["tx_rate"] = dtx / dt
                self.prev[name] = (now, rx, tx)
                interfaces.append(item)
            alive = {i["name"] for i in interfaces}
            self.prev = {k: v for k, v in self.prev.items() if k in alive}
            interfaces.sort(key=lambda i: (not i["name"].startswith("eth"), not i["up"], i["name"]))
            return {"interfaces": interfaces, "ts": time.time()}