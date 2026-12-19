"""Synthetic tools exercise selection and boundaries even without a Mac."""
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

from tools.repository import apple_tools
from tools.repository.paths import directory


class AppleToolTests(unittest.TestCase):
    def setUp(self):
        work = directory(Path(__file__).resolve().parents[2], ".work", create=True)
        temp = tempfile.TemporaryDirectory(dir=work)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.input = self.root / "CLT"
        self.output = self.root / "移植 工具"
        self.output.mkdir()
        for item in apple_tools.TOOLS:
            self.write("bin/" + item)
        for item in apple_tools.LIBRARIES:
            self.write("lib/" + item)
        self.write("lib/clang/21/include/stddef.h")
        self.write("lib/clang/21/lib/darwin/libclang_rt.osx.a")
        self.env = {"PATH": str(self.root), "TMPDIR": str(self.root)}

    def write(self, name):
        file = self.input / "usr" / name
        file.parent.mkdir(exist_ok=True, parents=True)
        file.write_text(name)
        file.chmod(0o755)
        return file

    def collect(self):
        with patch.object(apple_tools, "_probe", side_effect=["Apple clang version 21.0.0",
                          str(self.input / "usr/lib/clang/21")]):
            return apple_tools.collect(self.output, self.input, self.env)

    def test_copy_uses_allowlist_and_materializes_aliases(self):
        self.write("bin/token")
        self.write("share/git-core/gitconfig")
        if os.name != "nt":
            (self.input / "usr/bin/cc").symlink_to("clang")
        self.assertEqual(self.collect()["version"], "21.0.0")
        self.assertFalse((self.output / "usr/bin/token").exists())
        self.assertFalse((self.output / "usr/share/git-core/gitconfig").exists())
        self.assertEqual((self.output / "usr/bin/cc").read_text(), "bin/clang")
        self.assertFalse(any(p.is_symlink() for p in self.output.rglob("*")))

    @unittest.skipIf(os.name == "nt", "Apple 安装目录链接")
    def test_external_tool_and_header_are_rejected(self):
        secret = self.root / "secret"
        secret.write_bytes(b"outside")
        (self.input / "usr/lib/clang/21/include/leak.h").symlink_to(secret)
        with self.assertRaises(ValueError):
            self.collect()
        self.assertFalse((self.output / "usr/lib/clang/21/include/leak.h").exists())

    def test_rejects_damaged_tool_without_system_fallback(self):
        self.collect()
        (self.output / "usr/bin/ld").unlink()
        with self.assertRaisesRegex(ValueError, "ld"):
            apple_tools.bind_tools(self.output, self.env, "aarch64-apple-darwin")

    def test_package_replaces_inherited_compiler_and_linker(self):
        self.collect()
        self.env.update(CC="outside", CC_aarch64_apple_darwin="outside",
                        CFLAGS="-isysroot /outside", CPATH="outside", LIBCLANG_PATH="outside",
                        CARGO_TARGET_AARCH64_APPLE_DARWIN_LINKER="outside", CXXFLAGS="-Ioutside")
        apple_tools.bind_tools(self.output, self.env, "aarch64-apple-darwin")
        for key in ("CC", "CXX", "AR", "RANLIB", "CARGO_TARGET_AARCH64_APPLE_DARWIN_LINKER"):
            self.assertEqual(Path(self.env[key]).parent, self.output / "usr/bin")
        self.assertEqual(Path(self.env["LIBCLANG_PATH"]), self.output / "usr/lib")
        self.assertEqual(Path(self.env["PATH"].split(os.pathsep)[0]), self.output / "usr/bin")
        self.assertNotIn("outside", str(self.env))

    def test_compiler_warning_is_not_proof_of_the_selected_sdk_or_linker(self):
        sdk = self.output / "MacOSX.sdk"
        linker = self.output / "usr/bin/ld"
        paths = {"clt": self.output}
        self.env.update(SDKROOT=str(sdk), CXX="clang++")
        compile_line = f'"clang++" -cc1 -isysroot "{sdk}"'
        link_line = f'"{linker}" -syslibroot "{sdk}"'
        trace = f"{compile_line}\n{link_line}"
        with patch.object(apple_tools, "_probe", return_value=trace):
            apple_tools.check(self.env, paths)
        for wrong in (trace.replace("-isysroot", "-I"), trace.replace("-syslibroot", "-L"),
                      trace.replace(str(linker), "/usr/bin/ld")):
            with self.subTest(wrong=wrong), patch.object(apple_tools, "_probe",
                    return_value=f"warning: ignored {sdk} and {linker}\n{wrong}"), self.assertRaises(ValueError):
                apple_tools.check(self.env, paths)

    def test_packaged_tools_do_not_ask_system_xcrun_for_build_settings(self):
        self.collect()
        paths = {"clt": self.output, "macos-sdk": self.root}
        with patch("tools.repository.apple_sdk.version", return_value="27.3"), \
                patch.object(apple_tools, "program_path", return_value="rustc"), \
                patch.object(apple_tools, "_probe", return_value="MACOSX_DEPLOYMENT_TARGET=11.0") as probe:
            apple_tools.bind(paths, self.env, "aarch64-apple-darwin")
            probe.assert_called_once_with(self.env, "rustc", "--print", "deployment-target")
            self.assertEqual(self.env["MACOSX_DEPLOYMENT_TARGET"], "11.0")
            self.assertEqual(self.env["SDKROOT"], str(self.root / "MacOSX.sdk"))
            self.assertEqual(self.env["CLOUD_DRIVE_SDK_VERSION"], "27.3")
            probe.reset_mock()
            apple_tools.bind({"clt": self.output}, self.env, "aarch64-apple-darwin", build=False)
            probe.assert_not_called()
