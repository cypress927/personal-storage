"""Schedule one test plan under its caller's repository lock."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import dataclass
from graphlib import TopologicalSorter
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import threading
import time

from .paths import directory


@dataclass(frozen=True)
class Task:
    id: str
    label: str
    command: list[str]
    requires: tuple[str, ...] = ()
    resources: tuple[str, ...] = ()
    timeout: int = 600
    problem: str = ""


def _check(tasks, jobs):
    if type(jobs) is not int or not 0 <= jobs <= 8:
        raise ValueError("请选择自动调度或 1 至 8 个并行模块")
    graph = {task.id: task.requires for task in tasks}
    if not tasks or len(graph) != len(tasks):
        raise ValueError("测试模块清单为空或有重复标识")
    for task in tasks:
        if task.timeout <= 0 or not (task.command or task.problem):
            raise ValueError(f"{task.label} 缺少有效的命令或时限")
        for key in task.requires:
            if key not in graph:
                raise ValueError(f"{task.label} 缺少前置模块 {key}")
    try:
        TopologicalSorter(graph).prepare()
    except ValueError as exc:
        raise ValueError("测试模块的前置条件互相依赖") from exc


@contextmanager
def interrupt(marker=None):
    """A console interrupt stops dispatch without interrupting worker cleanup."""
    stop = threading.Event()
    main = threading.current_thread() is threading.main_thread()

    def request(*_):
        stop.set()
        if marker is not None:
            try:
                marker.touch()
            except OSError:
                # The parent must still wait for the observer and refuse export.
                pass

    if main:
        previous = signal.signal(signal.SIGINT, request)
    try:
        yield stop
    finally:
        if main:
            signal.signal(signal.SIGINT, previous)


def _kill_tree(process):
    try:
        if os.name == "nt":
            # Never pass the ID of a departed process to taskkill.
            if process.poll() is not None:
                return
            tool = Path(os.environ["SYSTEMROOT"]) / "System32/taskkill.exe"
            subprocess.run([tool, "/T", "/F", "/PID", str(process.pid)], check=True,
                           capture_output=True, timeout=15)
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()


def process_group():
    return ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
            if os.name == "nt" else {"start_new_session": True})


def execute_task(root, env, task, log):
    """Drain output concurrently so even a quiet process has a wall-clock limit."""
    group = process_group()
    with subprocess.Popen(task.command, cwd=root, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0, **group) as process:
        def output():
            with io.TextIOWrapper(io.BufferedReader(process.stdout), encoding="utf-8", errors="replace") as stream:
                for text in iter(lambda: stream.readline(512), ""):
                    log(text)

        reader = threading.Thread(target=output, daemon=True)
        reader.start()
        try:
            code = process.wait(timeout=task.timeout)
        except subprocess.TimeoutExpired:
            try:
                _kill_tree(process)
            except (OSError, subprocess.SubprocessError) as error:
                log(f"超时进程回收异常，请检查测试实例 · {error}\n")
            raise
        finally:
            reader.join(timeout=5)
        if reader.is_alive():
            log("模块已退出，但仍有进程占用输出管道，请检查测试实例。\n")
            if os.name != "nt":
                # The private process group outlives its leader while a child
                # is still holding the inherited pipe.
                _kill_tree(process)
                reader.join(timeout=5)
            return code or 1
        return code


_LABELS = {"waiting": "等待", "running": "执行中", "passed": "通过", "failed": "失败",
           "blocked": "前置条件未满足", "stopped": "已停止"}


class _Output:
    def __init__(self, prefix, total):
        self.prefix = prefix
        self.total = total
        self.finished = 0
        self.lock = threading.Lock()

    def send(self, event, text):
        # Each event occupies one line. Child output is always data, not a command.
        with self.lock:
            if self.prefix and event is not None:
                print(self.prefix + json.dumps(event, ensure_ascii=False), flush=True)
            elif text:
                print(text, flush=True)

    def log(self, task, text):
        for start in range(0, len(text), 512):
            part = text[start:start + 512]
            self.send({"id": task.id, "log": part}, f"[{task.label}] {part.rstrip()}")

    def state(self, row):
        status, seconds = row["status"], row["seconds"]
        line = "" if status == "waiting" else f"[{row['label']}] {_LABELS[status]} · {seconds:.1f} 秒"
        if status not in ("waiting", "running"):
            self.finished += 1
            line = f"{self.finished}/{self.total} {line}"
        if row["reason"]:
            line += " · " + row["reason"]
        self.send(row, line)


def _execute(execute, root, env, task, output):
    def log(text):
        output.log(task, text)

    tmp = code = None
    try:
        tmp = tempfile.TemporaryDirectory(dir=root / ".work/tmp", prefix="t-")
        child = dict(env, TMP=tmp.name, TEMP=tmp.name, TMPDIR=tmp.name, PYTHONUNBUFFERED="1",
                     CLOUD_DRIVE_TEST_TMP=Path(tmp.name).name)
        code = execute(root, child, task, log)
        reason = f"退出码 {code}" if code else ""
    except subprocess.TimeoutExpired:
        code, reason = 124, f"超过 {task.timeout} 秒，测试超时"
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        log(f"{exc}\n")
        code, reason = 1, "无法启动或执行模块，请查看日志"
    finally:
        if tmp is not None:
            try:
                tmp.cleanup()
            except OSError as exc:
                log(f"无法清理测试目录 {tmp.name} · {exc}\n")
                if not code:
                    code, reason = 1, "无法清理测试目录，请查看日志"
    return code, reason


def stop_requested(env):
    marker = env.get("CLOUD_DRIVE_TEST_STOP")
    return bool(marker) and os.path.isfile(marker)


def run(root, env, tasks, jobs=0, *, execute=None):
    """Run ready tasks in plan order. Only the scheduler owns status and locks."""
    _check(tasks, jobs)
    directory(root, ".work", "tmp", create=True)
    limit = jobs or min(4, os.cpu_count() or 1)
    child_env = env.copy()
    output = _Output(child_env.pop("CLOUD_DRIVE_TEST_EVENTS", ""), len(tasks))
    child_env.pop("CLOUD_DRIVE_TEST_STOP", None)
    rows = {t.id: dict(id=t.id, label=t.label, status="waiting", seconds=0, code=None, reason="")
            for t in tasks}
    started, running = {}, {}

    def change(key, status, code=None, reason=""):
        row = rows[key]
        if key in started:
            row["seconds"] = round(time.monotonic() - started[key], 2)
        row.update(status=status, code=code, reason=reason)
        output.state(row)

    output.send(None, f"本轮 {len(tasks)} 个模块 · 最多同时执行 {limit} 个")
    for row in rows.values():
        output.state(row)

    with interrupt() as stop, ThreadPoolExecutor(max_workers=limit) as pool:
        notified = False
        while True:
            if stop_requested(env):
                stop.set()
            if stop.is_set() and not notified:
                output.send(None, "收到停止请求，等待已启动的模块收尾。")
                notified = True
            busy = {lock for item in running.values() for lock in item.resources}
            for task in tasks:
                if rows[task.id]["status"] != "waiting":
                    continue
                deps = [rows[key] for key in task.requires]
                blocked = [d["label"] for d in deps if d["status"] in ("failed", "blocked")]
                if stop.is_set():
                    change(task.id, "stopped", reason="已停止派发")
                elif task.problem:
                    if len(task.problem) > 512:
                        output.log(task, task.problem + "\n")
                    change(task.id, "failed", 1, task.problem[:512])
                elif blocked:
                    change(task.id, "blocked", reason="、".join(blocked) + " 未通过")
                elif (len(running) < limit and not busy.intersection(task.resources)
                      and all(d["status"] == "passed" for d in deps)):
                    if stop_requested(env):
                        stop.set()
                        break
                    busy.update(task.resources)
                    started[task.id] = time.monotonic()
                    change(task.id, "running")
                    future = pool.submit(_execute, execute or execute_task, root, child_env, task, output)
                    running[future] = task
            if not running:
                if any(r["status"] == "waiting" for r in rows.values()):
                    continue  # A newly blocked prerequisite may occur later in the list.
                break
            completed, _ = wait(running, timeout=0.2, return_when=FIRST_COMPLETED)
            for future in completed:
                task = running.pop(future)
                code, reason = future.result()
                change(task.id, "failed" if code else "passed", code, reason)
            for task in running.values():
                interval = 1 if output.prefix else 15
                if time.monotonic() - started[task.id] - rows[task.id]["seconds"] >= interval:
                    change(task.id, "running")

    result = list(rows.values())
    counts = [f"{label} {count}" for status, label in _LABELS.items()
              if (count := sum(row["status"] == status for row in result))]
    title = "测试已停止" if stop.is_set() else "测试汇总"
    output.send(None, title + " · " + " · ".join(counts))
    for row in result:
        if row["status"] in ("failed", "blocked"):
            output.send(None, f"  {row['label']} ({row['id']}) · {row['reason']}")
    code = next((row["code"] for row in result if row["status"] == "failed"), 0)
    # 130 at plan level means the user stopped dispatch. A child may itself
    # have returned 130 without a stop request; retain that code on its row.
    if stop.is_set():
        return 130, result
    return (1 if code == 130 else code), result
