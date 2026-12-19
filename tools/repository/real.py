"""Optional integration suites share one explicitly staged set of test resources."""
import os
from pathlib import Path
import sys

from . import assets, profiles


def commands(root, env, args, base: Path) -> list[list[str]]:
    if not args.real:
        return []
    if args.real not in profiles.REAL:
        raise ValueError("真实材料测试请选择 media、vision、webdav 或 all")
    media = args.real in ("media", "all")
    vision = args.real in ("vision", "all")
    webdav = args.real in ("webdav", "all")

    assets.stage(root, env, args, profiles.REAL[args.real], base)

    python = [sys.executable, "-B"]
    result = []
    if media or vision:
        env["CLOUD_DRIVE_TEST_ASSETS"] = str(base)
        # The portrait scenario is an extra step inside the same video test.
        video = [*python, "tests/video.py"]
        if media:
            video.append("--models")
        if vision:
            env["ENGINE"] = "chromium"
            portrait, cat = [str(base / filename) for filename in assets.SAMPLES]
            video.extend(["--portrait", portrait])
            result.append(["node", "tests/vision.cjs", portrait, cat])
        result.append(video)
        if media:
            result.extend([[*python, "tests/visual.py", "--models"],
                           ["node", "tests/visual_ui.cjs", "--real"]])
    if webdav:
        executable = "rclone.exe" if os.name == "nt" else "rclone"
        env["CLOUD_DRIVE_TEST_RCLONE"] = str(base / "helpers" / executable)
        result.append([*python, "tests/remote_webdav.py"])
    return result
