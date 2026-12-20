"""Collect x64 build files for the license holder's own build devices."""
from pathlib import Path
import re
import stat

from . import collect as materials, windows_sdk
from .paths import directory, validate


ROOT = ("VC", "Tools", "MSVC")
BIN = windows_sdk.BIN
SUBTREES = (BIN, "include", "lib/x64")
LANGUAGE = ("clui.dll", "linkui.dll", "cvtresui.dll")
VS_NOTICES = ("ThirdPartyNotices.txt", "Redist.txt")
TOOLSET_NOTICES = (*VS_NOTICES, "LICENSE.txt")
# Native x64, desktop CRT and STL names from Microsoft.VC.14.52.CRT.Headers.base
# (VSIX manifest.json). Header extensions alone miss vector and admit private.h.
# Keep a reviewed list, independent of installer caches and source-supplied lists.
REVIEWED_VERSION = "14.52.37025"
HEADERS = frozenset("""
__msvc_all_public_headers.hpp __msvc_bit_utils.hpp __msvc_chrono.hpp __msvc_cxx_stdatomic.hpp
__msvc_doom_core.hpp __msvc_filebuf.hpp __msvc_format_ucd_tables.hpp __msvc_formatter.hpp
__msvc_heap_algorithms.hpp __msvc_int128.hpp __msvc_inttypes.hpp __msvc_iter_core.hpp
__msvc_math.hpp __msvc_minmax.hpp __msvc_ostream.hpp __msvc_print.hpp __msvc_ranges_to.hpp
__msvc_ranges_tuple_formatter.hpp __msvc_sanitizer_annotate_container.hpp __msvc_stdlib.hpp
__msvc_string_view.hpp __msvc_system_error_abi.hpp __msvc_threads_core.hpp __msvc_tzdb.hpp
__msvc_xlocinfo_types.hpp agents.h agile.h algorithm ammintrin.h any array atomic barrier bit
bitset cassert castguard.h ccomplex cctype cerrno cfenv cfguard.h cfloat charconv chrono cinttypes
ciso646 climits clocale cmath codecvt collection.h comdef.h comdefsp.h comip.h compare complex
comutil.h concepts concrt.h concrtrm.h concurrencysal.h concurrent_priority_queue.h
concurrent_queue.h concurrent_unordered_map.h concurrent_unordered_set.h concurrent_vector.h
condition_variable coroutine crtdefs.h crtversion.h csetjmp csignal cstdalign cstdarg cstdbool
cstddef cstdint cstdio cstdlib cstring ctgmath ctime cuchar cwchar cwctype delayimp.h deque
dloadsup.h dvec.h eh.h ehdata.h ehdata4.h ehdata4_export.h ehdata_forceinclude.h ehdata_values.h
emmintrin.h exception excpt.h execution expected filesystem flat_map flat_set format forward_list
fstream functional future fvec.h gcroot.h generator immintrin.h initializer_list
internal_concurrent_hash.h internal_split_ordered_list.h intrin.h intrin0.h intrin0.inl.h
invkprxy.h iomanip ios iosfwd iostream isa_availability.h iso646.h istream iterator ivec.h latch
limits limits.h list locale map mdspan memory memory_resource mm3dnow.h mmintrin.h mutex new
nmmintrin.h numbers numeric omp.h omp_llvm.h optional ostream pmmintrin.h ppl.h pplawait.h
pplcancellation_token.h pplinterface.h ppltasks.h ppltaskscheduler.h pplwin.h print queue random
ranges ratio regex rtcapi.h rttidata.h sal.h scoped_allocator semaphore set setjmp.h setjmpex.h
shared_mutex smmintrin.h source_location span spanstream srv.h sstream stack stacktrace stdarg.h
stdatomic.h stdbool.h stdexcept stdfloat stdint.h stop_token streambuf string string_view
strstream syncstream system_error thread threads.h tmmintrin.h tuple type_traits typeindex
typeinfo unordered_map unordered_set use_ansi.h utility vadefs.h valarray varargs.h variant
vcclr.h vccorlib.h vcruntime.h vcruntime_c11_atomic_support.h vcruntime_c11_stdatomic.h
vcruntime_exception.h vcruntime_new.h vcruntime_new_debug.h vcruntime_startup.h vcruntime_string.h
vcruntime_typeinfo.h vector version wmmintrin.h xatomic.h xatomic_wait.h xbit_ops.h xcall_once.h
xcharconv.h xcharconv_ryu.h xcharconv_ryu_tables.h xcharconv_tables.h xerrc.h xfacet
xfilesystem_abi.h xhash xiosbase xkeycheck.h xlocale xlocbuf xlocinfo xlocmes xlocmon xlocnum
xloctime xmemory xmmintrin.h xnode_handle.h xpolymorphic_allocator.h xsmf_control.h xstring
xthreads.h xtimec.h xtr1common xtree xutility ymath.h yvals.h yvals_core.h zmmintrin.h
""".split())
# This directory precedes the SDK, Rust and Node in the child PATH.
OTHER_TOOLS = {"rc", "mt", "rustc", "rustdoc", "rustfmt", "cargo", "cargo-clippy",
               "cargo-fmt", "clippy-driver", "node", "git", "python", "python3"}
# Check the compiler passes and adjacent DLLs explicitly. A missing runtime
# could otherwise be satisfied by System32 or by a different developer shell.
REQUIRED = [f"{BIN}/{name}" for name in (
    "c1.dll", "c1xx.dll", "c2.dll", "math.dll", "msobj140.dll", "mspdbcore.dll",
    "mspdbsrv.exe", "ml64.exe", "msvcdis140.dll", "pgodb140.dll", "tbbmalloc.dll",
    "msvcp140.dll", "msvcp140_1.dll", "msvcp140_atomic_wait.dll",
    "vcruntime140.dll", "vcruntime140_1.dll",
)] + ["include/iostream", "lib/x64/libcpmt.lib", "lib/x64/libvcruntime.lib", "lib/x64/oldnames.lib"]
# In addition to the required compiler passes and static CRT, allow desktop
# import libraries and their debug variants. No PDBs, Store, ASAN or telemetry.
APPROVED = {f"include/{name}" for name in HEADERS}
APPROVED.update(f"lib/x64/{name}.lib" for name in (
    "libcmtd", "libcpmtd", "libcpmt1", "libcpmtd0", "libcpmtd1", "libvcruntimed",
    "msvcrt", "msvcrtd", "msvcprt", "msvcprtd", "vcruntimed", "delayimp", "legacy_stdio_definitions"))
APPROVED.update(f"{BIN.lower()}/{name}.dll" for name in (
    "mspdb140", "mspdbst", "msvcp140_2", "msvcp140_codecvt_ids", "vcruntime140_threads"))
NOTICE = """MSVC x64 · 仅限授权的构建设备使用，请先核对适用的 Visual Studio 许可。
限许可允许的编译、构建、验证及构建过程中的测试。请勿公开、转交第三方或随应用分发。
保留微软及第三方声明。Windows SDK 另有许可。适用条款以实际产品和版本为准。
https://visualstudio.microsoft.com/license-terms/
https://visualstudio.microsoft.com/license-terms/vs2026-ga-community/
https://visualstudio.microsoft.com/license-terms/vs2026-ga-diagnostic-buildtools/
"""


def _language(tools):
    # The locale is installation-specific. Require a complete set in one locale.
    for locale in sorted(tools.iterdir()):
        files = [locale / name for name in LANGUAGE]
        if locale.name.isdecimal() and validate(locale, True) and all(validate(p, False) for p in files):
            return files
    raise ValueError("MSVC x64 缺少配套语言文件 clui.dll、linkui.dll 或 cvtresui.dll")


def _check(vc):
    if not re.fullmatch(r"14\.[0-9]+\.[0-9]+", vc.name) or not validate(vc, True):
        raise ValueError("请选择 MSVC 14.x.y 版本目录，例如 VC/Tools/MSVC/14.52.37025")
    names = [*windows_sdk.VC_FILES, *REQUIRED]
    windows_sdk.check_layout(vc, names, "MSVC x64")
    tools = vc / BIN
    for item in tools.iterdir():
        if item.suffix.lower() in (".exe", ".bat", ".com", ".cmd") and item.stem.lower() in OTHER_TOOLS:
            raise ValueError(f"MSVC 目录有与其他工具同名的程序 {item.name}")
    files = [vc / name for name in names] + _language(tools)
    for file in files:
        windows_sdk.check_native_file(file, "MSVC")
    return files


def packaged_root(base):
    """Never use a machine-wide fallback or pick the newest of several roots."""
    if not validate(base, True):
        raise ValueError("缺少 msvc 组件目录")
    folder = directory(base, *ROOT)
    versions = list(folder.iterdir()) if folder.exists() else []
    if len(versions) != 1:
        raise ValueError("msvc 组件必须只包含一个工具组版本")
    _check(versions[0])
    return versions[0]


def verify_package(base, info):
    vc = packaged_root(base)
    if info.get("version") != vc.name:
        raise ValueError("msvc 清单版本与实际工具组目录不一致")
    if not validate(base / "MSVC.txt", False) or not (base / "MSVC.txt").stat().st_size:
        raise ValueError("msvc 组件缺少使用说明 MSVC.txt")
    return vc


def installation_root(vc):
    """Only a standard VC/Tools/MSVC/<version> layout identifies a VS instance."""
    if not vc.is_absolute() or tuple(p.lower() for p in vc.parts[-4:-1]) != ("vc", "tools", "msvc"):
        return None
    vs = vc.parents[3]
    if vs == Path(vs.anchor) or not validate(vs, True):
        return None
    directory(vs, *vc.parts[-4:-1])
    return vs


def _notices(vc, discover):
    for name in TOOLSET_NOTICES:
        if validate(vc / name, False):
            yield vc / name, Path("Licenses") / name
    # Only VS Installer discovery authorizes collecting notices outside the toolset.
    vs = installation_root(vc) if discover else None
    if not vs:
        return
    licenses = directory(vs, "Licenses")
    if licenses.exists():
        for locale in licenses.iterdir():
            if locale.name.isdecimal() and validate(locale, True):
                for name in VS_NOTICES:
                    if validate(locale / name, False):
                        yield locale / name, Path("Licenses") / locale.name / name


def extra_files(index):
    """Compare the original package paths with the scope of a fresh collection."""
    prefix = "/".join((*ROOT, REVIEWED_VERSION)) + "/"
    allowed = {"MSVC.txt", *("Licenses/" + name for name in TOOLSET_NOTICES)}
    allowed.update(prefix + name for name in (*windows_sdk.VC_FILES, *REQUIRED, *APPROVED))
    tools = prefix + BIN + "/"
    locales = set()
    for path in index:
        parts = path.split("/")
        if (len(parts) == 3 and parts[0] == "Licenses" and parts[1].isdecimal()
                and parts[2] in VS_NOTICES):
            allowed.add(path)
        if path.startswith(tools):
            locale = path[len(tools):].partition("/")[0]
            if locale.isdecimal():
                locales.add(locale)
    # _language selects only the first complete locale, even on multilingual hosts.
    for locale in sorted(locales):
        files = {tools + locale + "/" + name for name in LANGUAGE}
        if files.issubset(index):
            allowed.update(files)
            break
    allowed = {name.lower() for name in allowed}
    return {name: info["size"] for name, info in index.items() if name.lower() not in allowed}


def _plan(vc, discover):
    """Decide what may leave this machine before writing the first file."""
    if vc.name != REVIEWED_VERSION:
        raise ValueError(f"MSVC 版本目录 {vc.name} 尚未验证采集清单，仅支持 {REVIEWED_VERSION}。"
                         "可用 build --profile system 在本机构建，或用 --profile 环境ID 选择已验证的包")
    target = Path(*ROOT, vc.name)
    files = {item: target / item.relative_to(vc) for item in _check(vc)}
    for subtree in SUBTREES:
        # Never descend into unrelated trees, even if they look like headers.
        for item in sorted((vc / subtree).iterdir()):
            if item in files:
                continue
            if item.name.startswith("."):
                raise ValueError(f"MSVC 工具目录含隐藏文件，请先核对来源 {item}")
            relative = item.relative_to(vc)
            if relative.as_posix().lower() not in APPROVED:
                validate(item, stat.S_ISDIR(item.lstat().st_mode))
            elif validate(item, False):
                windows_sdk.check_native_file(item, "MSVC")
                files[item] = target / relative
    # Existing packages keep their original validation contract. New exports
    # must include the entire reviewed header set, even for extensionless files.
    included = {item.name.lower() for item in files if item.parent == vc / "include"}
    missing = sorted(HEADERS - included)
    if missing:
        raise ValueError(f"MSVC {vc.name} 缺少 include/{missing[0]}，请修复此工具组后再提取")
    notices = dict(_notices(vc, discover))
    files.update(notices)
    size = 0
    for item in files:
        info = item.lstat()
        if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_HIDDEN:
            raise ValueError(f"MSVC 采集范围含隐藏文件，请先核对来源 {item}")
        size += info.st_size
    print(f"MSVC x64 · {vc} · 仅采集 {'、'.join(SUBTREES)} 内清单指定的文件")
    print("声明来源 · " + ("、".join(map(str, notices)) or "未发现随附声明"))
    print(f"将读取 {len(files)} 个文件，共 {size} 字节，另附使用说明 MSVC.txt。"
          "相对路径见包内 contents.json", flush=True)
    return files


def collect(dest, source, env):
    print(NOTICE, flush=True)
    vc = windows_sdk.msvc_root(env) if source is None else Path(source).absolute()
    if (".." in vc.parts or dest.absolute().is_relative_to(vc)
            or not validate(dest, True) or any(dest.iterdir())):
        raise ValueError("请核对 MSVC 来源路径并使用空的暂存目录")
    directory(Path(vc.anchor), *vc.parts[1:])
    files = _plan(vc, source is None and not env.get("VCTOOLSINSTALLDIR"))
    (dest / "MSVC.txt").write_text(NOTICE, encoding="utf-8")
    for item, relative in files.items():
        materials._copy(item, dest / relative)
    info = {"version": vc.name}
    verify_package(dest, info)
    return info
