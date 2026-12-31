import json
import os
import subprocess
import sys
import threading

from msd import MsdError, _log

HELPER_DIR = "/run/pikvm-fileman"
HELPER_PATH = os.path.join(HELPER_DIR, "hidproxy.py")
HELPER_SRC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hidproxy.py")
CANDIDATES = ("kvmd-localhid", "kvmd-vnc", "kvmd-ipmi", "kvmd-oled", "root")
EXTRA_GROUPS = ("kvmd", "kvmd-selfauth")


class HidManager:
    def __init__(self, socket_path, user=None):
        self.socket_path = socket_path
        self.users = []
        if user:
            self.users.append(user)
        for candidate in CANDIDATES:
            if candidate not in self.users:
                self.users.append(candidate)
        self.lock = threading.Lock()
        self.proc = None
        self.active_user = None
        self.last_error = None

    def _install_helper(self):
        os.makedirs(HELPER_DIR, exist_ok=True)
        try:
            os.chmod(HELPER_DIR, 0o755)
        except OSError:
            pass
        with open(HELPER_SRC, "rb") as f:
            data = f.read()
        try:
            with open(HELPER_PATH, "rb") as f:
                same = f.read() == data
        except OSError:
            same = False
        if not same:
            with open(HELPER_PATH, "wb") as f:
                f.write(data)
        os.chmod(HELPER_PATH, 0o644)

    def _probe(self, user):
        try:
            p = subprocess.run(
                [sys.executable, HELPER_PATH, self.socket_path, "--probe"],
                capture_output=True, text=True, timeout=8, cwd="/",
                user=user, group=user, extra_groups=list(EXTRA_GROUPS),
            )
        except (OSError, ValueError, KeyError) as e:
            return f"{user}: {e}"
        if p.returncode == 0:
            return None
        detail = (p.stderr or p.stdout or "").strip()[:300]
        return f"{user}: {detail or 'probe failed'}"

    def _start_locked(self):
        try:
            self._install_helper()
        except OSError as e:
            self.last_error = f"无法安装 HID 代理: {e}"
            raise MsdError(self.last_error)
        errors = []
        chosen = None
        for user in self.users:
            error = self._probe(user)
            if error is None:
                chosen = user
                break
            errors.append(error)
        if chosen is None:
            self.last_error = "HID 代理认证失败: " + " | ".join(errors)
            raise MsdError(self.last_error)
        try:
            self.proc = subprocess.Popen(
                [sys.executable, HELPER_PATH, self.socket_path],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                cwd="/",
                text=True,
                bufsize=1,
                user=chosen,
                group=chosen,
                extra_groups=list(EXTRA_GROUPS),
            )
        except (OSError, ValueError, KeyError) as e:
            self.proc = None
            self.last_error = f"无法启动 HID 代理（{chosen}）: {e}"
            raise MsdError(self.last_error)
        self.active_user = chosen
        self.last_error = None
        _log(f"hid proxy started as {chosen}")

    def _stop_locked(self):
        proc = self.proc
        self.proc = None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def start(self):
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                self._start_locked()

    def send(self, path, params):
        line = json.dumps({"path": path, "params": params}, ensure_ascii=False) + "\n"
        with self.lock:
            for _ in range(2):
                if self.proc is None or self.proc.poll() is not None:
                    self._start_locked()
                try:
                    self.proc.stdin.write(line)
                    self.proc.stdin.flush()
                    return
                except (BrokenPipeError, OSError, ValueError):
                    self._stop_locked()
            raise MsdError("HID 代理不可用")

    def status(self):
        with self.lock:
            alive = self.proc is not None and self.proc.poll() is None
            return {"ok": alive, "user": self.active_user, "error": self.last_error}

    def stop(self):
        with self.lock:
            self._stop_locked()