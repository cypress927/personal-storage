"""Single catalogue for CLI, GUI, resource selection and execution.

A prerequisite must pass. A resource only prevents simultaneous use. An extended
scenario can cover a smaller one, e.g. a real video test includes its smoke pass.
"""
from dataclasses import dataclass
import os
import sys

from .paths import directory, load, save_json


@dataclass(frozen=True)
class Module:
    id: str
    label: str
    group: str
    description: str
    command: tuple
    requires: tuple = ()
    resources: tuple = ()
    assets: tuple = ()
    timeout: int = 600
    covers: tuple = ()


ENGINEERING = "仓库与代码"
FILES = "文件与管理"
MEDIA = "媒体空间"
UI = "界面与交互"
REAL_GROUP = "真实材料"
MODEL = ("inference",)
BROWSER = ("browser",)
HEAVY_UI = BROWSER + MODEL
VIDEO = ("ffmpeg", "faces", "clip")
PY = (sys.executable, "-B")


def api(key, label, group, description, script, *args, resources=(), assets=(), covers=()):
    return Module(key, label, group, description, (*PY, f"tests/{script}.py", *args),
                  ("build",), resources, assets, timeout=1200 if assets else 600, covers=covers)


MODULES = (
    Module("docs", "文档检查", ENGINEERING, "版本号与离线文档一致性",
           (*PY, "-c", "import repo; repo.docs(True)")),
    Module("repo", "仓库工具", ENGINEERING, "本机构建、调度和仓库 GUI 接口",
           (*PY, "tests/repo_check.py"), timeout=1200),
    Module("fmt", "代码格式", ENGINEERING, "检查 Rust 格式，不改源码",
           ("cargo", "fmt", "--check"), resources=("cargo",)),
    Module("build", "编译测试程序", ENGINEERING, "增量编译发布模式程序，保存在 .work",
           ("cargo", "build"), resources=("cargo",), timeout=5400),
    Module("clippy", "Clippy 检查", ENGINEERING, "检查全部 Rust 目标，警告视为错误",
           ("cargo", "clippy", "--all-targets", "--", "-D", "warnings"), resources=("cargo",), timeout=5400),
    Module("rust", "Rust 单元测试", ENGINEERING, "发布模式下运行常规单元测试",
           ("cargo", "test"), resources=("cargo",), timeout=5400),
    api("files", "上传、下载与配额", FILES, "续传、打包、去重、账号隔离与恢复", "smoke", "--files-only"),
    api("trash", "回收站", FILES, "目录回收、还原、空间与清除", "smoke", "--trash-only"),
    api("library", "文件整理", FILES, "改名、撤销、批量冲突与重复对象整理", "library"),
    api("collections", "分享与文件版本", FILES, "版本保护、授权、撤销、轮换与还原", "collections_check"),
    api("search", "内容搜索", FILES, "文档、图片文字、描述与索引恢复", "smoke", "--search-only", resources=MODEL),
    api("jobs", "批量任务", FILES, "批量操作、冲突、中断和重试", "jobs"),
    api("background", "后台索引", FILES, "文字索引、暂停、重试与管道回收", "background", resources=MODEL),
    api("ops-database", "数据目录保护", FILES, "拒绝不兼容或不完整的数据库", "ops", "--database-only"),
    api("ops-settings", "恢复默认设置", FILES, "离线重置和用户资料保护", "ops", "--settings-only"),
    api("ops", "本机维护与恢复", FILES, "巡检、计划备份与恢复演练", "ops", "--maintenance-only"),
    api("remote-files", "外部文件备份", FILES, "单文件与外部目录的备份和取回", "remote_files"),
    api("remote-site", "整站备份", FILES, "独立目录间的整站备份和空机恢复", "remote_site"),
    api("photos", "照片与人物", MEDIA, "媒体整理、人物修正与分析状态", "photos"),
    api("live", "实况照片", MEDIA, "配对、导出和分享顺序", "live"),
    api("media-sources", "跨空间复用", MEDIA, "引用、账号、内容归属和版本", "media_sources"),
    api("video", "视频基础", MEDIA, "无解码器时的保存、搜索和恢复", "video"),
    api("visual", "以图搜图基础", MEDIA, "画面匹配、权限、降级与恢复", "visual"),
    api("models", "模型管理", MEDIA, "安装检查、固定清单与移除边界", "models_check"),
    Module("repo-ui", "仓库管理界面", UI, "仓库工具交互、进度与窄屏",
           (*PY, "tests/repo_gui.py"), resources=BROWSER),
    Module("layout", "缩放与滚动", UI, "小视口、放大、弹窗和控件可达性",
           ("node", "tests/ui.cjs", "--layout-only"), ("build",), BROWSER),
    Module("ui", "主界面", UI, "文件管理、搜索、备份及跨页流程",
           ("node", "tests/ui.cjs", "--skip-layout"), ("build",), HEAVY_UI),
    Module("media-ui", "媒体界面", UI, "文件和媒体空间的操作与索引状态",
           ("node", "tests/media_ui.cjs"), ("build",), BROWSER),
    Module("visual-ui", "以图搜图界面", UI, "粘贴、搜索范围、错误和重试",
           ("node", "tests/visual_ui.cjs"), ("build",), BROWSER),
    Module("vision", "人脸与语义搜索", REAL_GROUP, "浏览器核对真实人物、语义搜索与模型管理",
           ("node", "tests/vision.cjs", "{portrait}", "{cat}"), ("build",), HEAVY_UI,
           ("fixtures", "faces", "clip"), timeout=1200),
    api("video-models", "视频分析", REAL_GROUP, "解码、文字、人脸、场景和语义逐帧分析",
        "video", "--models", resources=MODEL, assets=VIDEO, covers=("video",)),
    api("video-portrait", "视频人物识别", REAL_GROUP, "视频分析并验证人物跨空间命中",
        "video", "--models", "--portrait", "{portrait}", resources=MODEL, assets=(*VIDEO, "fixtures"),
        covers=("video", "video-models")),
    api("visual-models", "以图搜图 · 真实视频", REAL_GROUP, "20 秒样片、关键帧语义与时间定位",
        "visual", "--models", resources=MODEL, assets=("ffmpeg", "clip"), covers=("visual",)),
    Module("visual-playback", "搜索与视频播放", REAL_GROUP, "浏览器粘贴截图并跳转到真实视频画面",
           ("node", "tests/visual_ui.cjs", "--real"), ("build",), HEAVY_UI, ("ffmpeg",), covers=("visual-ui",)),
    Module("speech", "语音模型", REAL_GROUP, "加载模型并转写生成的静音样本，不测试识别准确率",
           ("{whisper}", "-m", "{model}", "-ng", "-t", "2", "-np", "-f", "{silence}"),
           resources=MODEL, assets=("speech",)),
    api("webdav", "WebDAV 备份", REAL_GROUP, "仅使用本机回环服务", "remote_webdav", assets=("rclone",)),
    Module("decode", "视频解码器", REAL_GROUP, "Rust 真实解码、抽帧边界与清理",
           ("cargo", "test", "--", "--ignored", "video::tests::real_visual_scan", "video::tests::real_decoding"),
           resources=("cargo", "inference"), assets=("ffmpeg",), timeout=5400),
)
BY_ID = {item.id: item for item in MODULES}
if len(BY_ID) != len(MODULES):
    raise ValueError("测试模块标识重复")


def catalog():
    return [dict(id=m.id, label=m.label, group=m.group, description=m.description,
                 requires=list(m.requires), covers=list(m.covers),
                 assets=list(parts((m,)))) for m in MODULES]


def select(ids):
    """Validate before starting work. Keep catalogue order even on retry."""
    if not ids or any(not isinstance(i, str) or i not in BY_ID for i in ids):
        raise ValueError("请选择有效的测试模块，运行 test --list 查看清单")
    wanted = set(ids)
    wanted.difference_update({other for key in wanted for other in BY_ID[key].covers})
    todo = list(wanted)
    while todo:
        for dep in BY_ID[todo.pop()].requires:
            if dep not in wanted:
                wanted.add(dep)
                todo.append(dep)
    return tuple(m for m in MODULES if m.id in wanted)


EXTRAS = {"media": ("video-models", "visual-models", "visual-playback"),
          "vision": ("vision", "video-portrait"),
          "webdav": ("webdav",),
          "all": tuple(m.id for m in MODULES if m.group == REAL_GROUP and m.id != "decode")}


def materials(modules):
    return tuple(dict.fromkeys(asset for m in modules for asset in m.assets))


def preset(ui, real, full):
    ids = [m.id for m in MODULES if m.group != REAL_GROUP and (ui or m.group != UI)]
    if real:
        ids.extend(EXTRAS[real])
    if full:
        ids.append("decode")
    return select(ids)


def parts(modules):
    selected = []
    if any("cargo" in m.resources for m in modules):
        selected.extend(("rust", "cargo"))
    if any("browser" in m.resources for m in modules):
        selected.extend(("node", "playwright", "browser"))
    return (*selected, *materials(modules))


def record_results(root, rows):
    failed = [row["id"] for row in rows if row["status"] in ("failed", "blocked")]
    save_json(directory(root, ".work", create=True) / "last-test.json", {"failed": failed})


def retry_ids(root):
    # Read identifiers only. Commands and prerequisites always come from this checkout.
    last = load(directory(root, ".work") / "last-test.json")
    if last is None:
        raise ValueError("没有可重试的模块测试记录")
    ids = last.get("failed")
    if not isinstance(ids, list):
        raise ValueError("模块测试记录损坏，请重新选择模块")
    if not ids:
        raise ValueError("最近一次模块测试没有失败或被阻塞的项目")
    select(ids)
    return ids


def tasks(modules, env, base, offline, problems=None):
    from . import environment, runner
    paths = {"portrait": base / "astronaut.png", "cat": base / "chelsea.png",
             "whisper": base / "helpers" / ("whisper-cli.exe" if os.name == "nt" else "whisper-cli"),
             "model": base / "helpers/ggml-base.bin", "silence": base / "silence.wav"}
    result = []
    for m in modules:
        cmd = [value.format(**paths) for value in m.command]
        if cmd[0] == "cargo" and cmd[1] != "fmt":
            cmd[2:2] = ["--release", "--locked"] + (["--offline"] if offline else [])
        issue = (problems or {}).get(m.id, "")
        if not issue and cmd[0] in ("cargo", "node"):
            try:
                cmd[0] = environment.executable(env, cmd[0])
            except FileNotFoundError as exc:
                # Windows resolves the program before the scheduler starts the task.
                issue = str(exc)
        result.append(runner.Task(m.id, m.label, cmd, m.requires, m.resources, m.timeout, issue))
    return result
