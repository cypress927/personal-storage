"""Explicit Git operations and source exports. The caller holds the repository lock."""

from contextlib import contextmanager
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import zipfile

from . import packages
from .paths import directory, digest, program_path, validate


ACTIONS = {
    "status": "查看工作区和暂存区状态",
    "diff": "查看未暂存的改动",
    "staged": "查看将要提交的改动",
    "log": "查看最近 20 条提交",
    "branches": "查看本地和远端分支",
    "remotes": "查看远端名称",
    "export": "仅导出当前提交的源码 ZIP",
    "fetch": "获取远端更新，保留工作区",
    "pull": "快进到远端同名分支",
    "switch": "切换本地分支",
    "create": "新建并切换本地分支",
    "detach": "临时切换到指定版本（分离 HEAD）",
    "merge": "合并指定分支或提交到当前分支",
    "commit": "仅提交已暂存的改动",
    "push": "推送当前分支到远端同名分支",
    "stage": "暂存指定文件",
    "unstage": "取消指定文件的暂存，保留工作区内容",
}
READ = {
    "status": ["status", "-sb"],
    "diff": ["diff"],
    "staged": ["diff", "--cached"],
    "log": ["log", "--oneline", "--decorate", "-20"],
    "branches": ["branch", "-a"],
    "remotes": ["remote"],
}
REMOTE = ("fetch", "pull", "push")
REF = ("create", "switch", "detach", "merge")


def add_parser(actions):
    parser = actions.add_parser("git", help="版本管理与源码快照")
    commands = parser.add_subparsers(dest="git_action", required=True)
    for action, title in ACTIONS.items():
        sub = commands.add_parser(action, help=title)
        if action in REMOTE:
            sub.add_argument("remote", nargs="?", default="origin", help="已配置的远端名称，默认 origin")
        if action in REF:
            sub.add_argument("ref", help="分支名" if action in ("create", "switch") else "分支、标签或提交号")
        if action in ("stage", "unstage"):
            sub.add_argument("paths", nargs="+", help="仓库相对文件路径，不接受目录和通配符")
        if action == "commit":
            sub.add_argument("-m", "--message", required=True, help="提交说明")


def plan(choose):
    options = {str(i): title for i, title in enumerate(ACTIONS.values(), 1)}
    key = choose("版本管理 · 远端操作使用 Git 已有的身份验证", options)
    if key == "0":
        return []
    action = list(ACTIONS)[int(key) - 1]
    args = ["git", action]
    if action in READ:
        return args
    if action in REMOTE:
        args.append(input("已配置的远端名称 [origin] > ").strip() or "origin")
    if action in REF:
        label = "本地分支名" if action in ("create", "switch") else "分支、标签或提交号"
        args.append(input(label + "，留空取消 > ").strip())
    if action in ("stage", "unstage"):
        args.append(input("仓库相对文件路径，留空取消 > ").strip())
    if action == "commit":
        print("用 Git 暂存指定文件，选择“查看将要提交的改动”可核对范围。不会自动暂存。")
        args.extend(["-m", input("提交说明，留空取消 > ").strip()])
    if action == "export":
        print("保存到 resources/exports/。未提交的内容不会进入快照。")
    if not args[-1]:
        return []
    if args[-1].startswith("-"):
        print("请提供不以短横线开头的名称或说明。")
        return []
    detail = ACTIONS[action] + " " + " ".join(args[2:])
    return args if choose("请核对本次操作 · " + detail, {"1": "执行"}) == "1" else []


def _git(root, *args, env=None, **kwargs):
    if not (root / ".git").exists():
        raise ValueError("当前目录没有独立的 Git 仓库。请在完整的 Git 检出目录使用版本管理。")
    git = "git" if env is None else program_path(env, "git")
    env = (os.environ if env is None else env).copy()
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY"):
        env.pop(key, None)
    env.update(TMPDIR=str(root / ".work"), TMP=str(root / ".work"), TEMP=str(root / ".work"),
               GIT_CEILING_DIRECTORIES=str(root.parent))
    return subprocess.run([git, "--no-pager", *args], cwd=root, env=env, **kwargs)


def _read(root, *args, env=None):
    result = _git(root, *args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode:
        raise ValueError(f"Git 无法读取 {args[0]}，请核对分支、提交号和仓库状态。")
    return result.stdout.decode("utf-8").rstrip("\n")


def revision(root, env=None):
    """Builds also work without Git, including inside an unrelated parent checkout."""
    try:
        return _read(root, "rev-parse", "--verify", "HEAD", env=env)
    except (OSError, ValueError):
        return "unknown"


# Protect local-only roots even after a forced add or a switch to an older .gitignore.
PRIVATE = {".git", ".local", ".work", "resources", "data", "dist", "models", "helpers",
           "node_modules", "target", "cloud-drive", "cloud-drive.exe"}


def _guard(names):
    for name in names.split("\0"):
        if not name:
            continue
        parts = name.casefold().split("/")
        if (parts[0] in PRIVATE or parts[-1] in (".env", ".ds_store", ".npmrc", ".netrc", "id_rsa",
                                                "id_ed25519", "credentials.toml")
                or parts[-1].startswith(".env.") or "\\" in name or ":" in name
                or any(p in (".", "..", "") or p.rstrip(" .") != p for p in parts)):
            raise ValueError(f"发现本地保留或不安全的路径 {name!r}，操作已停止，请检查暂存区和提交历史。")


def _tree(root, sha, env=None):
    _guard(_read(root, "ls-tree", "-rz", "--name-only", sha, env=env))


@contextmanager
def _archive(root, env=None, *, bundle=None):
    sha = _read(root, "rev-parse", "--verify", "HEAD", env=env)
    _tree(root, sha, env)
    # Keep a combined export's scratch files under its existing ownership
    # record so retrying either command cannot discard the other's work.
    scratch = packages.staging(root, "git") if bundle is None else tempfile.TemporaryDirectory(dir=bundle)
    with scratch as folder:
        path = Path(folder) / "git.zip"
        with path.open("xb") as output:
            if _git(root, "archive", "--format=zip", sha, env=env, stdout=output).returncode:
                raise ValueError("Git 源码导出失败，检查磁盘空间后重试。")
        with zipfile.ZipFile(path) as archive:
            for member in archive.infolist():
                if stat.S_ISLNK(member.external_attr >> 16):
                    raise ValueError(f"源码归档不能包含符号链接 {member.filename}")
        yield sha, path


def snapshot(root, dest, env=None):
    """Collect committed sources for a combined package matching the active lockfile."""
    parts = dest.relative_to(root / ".work").parts
    if not parts or ".." in parts:
        raise ValueError("源码组件仅在 .work/ 中准备")
    directory(root, ".work", *parts, create=True)
    if any(dest.iterdir()):
        raise ValueError("源码组件需要空目录")
    if _read(root, "status", "--porcelain", "--untracked-files=no", env=env):
        raise ValueError("已跟踪文件有改动。提交后再导出含源码的环境，或用 git export 单独导出当前提交。")
    with _archive(root, env, bundle=dest.parent) as (sha, path), zipfile.ZipFile(path) as archive:
        for member in archive.infolist():
            packages.check_resource_dirs(member.filename.split("/")[:-1], member.filename)
            file = Path(archive.extract(member, dest))
            if not member.is_dir() and (member.external_attr >> 16) & 0o111:
                file.chmod(0o755)
    return {"version": sha}


def _export(root):
    with _archive(root) as (sha, path):
        target = directory(root, "resources", "exports", create=True) / f"source-{sha}.zip"
        if validate(target, False):
            if digest(path) != digest(target):
                raise ValueError(f"已有不同内容，请先移走 {target} 再试。")
        else:
            path.replace(target)
    print(f"源码快照 {sha} 已保存 · {target}\n仅含当前提交，未提交的改动和本地资源不会进入快照。")
    return 0


def run(root, args):
    action = args.git_action
    if action in READ:
        return _git(root, *READ[action]).returncode
    if action == "export":
        return _export(root)
    if action in ("stage", "unstage"):
        selected = []
        for name in args.paths:
            path = Path(name)
            if path.anchor or not path.parts or ".." in path.parts or any(c in name for c in "*?"):
                raise ValueError("只接受仓库内的单个文件路径")
            _guard(path.as_posix())
            parent = directory(root, *path.parts[:-1])
            if not validate(parent / path.name, False):
                previous = _read(root, "--literal-pathspecs", "ls-files", "-z", "--", path.as_posix())
                if previous != path.as_posix() + "\0":
                    raise ValueError("未找到指定的文件或已跟踪的删除项")
            selected.append(path.as_posix())
        cmd = ["add"] if action == "stage" else ["restore", "--staged"]
        return _git(root, "--literal-pathspecs", *cmd, "--", *selected).returncode
    if action == "commit":
        if not args.message.strip():
            raise ValueError("提交说明不能为空")
        _guard(_read(root, "ls-files", "-z", "--cached"))
        return _git(root, "commit", "-m", args.message).returncode

    if action in REMOTE:
        remote = args.remote
        if (not re.fullmatch(r"[\w][\w.-]*", remote)
                or remote not in _read(root, "remote").splitlines()):
            raise ValueError("请用 git remotes 查看已配置的远端名称。不能在此处输入地址或令牌。")
        if action == "fetch":
            return _git(root, "fetch", remote).returncode
        branch = _read(root, "symbolic-ref", "--quiet", "HEAD")
        if not branch.startswith("refs/heads/"):
            raise ValueError("请先切换到本地分支")
        print(f"正在{ACTIONS[action]} · {remote} · {branch}", flush=True)
        if action == "push":
            _guard(_read(root, "log", "--format=", "--name-only", "-z", "-m", "--no-renames",
                         "HEAD", "--not", f"--remotes={remote}"))
            return _git(root, "push", "--no-follow-tags", remote, f"HEAD:{branch}").returncode
        # Inspect the incoming tree before merging. Never use a configured pull rebase or autostash.
        fetched = _git(root, "fetch", remote, branch)
        if fetched.returncode:
            return fetched.returncode
        ref = "FETCH_HEAD"
    else:
        ref = args.ref
        if not ref or ref.startswith(("-", "@{-")):
            raise ValueError("请指定有效的分支名、标签或提交号。")
        if action == "create":
            return _git(root, "switch", "-c", ref).returncode
        if action == "switch":
            ref = f"refs/heads/{ref}"

    sha = _read(root, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
    _tree(root, sha)
    if action in ("switch", "detach"):
        target = ["--no-guess", args.ref] if action == "switch" else ["--detach", sha]
        result = _git(root, "switch", "--no-overwrite-ignore", *target)
    else:
        mode = "--ff-only" if action == "pull" else "--no-edit"
        result = _git(root, "merge", "--no-overwrite-ignore", "--no-autostash", mode, sha)
    if result.returncode:
        print("操作未完成。用 git status 查看本地状态和冲突，解决后再继续。")
    else:
        print("版本已切换或更新。重新运行仓库脚本以使用这个版本的代码并检查环境。")
    return result.returncode
