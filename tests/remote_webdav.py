"""Optional network test, always scoped to fresh loopback-only directories."""
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import tempfile
import time

from remote_files import run
from remote_site import wait
from support import CONTENT, SCRATCH, instance, server


def exercise(binary, directory, helper, password):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        address = sock.getsockname()
    host = "127.0.0.1:%s" % address[1]
    env = dict(HOME=str(directory.parent), TMPDIR=str(directory.parent),
               USERPROFILE=str(directory.parent), RCLONE_USER="owner", RCLONE_PASS=password)
    for key in ("WINDIR", "SystemRoot"):
        if key in os.environ:
            env[key] = os.environ[key]
    proc = subprocess.Popen([helper, "--config=", "--cache-dir", directory.parent,
                             "--temp-dir", directory.parent, "serve", "webdav", directory,
                             "--addr", host], env=env, cwd=directory.parent)
    try:
        deadline = time.monotonic() + 10
        while True:
            assert proc.poll() is None
            try:
                with socket.create_connection(address, .5):
                    break
            except OSError:
                assert time.monotonic() < deadline
                time.sleep(.1)
        (directory / "账本.txt").write_bytes(CONTENT)
        with server(binary) as api:
            api.action("setup", name="owner", password=secrets.token_hex(16), quota=10_000_000)
            store = api.action("remoteStore", name="本地 WebDAV", host=f"http://{host}/",
                               kind="webdav", user="owner", password=password)
            fields = dict(store=store["id"], storeRev=1, trigger="manual",
                          mode="on", policy="replace", conflict="stop")
            files = api.request("/api/remote", dict(store=store["id"], rev=1, path=""))
            assert files["entries"][0]["name"] == "账本.txt"
            pull = api.action("remotePlan", name="导入", kind="pull", path="账本.txt", **fields)
            run(api, pull["id"])
            incoming, = api.state()["nodes"]
            push = api.action("remotePlan", name="导出", kind="push", node=incoming["id"],
                              path="普通/明细.txt", **fields)
            run(api, push["id"])
            assert (directory / "普通/明细.txt").read_bytes() == CONTENT
            site = api.action("remotePlan", name="整站", kind="site", path="站点", **fields)
            run(api, site["id"])
            source = dict(store=store["id"], rev=1, path="站点")
            point, = api.request("/api/remote", dict(source, op="points"))["points"]
            api.action("remoteFetch", **source, point=point["name"])
            wait(api, fetch=True)
            assert len(list((binary.parent / "data/backups").glob("*.zip"))) == 1
    finally:
        proc.terminate()
        proc.wait(timeout=10)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=SCRATCH, prefix="webdav-") as root, instance("network") as binary:
        directory = Path(root) / "share"
        directory.mkdir()
        dest = binary.parent / "helpers"
        dest.mkdir()
        helper = Path(shutil.copy(os.environ["CLOUD_DRIVE_TEST_RCLONE"], dest))
        exercise(binary, directory, helper, secrets.token_hex(16))
    print("WebDAV 后台任务通过，含外部导入、普通文件导出、整站发布和取回。")
