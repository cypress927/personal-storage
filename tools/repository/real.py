"""Stage only requested real materials, once, before any test can read them."""
import os
import wave

from . import assets, suites


def stage(root, env, args, base, modules, *, strict=True):
    parts = suites.materials(modules)
    if not parts:
        return {}
    # Local selection can still exercise unrelated modules. Full and release
    # preflight must succeed before cleaning any compilation outputs.
    missing = {}
    assets.stage(root, env, args, parts, base, problems=None if strict else missing)
    if any(key in parts for key in ("ffmpeg", "faces", "clip")):
        env["CLOUD_DRIVE_TEST_ASSETS"] = str(base)
    if any(m.id == "vision" for m in modules):
        env["ENGINE"] = "chromium"
    if "rclone" in parts:
        executable = "rclone.exe" if os.name == "nt" else "rclone"
        env["CLOUD_DRIVE_TEST_RCLONE"] = str(base / "helpers" / executable)
    if "speech" in parts and "speech" not in missing:
        # Load the CPU model without recording or importing anyone's voice.
        with wave.open(str(base / "silence.wav"), "wb") as output:
            output.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            output.writeframes(bytes(32000))
    return {m.id: " · ".join(missing[key] for key in m.assets if key in missing)
            for m in modules if missing.keys() & set(m.assets)}
