"""One operation per intent, shared by repo.py and the local GUI."""
from . import vcs


def selection(command, offline=True):
    command.add_argument("--profile", help="仅本次使用指定的完整环境 ID，system 为本机")
    if offline:
        command.add_argument("--offline", action="store_true", help="本机模式下禁止联网获取依赖，完整环境始终离线")


def add_parsers(actions):
    vcs.add_parser(actions)
    gui = actions.add_parser("gui", help="打开本机仓库管理界面")
    gui.add_argument("--no-browser", action="store_true", help="仅打印本机访问地址")
    env = actions.add_parser("env", help="管理完整环境及查看实测结果")
    sub = env.add_subparsers(dest="operation", required=True)
    sub.add_parser("prepare", help="从本机准备全部材料并启用，缺少的依赖按需下载").add_argument(
        "--offline", action="store_true", help="只从本机收集，缺少材料就停止")
    sub.add_parser("list", help="列出本机环境和已有的完整环境")
    report = sub.add_parser("report", help="查看最近一次尝试或指定范围的执行结果")
    report.add_argument("--scope", help='例如 build 或 "test --full"。省略时显示最近尝试，含预检')
    sub.add_parser("show", help="查看来源").add_argument("name", nargs="?")
    sub.add_parser("use", help="切换到完整环境 ID 或 system").add_argument("name")
    sub.add_parser("reset", help="恢复本机模式，保留所有环境")
    pack = actions.add_parser("pack", help="导入、导出、校验与清理完整环境")
    sub = pack.add_subparsers(dest="operation", required=True)
    sub.add_parser("list", help="列出本地环境和导出文件")
    item = sub.add_parser("import", help="校验并启用可信的完整环境 ZIP")
    item.add_argument("path")
    item.add_argument("--sha256", help="可信来源提供的整包摘要")
    sub.add_parser("export", help="导出当前已通过全面测试的环境").add_argument("name", help="导出的文件名")
    for name, title in (("verify", "校验全部内容"), ("show", "查看清单及实测记录"),
                        ("purge", "清理展开副本，下次自动恢复"),
                        ("remove", "删除未使用的环境及展开副本，保留导出文件")):
        item = sub.add_parser(name, help=title)
        item.add_argument("id", help="完整 SHA-256 或至少 8 位的唯一前缀")
        if name in ("purge", "remove"):
            item.add_argument("--yes", action="store_true")
