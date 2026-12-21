"""Stage only requested real materials, once, before any test can read them."""
from http.client import HTTPException
import os
from pathlib import Path
import shutil
import tempfile
from urllib.request import urlopen
import wave

from . import assets, suites
from .paths import digest, directory, validate


SAMPLE_URL = "https://raw.githubusercontent.com/scikit-image/scikit-image/v0.25.2/skimage/data/"
SAMPLE_DIGESTS = {
    "astronaut.png": "88431cd9653ccd539741b555fb0a46b61558b301d4110412b5bc28b5e3ea6cb5",
    "chelsea.png": "596aa1e7cb875eb79f437e310381d26b338a81c2da23439704a73c4651e8c4bb",
}


def fixtures(root, dest, offline):
    """Use only the two published samples, even when supplied locally."""
    cache = directory(root, ".work", "vision", create=not offline)
    for name, expected in SAMPLE_DIGESTS.items():
        path = cache / name
        if not validate(path, False):
            if offline:
                raise ValueError(f"缺少样本 {path}，请联网后去掉 --offline 重试")
            url = SAMPLE_URL + name
            print(f"正在获取测试样本 {name}", flush=True)
            with tempfile.TemporaryDirectory(dir=cache) as temp:
                download = Path(temp) / name
                try:
                    with urlopen(url, timeout=60) as response:
                        if response.geturl() != url:
                            raise ValueError(f"测试样本 {name} 下载地址异常")
                        download.write_bytes(response.read(2 * 1024**2))
                except (OSError, HTTPException) as exc:
                    raise ValueError(f"测试样本 {name} 下载失败，请重试。{exc}") from exc
                if digest(download) != expected:
                    raise ValueError(f"测试样本 {name} 的 SHA-256 不符")
                os.replace(download, path)
        if digest(path) != expected:
            raise ValueError(f"样本 {path} 的 SHA-256 不符，请移走后重试")
        shutil.copy(path, dest / name)


def stage(root, env, args, base, modules, *, strict=True):
    parts = suites.materials(modules)
    # Local selection can still exercise unrelated modules. Full and release
    # preflight must succeed before cleaning any compilation outputs.
    missing = {}
    for part in parts:
        try:
            if part == "fixtures":
                fixtures(root, base, args.offline)
            else:
                assets.stage(root, env, part, base, offline=args.offline, cache=True)
        except (OSError, ValueError) as exc:
            if strict:
                raise
            missing[part] = str(exc)
    if any(key in parts for key in ("ffmpeg", "faces", "clip")):
        env["CLOUD_DRIVE_TEST_ASSETS"] = str(base)
    if any(m.id == "vision" for m in modules):
        env["ENGINE"] = "chromium"
    if "rclone" in parts:
        executable = "rclone.exe" if os.name == "nt" else "rclone"
        env["CLOUD_DRIVE_TEST_RCLONE"] = str(base / "helpers" / executable)
    if "speech" in parts and not {"speech", "whisper"}.intersection(missing):
        # Load the CPU model without recording or importing anyone's voice.
        with wave.open(str(base / "silence.wav"), "wb") as output:
            output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            output.writeframes(bytes(32000))
    return {m.id: " · ".join(missing[key] for key in m.assets if key in missing)
            for m in modules if missing.keys() & set(m.assets)}
