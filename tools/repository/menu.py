"""Interactive prompts only. Each action uses the same entry point as the CLI."""
import os
import sys

TESTS = (
    ("--core", "核心功能 · 文件传输、配额、回收、整理、分享与版本"),
    ("--models", "模型功能 · 视频人脸、语义搜索、以图搜图与语音"),
    ("--all", "常规回归 · 无需浏览器和外部模型"),
    ("--full", "全面测试 · 重新编译，包含浏览器和真实模型"),
    ("--only", "按模块选择"),
    ("--failed", "重试上次失败或受阻的模块"),
)


def choose(title, options, back="返回"):
    print(f"\n{title}")
    for number, text in enumerate(options, 1):
        print(f"  {number}. {text}")
    print(f"  0. {back}")
    numbers = {str(i): i for i in range(len(options) + 1)}
    while True:
        key = input("请选择 [0] > ").strip() or "0"
        if key in numbers:
            return numbers[key]
        print("请输入菜单中的编号。")


def invoke(execute, args):
    print("\n正在执行", *args, flush=True)
    try:
        code = execute(args)
    except (OSError, ValueError) as error:
        print(f"操作未完成，{error}")
        return False
    except KeyboardInterrupt:
        print("\n操作已中断，请核对上方输出。")
        return False
    except SystemExit as error:
        # argparse already explained why it rejected the selection.
        code = error.code
    if code:
        print(f"操作未完成，退出码 {code}。")
    return not code


def plan(choice, program, execute):
    if choice == 1:
        return ["build"]
    if choice == 2:
        scope = choose("清理文件", ("仅清理编译中间文件和生成的程序", "再加上下载的模型、工具和测试样本"))
        if not scope:
            return
        print(f"将删除编译中间文件和 dist/{program}。请先停止使用该程序。")
        if scope == 2:
            print("还将删除 models/、dist/helpers/、.work/media/、.work/vision/ 中的已知资源。")
        else:
            print("保留模型、工具和测试样本。")
        print("保留 data/、dist/models/、其他文件和系统缓存。")
        if input("确认删除？输入 y 确认，回车取消 > ").strip().lower() == "y":
            return ["clean", "--all"] if scope == 2 else ["clean"]
        return
    if choice == 3:
        listing = ["models", "list"]
        prompt = "模型标识（如 faces,clip），all 全部"
        args = ["models", "pull"]
    else:
        print("\n真实模型测试会下载缺少的资源，编译语音工具需要 CMake 和 C++ 编译器。")
        scope = choose("运行测试", [label for _, label in TESTS])
        if not scope:
            return
        args = ["test", TESTS[scope - 1][0]]
        if args[1] != "--only":
            return args
        listing = ["test", "--list"]
        prompt = "模块标识（如 files,trash）"
    if not invoke(execute, listing):
        input("回车返回主菜单 > ")
        return
    selection = input(prompt + "，回车或 0 返回 > ").strip()
    if selection in ("", "0"):
        return
    if selection.startswith("-") or not selection.isprintable():
        input("请选择清单内的标识。回车返回主菜单 > ")
        return
    return [*args, selection]


def run(execute, program):
    options = (f"构建程序 · 清理中间文件，成功后替换 dist/{program}",
               "清理文件", "拉取模型", "运行测试")
    # A legacy Windows console may print ANSI escapes verbatim.
    terminal = os.getenv("TERM") or ("dumb" if os.name == "nt" and not os.getenv("WT_SESSION") else "")
    redraw = sys.stdin.isatty() and sys.stdout.isatty() and terminal != "dumb"
    try:
        while True:
            choice = choose("个人网盘 · 仓库工具", options, "退出")
            if not choice:
                return 0
            args = plan(choice, program, execute)
            while args:
                ok = invoke(execute, args)
                if ok:
                    print("操作完成。")
                retry = not ok and args[0] != "clean"
                key = input(("r 重试 · " if retry else "") + "回车返回主菜单 · 0 退出 > ").strip().lower()
                if key == "0":
                    return 0
                if not retry or key != "r":
                    break
            # Keep redirected logs plain and let the user read results before redrawing.
            if redraw:
                print("\x1b[2J\x1b[H", end="")
            if not args:
                print("已返回主菜单，未执行操作。")
    except (EOFError, KeyboardInterrupt):
        print("\n已退出仓库工具。")
        return 0
