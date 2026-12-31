import http.client
import json
import socket
import sys
import urllib.parse


class UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout=5):
        super().__init__("localhost", timeout=timeout)
        self._unix_path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._unix_path)
        self.sock = sock


def main():
    socket_path = sys.argv[1] if len(sys.argv) > 1 else "/run/kvmd/kvmd.sock"
    if "--probe" in sys.argv[2:]:
        try:
            conn = UnixHTTPConnection(socket_path, timeout=5)
            conn.request("GET", "/hid")
            resp = conn.getresponse()
            body = resp.read()
            conn.close()
            if resp.status == 200:
                sys.exit(0)
            sys.stderr.write(f"HTTP {resp.status}: {body[:200]!r}\n")
            sys.exit(1)
        except Exception as e:
            sys.stderr.write(str(e) + "\n")
            sys.exit(1)
    conn = None

    def post(path, params):
        nonlocal conn
        for _ in range(2):
            try:
                if conn is None:
                    conn = UnixHTTPConnection(socket_path)
                    conn.connect()
                query = urllib.parse.urlencode(params)
                conn.request("POST", path + ("?" + query if query else ""))
                resp = conn.getresponse()
                resp.read()
                if resp.status == 200:
                    return
            except Exception:
                pass
            try:
                conn.close()
            except Exception:
                pass
            conn = None

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        post(str(msg.get("path") or ""), msg.get("params") or {})


if __name__ == "__main__":
    main()