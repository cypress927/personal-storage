"""Optional local tool checks and browser test setup."""
import os
from pathlib import Path
import re
import subprocess
import sys

from .paths import load, program_path


def executable(env, name):
    """Windows process creation does not search the supplied child PATH."""
    if os.name == "nt":
        return program_path(env, name)
    return name


def probe(root, env, *cmd):
    try:
        result = subprocess.run(cmd, cwd=root, env=env, capture_output=True, timeout=15)
        if result.returncode == 0:
            return result.stdout.decode("utf-8", "replace").replace("\r\n", "\n").strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""


def version(root, env, name):
    output = probe(root, env, executable(env, name), "--version")
    if not output:
        raise ValueError(f"无法运行 {name}，请检查安装和 PATH")
    return output.splitlines()[0]


def check_browser(root, env):
    node_version = version(root, env, "node")
    return {"node": node_version, **browser_tools(root, env, executable(env, "node"), node_version)}


def browser_issues(root, env, modules, *, strict):
    browser = [m.id for m in modules if "browser" in m.resources]
    if browser:
        try:
            check_browser(root, env)
        except (OSError, ValueError) as exc:
            if strict:
                raise
            return dict.fromkeys(browser, str(exc))
    return {}


def browser_tools(root, env, node, node_version):
    """Use the same Node module resolution and Chromium cache as the test scripts."""
    local = root / ".work/node_modules"
    if local.is_dir():
        env["NODE_PATH"] = os.pathsep.join(filter(None, (str(local), env.get("NODE_PATH"))))
    resolved = probe(root, env, node, "-e",
                     "const pw=require('playwright');"
                     "if(pw.chromium) console.log(require.resolve('playwright-core/package.json',"
                     "{paths:[require.resolve('playwright')]}))")
    if not resolved:
        raise ValueError("无法加载 Playwright，请按 docs/构建.md 安装 Playwright 与 Chromium")
    core = Path(resolved).parent
    package = load(Path(resolved), {})
    version = package.get("version")
    engines = package.get("engines", {})
    if not isinstance(version, str) or not version or not isinstance(engines, dict):
        raise ValueError("无法识别 Playwright 版本，请重新安装 Playwright")
    minimum = re.fullmatch(r">=\s*(\d+)", str(engines.get("node", "")))
    major = re.match(r"v(\d+)", node_version)
    if minimum and (not major or int(major[1]) < int(minimum[1])):
        raise ValueError(f"当前 Playwright 需要 Node.js {minimum[1]} 或以上版本")
    browsers = load(core / "browsers.json", {}).get("browsers")
    if not isinstance(browsers, list):
        raise ValueError("无法识别浏览器清单，请重新安装 Playwright")
    shell = next((item for item in browsers
                  if isinstance(item, dict) and item.get("name") == "chromium-headless-shell"), {})
    revision = shell.get("revision", "")
    if not isinstance(revision, str) or not re.fullmatch(r"[0-9]+", revision):
        raise ValueError("找不到 Playwright 对应的 Chromium 版本，请重新安装 Playwright")
    custom = env.get("PLAYWRIGHT_BROWSERS_PATH")
    if custom == "0":
        cache = core / ".local-browsers"
    elif custom:
        cache = root / custom
    elif (root / ".work/ms-playwright").is_dir():
        cache = root / ".work/ms-playwright"
    elif os.name == "nt":
        cache = Path(env["LOCALAPPDATA"]) / "ms-playwright"
    elif sys.platform == "darwin":
        cache = Path.home() / "Library/Caches/ms-playwright"
    else:
        cache = Path(env.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "ms-playwright"
    folder = cache / f"chromium_headless_shell-{revision}"
    binaries = {"headless_shell", "headless_shell.exe", "chrome-headless-shell", "chrome-headless-shell.exe"}
    if not any(p.name in binaries and p.is_file() for p in folder.rglob("*")):
        raise ValueError(f"缺少 Chromium {folder}，请按 docs/构建.md 安装对应的无头浏览器")
    # The GUI fixture changes HOME to isolate its own instance.
    env["PLAYWRIGHT_BROWSERS_PATH"] = str(cache)
    return {"playwright": version, "chromium": revision}
