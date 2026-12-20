"""Run a real loopback GUI and browser in an isolated checkout. No builds, data or downloads."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools.repository import environment, gui_server


def run(root):
    shutil.copytree(ROOT / "tools/repository", root / "tools/repository")
    for name in ("repo.py", "Cargo.toml", "Cargo.lock"):
        shutil.copyfile(ROOT / name, root / name)
    exports = root / "resources/exports"
    exports.mkdir(parents=True)
    (exports / "坏包.zip").write_bytes(b"incomplete")
    env = dict(os.environ, HOME=str(root), TMP=str(root), TEMP=str(root), TMPDIR=str(root),
               CFFIXED_USER_HOME=str(root), XDG_CACHE_HOME=str(root), NODE_DISABLE_COMPILE_CACHE="1")
    if os.name == "nt":
        env.update(USERPROFILE=str(root), LOCALAPPDATA=str(root), APPDATA=str(root))
    with gui_server.create_server(root) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.05,))
        thread.start()
        try:
            subprocess.run([environment.executable(env, "node"), "tests/repo_gui.cjs"],
                           cwd=ROOT, env=dict(env, REPO_GUI_URL=server.url), check=True, timeout=120)
            thread.join(5)
            assert not thread.is_alive(), "退出按钮应停止仓库服务"
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    work = ROOT / ".work"
    work.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=work) as sandbox:
        run(Path(sandbox))
