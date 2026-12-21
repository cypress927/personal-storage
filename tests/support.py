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
import sys
import tempfile
import time
from urllib.parse import urlencode

if not __debug__:
    raise SystemExit("接口测试依赖断言，请移除 -O 或 PYTHONOPTIMIZE 后重试")


WORK = Path(__file__).resolve().parents[1] / ".work"


def _scratch():
    """The runner only supplies a leaf name. Direct scripts keep using .work."""
    name = os.environ.get("CLOUD_DRIVE_TEST_TMP")
    if name is None:
        return WORK
    if not re.fullmatch(r"t-[A-Za-z0-9_-]+", name):
        raise ValueError("测试临时目录名称无效")
    folder = WORK / "tmp" / name
    if not folder.is_dir() or folder.resolve() != folder or os.path.ismount(folder):
        raise ValueError("测试临时目录必须是仓库 .work/tmp 内的普通目录")
    return folder


SCRATCH = _scratch()
CONTENT = "同一份文件，独立的逻辑副本".encode() + bytes(range(256))
SIZE = len(CONTENT)


@contextmanager
def _finish(cleanup):
    """Always clean up. Report a second failure without hiding the failing test."""
    try:
        yield
    except BaseException:
        try:
            cleanup()
        except Exception as issue:
            print(f"测试收尾也遇到错误 · {issue}", file=sys.stderr, flush=True)
        raise
    else:
        cleanup()


@contextmanager
def instance(name):
    """Keep one private data directory across restarts and offline commands."""
    executable = "cloud-drive.exe" if os.name == "nt" else "cloud-drive"
    source = WORK / "target" / os.environ.get("PROFILE", "debug") / executable
    if not source.resolve().is_relative_to(WORK / "target") or Path(name).name != name:
        raise ValueError("测试程序和实例必须位于仓库的 .work 目录内")
    directory = tempfile.TemporaryDirectory(dir=SCRATCH, prefix=f"{name}-")
    with _finish(directory.cleanup):
        binary = Path(directory.name) / executable
        shutil.copy(source, binary)
        yield binary


@contextmanager
def server(binary, *, lan=None):
    # Only the explicit LAN exercise starts a second listener on the same port.
    args = [binary, "--port", "0"]
    if lan is not None:
        args.append("--lan")
        if lan != "auto":
            args.append(lan)
    proc = subprocess.Popen(
        args, cwd=binary.parent, stdout=subprocess.PIPE
    )
    try:
        first = proc.stdout.readline()
        match = re.search(rb"http://127\.0\.0\.1:(\d+)", first)
        assert match, f"服务未就绪 {first!r}"
        api = Client(int(match[1]))
        if lan is not None:
            endpoint = re.search(rb"http://([0-9.]+):(\d+)/", proc.stdout.readline())
            assert endpoint and int(endpoint[2]) == api.port, "应输出同端口的局域网地址"
            api.lan_ip = endpoint[1].decode("ascii")

        def stop():
            # The server drains the current frame (up to 120 s for inference)
            # and reaps its child, which uses the same executable on Windows.
            api.request("/api/stop", b"")
            status = proc.wait(timeout=150)
            assert status == 0, f"测试实例停机失败，退出码 {status}"

        with _finish(stop):
            yield api
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdout.close()


class Client:
    def __init__(self, port, host="127.0.0.1"):
        self.port = port
        self.host = host
        self.cookie = ""

    def request(self, path, body=None, expected=200):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=30)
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
        start = time.monotonic()
        report = 15
        model = photo in ("faces", "scenes", "semantic")
        checked = False
        while True:
            snapshot = self.state()
            node = next(n for n in snapshot["nodes"] if n["id"] == nid)
            media = node.get("photo") or node.get("media") or {}
            state = media["index"][photo] if photo else node["index"]
            if state == "ready":
                return node
            label = f"节点 {nid} · {photo or '文字'} · {state}"
            if state != "pending":
                issue = media.get("errors", {}).get(photo) if photo else node.get("indexError")
                raise AssertionError(f"索引未完成 · {label} · {issue or '请检查索引设置'}")
            if model and not checked:
                if not self.request("/api/models")[photo]:
                    raise AssertionError(f"缺少可用模型 · {label}")
                checked = True
            # Video recognition publishes only after all keyframes are processed.
            timeout = 180 if model or media.get("video") else 25
            elapsed = time.monotonic() - start
            if elapsed >= report or elapsed >= timeout:
                jobs = snapshot["background"]
                detail = (f"{label} · 已等待 {elapsed:.0f}/{timeout} 秒 · 待处理 {jobs['pending']}"
                          f" · 失败 {jobs.get('failed', {})} · 个人暂停 {jobs.get('mine', {})}"
                          f" · 全站暂停 {jobs.get('site', {})}")
                if elapsed >= timeout:
                    raise AssertionError(f"索引超时 · {detail}")
                print(f"等待索引 · {detail}", flush=True)
                report = elapsed + 15
            time.sleep(0.1 if elapsed < 2 else 0.5)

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
    conn = http.client.HTTPConnection(api.host, api.port, timeout=10)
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
