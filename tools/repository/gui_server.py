"""Local browser adapter. Only repo.py processes run repository operations."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser

from . import packages, suites
from .paths import directory, validate


ASSETS = {
    "/": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/tests.js": ("tests.js", "text/javascript"),
    "/app.css": ("app.css", "text/css"),
}
COMMANDS = {
    "build": ["build"], "debug": ["build", "--debug"], "doctor": ["doctor"],
    "full": ["test", "--full"], "clean": ["clean"], "clean-cache": ["clean-cache"],
    "git-status": ["git", "status"], "git-log": ["git", "log"], "git-branches": ["git", "branches"],
}
SUITES = {"rust": ["test"], "all": ["test", "--all"], "ui": ["test", "--ui"], "check": ["check"],
          "only": ["test", "--only"]}
BOUND_TO_ENVIRONMENT = {"build", "debug", "doctor", "test", "full", "export"}
LOG_LIMIT = 64 * 1024
MODULE_LOG_LIMIT = 16 * 1024


def _scheduled(args):
    return len(args) > 1 and args[0] == "test" and args[1] != "--filter"


def command(action, values):
    """Accept structured choices only. No browser-supplied flags or subprocess names."""
    if not isinstance(action, str):
        raise ValueError("缺少操作名称")
    fields = values.copy()
    if action in ("clean", "clean-cache", "purge", "remove"):
        if fields.pop("confirmed", None) is not True:
            raise ValueError("请先确认清理范围")
    if action in COMMANDS:
        args = COMMANDS[action]
    elif action == "test":
        suite = fields.pop("suite", None)
        if not isinstance(suite, str) or suite not in SUITES:
            raise ValueError("请选择局部测试范围")
        args = SUITES[suite]
        if suite == "only":
            ids = fields.pop("modules", None)
            if not isinstance(ids, list):
                raise ValueError("请至少选择一个有效的测试模块")
            suites.select(ids)
            args = [*args, *dict.fromkeys(ids)]
        elif suite == "rust":
            name = fields.pop("filter", "")
            if not isinstance(name, str) or len(name) > 160 or name.startswith("-"):
                raise ValueError("请填写 Rust 测试名称，例如 upload::")
            if name:
                args = [*args, "--filter", name]
    elif action == "prepare":
        offline = fields.pop("offline", False)
        if not isinstance(offline, bool):
            raise ValueError("请指定是否离线准备环境")
        args = ["env", "prepare"] + (["--offline"] if offline else [])
    elif action == "export":
        args = ["pack", "export", packages._name(fields.pop("name", None))]
    elif action == "import":
        path = fields.pop("path", None)
        if not isinstance(path, str):
            raise ValueError("请填写环境 ZIP 路径")
        path = path.strip()
        if path.startswith('"') and path.endswith('"'):
            path = path[1:-1]  # Windows Explorer's Copy as path.
        if not path.lower().endswith(".zip") or re.search(r'[\x00-\x1f\ud800-\udfff]', path):
            raise ValueError("请填写完整的环境 ZIP 路径")
        sha = fields.pop("sha256", "")
        if not isinstance(sha, str):
            raise ValueError("请核对 SHA-256 摘要")
        args = ["pack", "import"]
        if sha:
            args.extend(["--sha256", packages._identifier(sha.lower())])
        args.extend(["--", path])
    elif action == "use":
        key = fields.pop("key", None)
        args = ["env", "use", "system" if key == "system" else packages._identifier(key)]
    elif action in ("verify", "purge", "remove"):
        args = ["pack", action, packages._identifier(fields.pop("key", None))]
        if action != "verify":
            args.append("--yes")
    elif action == "exit":
        args = []
    else:
        raise ValueError("不支持此操作，请刷新页面")
    if _scheduled(args) and "jobs" in fields:
        jobs = fields.pop("jobs")
        if type(jobs) is not int or not 1 <= jobs <= 8:
            raise ValueError("同时运行的模块数量应为 1 至 8")
        args = [*args, "--jobs", str(jobs)]
    if fields:
        raise ValueError("操作参数有误，请刷新页面")
    return args


def _status(root):
    from . import delivery
    return dict(delivery.status(root), catalog=suites.catalog())


class RequestError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class Session:
    """Keep the latest job across page reloads, and reject older request IDs until exit."""
    def __init__(self, root):
        self.root = root
        self.lock = threading.Lock()
        self.state = _status(root)
        self.job = None
        self.rows = {}
        self.stop_file = None
        self.seen = set()
        self.closing = False

    def _snapshot(self):
        job = self.job.copy() if self.job else None
        if job and _scheduled(self.args):
            job["modules"] = [row.copy() for row in self.rows.values()]
        return {"state": self.state, "job": job}

    def _require_idle(self):
        if self.closing or (self.job and self.job["status"] == "running"):
            raise RequestError(409, "已有操作正在进行，请等待完成")

    def snapshot(self, refresh=False):
        with self.lock:
            if refresh:
                self._require_idle()
                self.state = _status(self.root)
            return self._snapshot()

    def submit(self, body):
        request_id = body.pop("id", None)
        action = body.pop("action", None)
        selected = body.pop("active", None)
        if not isinstance(request_id, str) or not re.fullmatch(r"[\w-]{1,80}", request_id, re.ASCII):
            raise ValueError("请求编号有误，请刷新页面")
        if action == "stop":
            if body or selected is not None:
                raise ValueError("停止测试只需当前任务编号")
            return self._stop(request_id)
        args = command(action, body)
        with self.lock:
            if request_id in self.seen:
                if self.job["id"] == request_id and self.args == args:
                    return self._snapshot()
                raise RequestError(409, "请求编号已使用，请核对最近一次操作")
            self._require_idle()
            if (selected is not None and selected != self.state["active"]
                    and action in BOUND_TO_ENVIRONMENT):
                raise RequestError(409, "环境已变化，请刷新后重新选择")
            if action == "exit":
                self.closing = True
                return {"ok": True}
            if action == "remove" and body["key"] == self.state["active"]:
                raise RequestError(409, "请先切换到其他环境，再删除此环境")
            self.seen.add(request_id)
            self.args = args
            self.job = {"id": request_id, "action": action, "status": "running", "code": None, "log": ""}
            self.rows.clear()
            if _scheduled(args):
                self.job.update(active=self.state["active"], stopping=False)
            threading.Thread(target=self._execute, daemon=False).start()
            return self._snapshot()

    def _stop(self, request_id):
        with self.lock:
            if not self.job or self.job["id"] != request_id or not _scheduled(self.args):
                raise RequestError(409, "本次测试已变更，请重新读取状态")
            if not self.job["stopping"] and self.job["status"] == "running":
                if not self.stop_file or not any(row["status"] in ("waiting", "running")
                                                 for row in self.rows.values()):
                    raise RequestError(409, "当前没有可停止的模块，请重新读取状态")
                self.stop_file.touch(exist_ok=False)
                self.job["stopping"] = True
            return self._snapshot()

    def _append(self, text):
        with self.lock:
            self.job["log"] = (self.job["log"] + text)[-LOG_LIMIT:]

    def _event(self, line):
        try:
            event = json.loads(line)
            if not isinstance(event, dict):
                raise ValueError("无法识别模块进度")
            with self.lock:
                if "log" in event:
                    row = self.rows[event["id"]]
                    text = row["log"] + event["log"]
                    if len(text) > MODULE_LOG_LIMIT:
                        row["truncated"] = True
                    row["log"] = text[-MODULE_LOG_LIMIT:]
                    row["lastOutput"] = time.time()
                else:
                    if not {"status", "label", "seconds"} <= event.keys():
                        raise ValueError("模块进度字段缺失")
                    row = self.rows.setdefault(event["id"], {"log": ""})
                    row.update(event)
        except (ValueError, KeyError, TypeError):
            self._append("无法读取模块进度，请查看测试汇总。\n")

    def _run(self, env, prefix=None):
        with subprocess.Popen(
            [sys.executable, "-B", "-u", "repo.py", *self.args], cwd=self.root, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            encoding="utf-8", errors="replace",
        ) as child:
            for line in iter(lambda: child.stdout.readline(LOG_LIMIT), ""):
                if prefix and line.startswith(prefix):
                    self._event(line[len(prefix):])
                else:
                    self._append(line)
            return child.wait()

    def _run_tests(self, env, temp):
        prefix = secrets.token_hex(16) + ":"
        with tempfile.TemporaryDirectory(dir=temp, prefix="gui-") as control:
            stop = Path(control) / "stop"
            env.update(CLOUD_DRIVE_TEST_EVENTS=prefix, CLOUD_DRIVE_TEST_STOP=str(stop))
            with self.lock:
                self.stop_file = stop
            try:
                return self._run(env, prefix)
            finally:
                with self.lock:
                    self.stop_file = None

    def _execute(self):
        code = 1
        try:
            temp = str(directory(self.root, ".work", "tmp", create=True))
            env = dict(os.environ, TEMP=temp, TMP=temp, TMPDIR=temp,
                       PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
            if self.job["action"] in BOUND_TO_ENVIRONMENT:
                env["CLOUD_DRIVE_EXPECTED_ENVIRONMENT"] = self.state["active"]
            code = self._run_tests(env, temp) if _scheduled(self.args) else self._run(env)
        except (OSError, ValueError) as error:
            self._append(f"无法运行仓库工具，请检查路径后重试。{error}\n")
        try:
            state = _status(self.root)
        except (OSError, ValueError) as error:
            state = dict(self.state, canExport=False, warning=f"暂时无法更新环境状态，请刷新。{error}")
        with self.lock:
            self.state = state
            stopped = code == 130 and self.job.get("stopping")
            # A terminated CLI can no longer complete or update outstanding rows.
            for row in self.rows.values():
                if row["status"] in ("waiting", "running"):
                    code = code or 1
                    row.update(status="stopped" if stopped else "failed", code=code,
                               reason="测试进程提前结束，未收到模块结果，请查看总日志。")
            self.job.update(code=code, status="stopped" if stopped else "success" if code == 0 else "failed")


class Handler(BaseHTTPRequestHandler):
    timeout = 10

    def log_message(self, *args):
        pass

    def _send(self, code, value, mime="application/json"):
        payload = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; "
                         "frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(payload)

    def _content_length(self):
        lengths = self.headers.get_all("Content-Length", [])
        if ("Transfer-Encoding" in self.headers or len(lengths) != 1
                or not re.fullmatch("[0-9]{1,10}", lengths[0])):
            return None
        return int(lengths[0])

    def _body(self):
        size = self._unread
        if size is None or self.headers.get_content_type() != "application/json":
            raise ValueError("请提交 JSON 请求")
        if size > 16 * 1024:
            raise RequestError(413, "请求过大，请直接填写 ZIP 路径")
        data = self.rfile.read(size)
        self._unread = 0
        if len(data) != size:
            raise ValueError("请求内容不完整，请重试")
        try:
            body = json.loads(data.decode())
        except (ValueError, RecursionError):
            raise ValueError("无法读取请求内容") from None
        if not isinstance(body, dict):
            raise ValueError("请求内容有误")
        return body

    def _discard_rejected_body(self):
        # Closing with a POST body still in flight can reset the response on
        # Windows. Reply first, then discard a bounded amount without parsing.
        self.close_connection = True
        remaining = min(self._unread, 64 * 1024)
        deadline = time.monotonic() + 0.5
        try:
            while remaining:
                wait = deadline - time.monotonic()
                if wait <= 0:
                    break
                self.connection.settimeout(wait)
                chunk = self.rfile.read1(remaining)
                if not chunk:
                    break
                remaining -= len(chunk)
        except OSError:
            pass  # The response was already sent. Do not send a second error.

    def _handle(self):
        server, post = self.server, self.command == "POST"
        if self.headers.get_all("Host") != [server.authority] or (
            (post or "Origin" in self.headers) and self.headers.get_all("Origin") != [server.origin]
        ):
            raise RequestError(403, "仅允许本机仓库界面访问")
        if not post and self.path in ASSETS:
            name, mime = ASSETS[self.path]
            path = directory(server.session.root, "tools", "repository", "gui") / name
            if validate(path, False):
                return self._send(200, path.read_bytes(), mime)
        if self.path not in (("/api/run", "/api/refresh") if post else ("/api/state",)):
            raise RequestError(404, "找不到此页面")
        if self.headers.get_all("Authorization") != ["Bearer " + server.token]:
            raise RequestError(403, "链接已失效，请使用终端中的完整地址重新打开")
        if self.path == "/api/run":
            result = server.session.submit(self._body())
            try:
                self._send(200, result)
            finally:
                if result.get("ok"):
                    server.shutdown()
        else:
            if post and self._body():
                raise ValueError("刷新无需参数")
            self._send(200, server.session.snapshot(refresh=post))

    def do_GET(self):
        self._unread = self._content_length() if self.command == "POST" else None
        try:
            self._handle()
        except RequestError as error:
            self._send(error.code, {"error": str(error)})
        except ValueError as error:
            self._send(400, {"error": str(error)})
        except (ConnectionError, TimeoutError):
            pass  # Reloads and closed tabs must not interrupt the job.
        except OSError as error:
            self._send(503, {"error": f"暂时无法读取文件，请刷新重试。{error}"})
        finally:
            if self._unread:
                self._discard_rejected_body()

    do_POST = do_GET


def create_server(root):
    session = Session(root)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.session = session
    server.authority = f"127.0.0.1:{server.server_port}"
    server.origin = "http://" + server.authority
    server.token = secrets.token_urlsafe(32)
    server.url = f"{server.origin}/#{server.token}"
    return server


def run(root, open_browser=True):
    with create_server(root) as server:
        print(f"仓库管理界面仅限本机，请勿分享此地址。\n{server.url}", flush=True)
        print("关闭页面后任务继续。请在页面中退出仓库工具。", flush=True)
        if open_browser:
            try:
                webbrowser.open(server.url)
            except (OSError, webbrowser.Error):
                print("请复制上面的完整地址到浏览器。")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\n已停止仓库管理界面。")
    return 0
