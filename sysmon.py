import os
import re
import threading
import time


class SysMonitor:
    def __init__(self, proc="/proc", sys="/sys"):
        self.proc = proc
        self.sys = sys
        self.lock = threading.Lock()
        self.prev = None
        self.last_usage = None

    @staticmethod
    def _read(path):
        try:
            with open(path, encoding="utf-8") as f:
                return f.read()
        except OSError:
            return None

    def _cpu_usage(self):
        text = self._read(os.path.join(self.proc, "stat"))
        if not text:
            return None
        line = text.splitlines()[0].split()
        if len(line) < 5 or line[0] != "cpu":
            return None
        try:
            vals = [int(x) for x in line[1:]]
        except ValueError:
            return None
        idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
        total = sum(vals)
        now = time.monotonic()
        with self.lock:
            prev = self.prev
            if prev is None:
                self.prev = (now, total, idle)
                return None
            if now - prev[0] < 1.0:
                return self.last_usage
            dt = total - prev[1]
            di = idle - prev[2]
            self.prev = (now, total, idle)
            if dt > 0:
                self.last_usage = round(max(0.0, min(100.0, 100.0 * (dt - di) / dt)), 1)
            return self.last_usage

    @staticmethod
    def _temp_value(raw):
        try:
            value = float(raw.strip())
        except (TypeError, ValueError):
            return None
        if value > 1000:
            value /= 1000.0
        if value <= 0 or value > 150:
            return None
        return round(value, 1)

    def _hwmon_dirs(self):
        base = os.path.join(self.sys, "class", "hwmon")
        try:
            return [os.path.join(base, n) for n in sorted(os.listdir(base))
                    if os.path.isdir(os.path.join(base, n))]
        except OSError:
            return []

    def _temps(self):
        found = []
        base = os.path.join(self.sys, "class", "thermal")
        try:
            zones = sorted(os.listdir(base))
        except OSError:
            zones = []
        for zone in zones:
            path = os.path.join(base, zone)
            typ = (self._read(os.path.join(path, "type")) or "").lower()
            value = self._temp_value(self._read(os.path.join(path, "temp")))
            if value is not None:
                found.append((typ, value))
        for hw in self._hwmon_dirs():
            try:
                names = sorted(os.listdir(hw))
            except OSError:
                continue
            for name in names:
                if not re.fullmatch(r"temp\d+_input", name):
                    continue
                value = self._temp_value(self._read(os.path.join(hw, name)))
                if value is None:
                    continue
                label = (self._read(os.path.join(hw, name.replace("_input", "_label"))) or "").lower()
                found.append((label, value))
        return found

    def _cpu_temp(self, temps):
        for typ, value in temps:
            if any(k in typ for k in ("soc", "cpu", "core", "pkg")):
                return value
        return temps[0][1] if temps else None

    def _mem_temp(self, temps):
        for typ, value in temps:
            if "dram" in typ or "mem" in typ:
                return value
        return None

    def _memory(self):
        text = self._read(os.path.join(self.proc, "meminfo"))
        if not text:
            return None
        vals = {}
        for line in text.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0].endswith(":"):
                try:
                    vals[parts[0][:-1]] = int(parts[1]) * 1024
                except ValueError:
                    pass
        total = vals.get("MemTotal")
        if not total:
            return None
        avail = vals.get("MemAvailable")
        if avail is None:
            avail = vals.get("MemFree", 0) + vals.get("Buffers", 0) + vals.get("Cached", 0)
        used = max(0, total - avail)
        return {
            "total": total,
            "used": used,
            "percent": round(100.0 * used / total, 1),
        }

    def snapshot(self):
        usage = self._cpu_usage()
        temps = self._temps()
        return {
            "cpu_temp": self._cpu_temp(temps),
            "cpu_usage": usage,
            "mem_temp": self._mem_temp(temps),
            "memory": self._memory(),
            "ts": time.time(),
            "tz_offset": int(getattr(time.localtime(), "tm_gmtoff", -time.timezone)),
        }