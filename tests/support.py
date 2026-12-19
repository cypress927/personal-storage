"""HTTP client and disposable instances for the command-line integration tests."""
from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from urllib.parse import urlencode

if not __debug__:
    raise SystemExit("接口测试依赖断言，请移除 -O 或 PYTHONOPTIMIZE 后重试")


WORK = Path(__file__).resolve().parents[1] / ".work"
CONTENT = "同一份文件，独立的逻辑副本".encode() + bytes(range(256))
SIZE = len(CONTENT)


@contextmanager
def instance(name):
    """Keep one private data directory across restarts and offline commands."""
    executable = "cloud-drive.exe" if os.name == "nt" else "cloud-drive"
    source = WORK / "target" / os.environ.get("PROFILE", "debug") / executable
    if not source.resolve().is_relative_to(WORK / "target") or Path(name).name != name:
        raise ValueError("测试程序和实例必须位于仓库的 .work 目录内")
    with tempfile.TemporaryDirectory(dir=WORK, prefix=f"{name}-") as directory:
        binary = Path(directory) / executable
        shutil.copy(source, binary)
        yield binary


@contextmanager
def server(binary):
    # Let the OS allocate a free loopback port. Only contact our own child.
    proc = subprocess.Popen(
        [binary, "--port", "0"], cwd=binary.parent, stdout=subprocess.PIPE
    )
    try:
        first = proc.stdout.readline()
        match = re.search(rb"http://127\.0\.0\.1:(\d+)", first)
        assert match, f"服务未就绪 {first!r}"
        api = Client(int(match[1]))
        yield api
        api.request("/api/stop", b"")
        assert proc.wait(timeout=15) == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdout.close()


class Client:
    def __init__(self, port):
        self.port = port
        self.cookie = ""

    def request(self, path, body=None, expected=200):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        headers = {"X-Drive": "1", "Cookie": self.cookie}
        if isinstance(body, dict):
            headers["Content-Type"] = "application/json"
            body = json.dumps(body).encode()
        elif isinstance(body, list):
            headers = {"Cookie": self.cookie, "Content-Type": "application/x-www-form-urlencoded"}
            body = urlencode({"items": json.dumps(body)}).encode()
        try:
            conn.request("GET" if body is None else "POST", path, body, headers)
            response = conn.getresponse()
            raw = response.read()
            assert response.status == expected, (path, response.status, raw[:512])
            if response.getheader("Set-Cookie"):
                self.cookie = response.getheader("Set-Cookie").split(";")[0]
            return json.loads(raw) if response.getheader("Content-Type", "").startswith("application/json") else raw
        finally:
            conn.close()

    def action(self, action, expected=200, **fields):
        fields.setdefault("key", secrets.token_hex(16))
        return self.request("/api/action", dict(action=action, **fields), expected)

    def state(self):
        return self.request("/api/state")

    def node(self, node_id):
        return next(n for n in self.state()["nodes"] if n["id"] == node_id)

    def wait_index(self, nid, photo=None):
        end = time.monotonic() + 25
        while time.monotonic() < end:
            node = self.node(nid)
            state = (node.get("photo") or node["media"])["index"][photo] if photo else node["index"]
            if state == "ready":
                return node
            assert state == "pending", node
            time.sleep(0.1)
        raise AssertionError("索引超时")

    def edit(self, action, node_id, **fields):
        return self.action(action, id=node_id, rev=self.node(node_id)["rev"], **fields)

    def selection(self, *ids):
        return [{"id": i, "rev": self.node(i)["rev"]} for i in ids]

    def upload(self, name):
        task = self.action("createUpload", name=name, parent=0, size=SIZE)
        assert task["status"] == "uploading"
        url = f"/api/part?id={task['id']}&offset=0"
        self.request(url, CONTENT)
        self.request(url, CONTENT)
        result = self.action("finishUpload", id=task["id"])
        assert result["status"] == "ready"
        return dict(id=result["id"], rev=result["rev"])


def public(api, token, version=None, code="", expected=200, span=None):
    """Exercise the public download without the owner's session cookie."""
    fields = {"token": token, "code": code}
    if version is not None:
        fields["version"] = version
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    if span:
        headers["Range"] = span
    conn = http.client.HTTPConnection("127.0.0.1", api.port, timeout=10)
    try:
        conn.request("POST", "/api/public", urlencode(fields), headers)
        result = conn.getresponse()
        data = result.read()
        assert result.status == expected, (result.status, data[:180])
        return data
    finally:
        conn.close()


def selection(api, *pairs):
    """Pin each selected node to its revision and the requested version."""
    return [dict(id=n, rev=api.node(n)["rev"], version=v) for n, v in pairs]
