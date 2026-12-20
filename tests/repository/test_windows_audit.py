"""Synthetic FileTracker logs keep the Windows audit testable on other hosts."""
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools.repository import packages
from tools.repository.paths import directory


ROOT = Path(__file__).resolve().parents[2]


class WindowsAuditTests(unittest.TestCase):
    def setUp(self):
        with patch.object(sys, "path", sys.path.copy()):
            module = runpy.run_path(str(ROOT / "tests/windows_isolated.py"))
        self.reads, self.audit = module["reads"], module["audit"]
        temp = tempfile.TemporaryDirectory(dir=directory(ROOT, ".work", create=True))
        self.addCleanup(temp.cleanup)
        self.logs = Path(temp.name)

    def log(self, tool, *lines):
        (self.logs / f"python-{tool}.read.1.tlog").write_text("\n".join(lines), encoding="utf-16")

    def test_command_arguments_are_not_reads_and_extended_paths_are_checked(self):
        kits = r"C:\Windows Kits\10"
        header = kits + r"\Include\um\Windows.h"
        self.log("cl", "#Command: cl.exe " + header)
        self.assertEqual(list(self.reads(self.logs, [kits])), [])
        self.log("cl", "\\\\?\\" + header.lower())
        with self.assertRaisesRegex(ValueError, "本机来源"):
            list(self.reads(self.logs, [kits]))

    def test_build_requires_the_application_linker_to_read_the_selected_sdk(self):
        sources = {"windows-sdk": "c" * 64, "rust": "d" * 64}
        sdk = str(packages.deployment(ROOT, sources["windows-sdk"]) / "windows-sdk")
        std = str(packages.deployment(ROOT, sources["rust"]) / "rust") + r"\lib\libstd-abc.rlib"
        kernel = sdk + r"\Lib\um\x64\kernel32.lib"
        ucrt = sdk + r"\Lib\ucrt\x64\ucrt.lib"
        self.log("rc", r"C:\src\probe.rc")
        self.log("cl", sdk + r"\Include\um\windows.h", sdk + r"\Include\ucrt\stdio.h")
        self.log("link", r"C:\src\probe.obj", kernel, ucrt)
        self.log("rustc-link", std, kernel, ucrt)
        self.log("cargo-rustc.1-link", std, kernel, ucrt)
        self.log("cargo-rustc.2-link", std, kernel, r"C:\src\cloud_drive.abc.o")
        with self.assertRaisesRegex(ValueError, "项目链接"):
            self.audit(self.logs, [], sources, "build")
        self.log("cargo-rustc.2-link", std, kernel, ucrt, r"C:\src\cloud_drive.abc.o")
        self.audit(self.logs, [], sources, "build")

    def test_packaged_msvc_requires_its_compiler_headers_and_runtime_at_each_link(self):
        sources = {"windows-sdk": "c" * 64, "rust": "d" * 64, "msvc": "e" * 64}
        sdk = str(packages.deployment(ROOT, sources["windows-sdk"]) / "windows-sdk")
        std = str(packages.deployment(ROOT, sources["rust"]) / "rust") + r"\lib\libstd-abc.rlib"
        vc = str(packages.deployment(ROOT, sources["msvc"]) / "msvc") + r"\VC\Tools\MSVC\14.52.37025"
        local = r"C:\Program Files\Visual Studio\VC"
        cl = f'#Command: "{vc}\\bin\\Hostx64\\x64\\cl.exe" /c probe.cpp'
        linker = f'#Command: "{vc}\\bin\\Hostx64\\x64\\link.exe" /nologo'
        headers = [sdk + r"\Include\um\windows.h", sdk + r"\Include\ucrt\stdio.h", vc + r"\include\vector"]
        libs = [sdk + r"\Lib\um\x64\kernel32.lib", sdk + r"\Lib\ucrt\x64\ucrt.lib"]
        self.log("rc", r"C:\src\probe.rc")
        self.log("cl", cl, *headers)
        self.log("link", linker, *libs, r"C:\src\probe.obj", vc + r"\lib\x64\msvcrt.lib")
        self.log("rustc.123-link", linker, *libs, std, vc + r"\lib\x64\msvcrt.lib")
        final = [*libs, std, r"C:\src\cloud_drive.abc.o"]
        self.log("cargo-rustc.456-link", linker, *final)
        with self.assertRaisesRegex(ValueError, "vcruntime.h"):
            self.audit(self.logs, [local], sources, "doctor")
        self.log("cl", cl, *headers, vc + r"\include\vcruntime.h")
        with self.assertRaisesRegex(ValueError, "libcmt.lib"):
            self.audit(self.logs, [local], sources, "doctor")
        self.log("link", linker, *libs, r"C:\src\probe.obj", vc + r"\lib\x64\libcmt.lib")
        self.audit(self.logs, [local], sources, "doctor")
        with self.assertRaisesRegex(ValueError, "项目链接"):
            self.audit(self.logs, [local], sources, "build")
        self.log("cargo-rustc.456-link", linker, *final, vc + r"\lib\x64\msvcrt.lib")
        self.audit(self.logs, [local], sources, "build")
        self.log("rustc", local + r"\Auxiliary\Build\Microsoft.VCToolsVersion.default.txt")
        with self.assertRaisesRegex(ValueError, "本机来源"):
            self.audit(self.logs, [local], sources, "build")
        self.log("rustc", f'#Command: "{local}\\bin\\link.exe" /nologo')
        with self.assertRaisesRegex(ValueError, "本机来源"):
            self.audit(self.logs, [local], sources, "build")
