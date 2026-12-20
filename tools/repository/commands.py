"""One operation per intent, shared by repo.py and the local GUI."""
from . import vcs


def selection(command, offline=True):
    command.set_defaults(profile=None)
    if offline:
        command.add_argument("--offline", action="store_true", help="本机模式下禁止联网获取依赖，完整环境始终离线")


def add_parsers(actions):
    vcs.add_parser(actions)
    gui = actions.add_parser("gui", help="打开本机仓库管理界面")
    gui.add_argument("--no-browser", action="store_true", help="仅打印本机访问地址")
    env = actions.add_parser("env", help="获取本机环境，查看当前环境或测试结果")
    sub = env.add_subparsers(dest="operation", required=True)
    sub.add_parser("prepare", help="获取或重新获取本机环境，自动补齐缺少的依赖和模型").add_argument(
        "--offline", action="store_true", help="只从本机收集，缺少材料就停止")
    sub.add_parser("list", help="查看当前环境和可用操作")
    report = sub.add_parser("report", help="查看最近一次尝试或指定范围的执行结果")
    report.add_argument("--scope", help='例如 build 或 "test --full"。省略时显示最近尝试，含预检')
    pack = actions.add_parser("pack", help="导入或导出环境 ZIP")
    sub = pack.add_subparsers(dest="operation", required=True)
    item = sub.add_parser("import", help="导入或重新导入已通过全面测试的环境 ZIP")
    item.add_argument("path")
    item.add_argument("--sha256", help="可信来源提供的整包摘要")
    sub.add_parser("export", help="只导出本机获取并通过全面测试的环境").add_argument("name", help="导出的文件名")
