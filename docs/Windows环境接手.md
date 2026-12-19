# Windows 环境接手 · 2026-12-20

分支 `codex/repository-environments`，设计起点 `07fc0d5`，核心实现 `21b6bae`。请使用该分支最新提交，`25bc359` 完成逐项选择、Rust 提取策略和 Windows 环境变量修正。其后增加了 macOS 可选原生组件和独立验证脚本。先看 [AGENTS.md](../AGENTS.md)、[构建用法](构建.md)、[进度](仓库环境改造进度.md) 和 [设计基线](仓库环境与离线资源.md)。工作从本页第三节继续。

## 1. 哪些事情还没有得到证明

用户希望在脚本里决定导出哪些资源，Rust 默认从本机提取，目标机器无需安装 Rust，尽量减少对全局工具和联网下载的依赖。还希望知道能否把 Windows SDK 一起带走。Git 只托管源码、脚本、版本锁、校验信息和说明。不要向 Git 提交资源或个人环境，也不要对实际网盘做测试。

当前 Mac 上已跑通本机 Rust 提取及对应完整官方包这两条路径，详见进度。默认提取只读 rustc 所在 sysroot 的组件清单，拒绝缺件和链接。接收端在 `.work/environments/` 展开并直接调用。方案内 `rust` 是一整组，`cargo` 专指依赖源码，`v8` 是独立静态库。目前 Windows SDK 与 MSVC 只记录环境信息，未实现已安装 SDK 的提取、激活或重新安装。Windows 和 Linux 原生回归均待实测，旧版针对 Windows 的 Rust 交叉检查不代表本次脚本通过。

这里的 SDK 特指 Windows Kits 的头文件、导入库、UCRT 及工具。C/C++ 编译器、链接器、库管理器、MSVC 标准库和运行库是另一组需求。只有 SDK 无法单独完成当前 `x86_64-pc-windows-msvc` 目标的构建。请分别说明是否仍需安装这两组工具。Windows 上的 Python 和系统本身仍是前提。

### Mac 上已经验证了什么

macOS arm64 已在禁止读取系统 CLT、默认位置 Xcode 和执行系统开发命令的条件下，使用普通包加 `clt`、`macos-sdk` 补充包，从零编译并通过 `verify --real all --offline`。入口为独立 Python 3.12.16。Mac 包是本机材料，不会随 Git 到达 Windows。Windows 上普通包导出预设也不会新增 Apple 选项。此结论仅适用于[记录的 Mac 组合](仓库环境改造进度.md)。

可参考这几处实现，按 Windows 实测调整。

- `profiles.native_parts()` 给出当前平台构建需要的组件，`available_components()` 决定菜单和命令帮助。`SCOPES` 只用于导出预设。若增加平台组件，同时更新旧方案的本机默认值、`--set` 和 `--input` 的合法范围、平台检查及报告来源。注意只测 SDK、只测工具和两者同时使用三种组合。
- 对照[原生工具](../tools/repository/apple_tools.py)、[SDK 包内边界](../tools/repository/apple_sdk.py)及 `environment.bind_build`。分开采集、激活和链接预检，显式选择包后若关键文件缺失必须停止。Windows 的联接、重解析点、DLL 搜索和 PATH 处理需要单独验证。
- [隔离实验](../tests/macos_isolated.py)是 Mac 专用。Windows 先按第 3 节建立本机基线，再用干净的 Windows 实例或受限进程检查实际编译、链接和运行依赖。先证明原开发工具确实不可访问，再给出免安装结论。普通 PowerShell 中只清 PATH 可能仍被注册表或其他安装发现机制影响。

## 2. 确认代码与资源边界

已推送分支时，从仓库根目录用 PowerShell 执行下列命令。本地有改动时保留改动，避免强制切换。若用本地 Git bundle 交接，可从 bundle 克隆独立仓库，按同一分支名继续。**不要从 main 开始重做**。

```powershell
git status -sb
git fetch origin
git switch codex/repository-environments
git merge --ff-only origin/codex/repository-environments
git log -3 --oneline
py -3 -B repo.py --help
py -3 -B repo.py env list
py -3 -B repo.py env show
```

所有开发缓存和测试副本放仓库内的 `.work/`。原始资料包放 `resources/`。当前方案和实测记录在 `.local/`。勿使用用户根目录或系统临时目录准备文件。已在使用的 `dist/`、根目录的 `data/`、`models/` 和 `helpers/` 均需保留。`build` 和 `verify` 会删除旧发布程序，下面只在一次性副本里运行它们。

## 3. 首先做 Windows x64 原生基线

1. 记录 Windows 版本与体系结构、Python 版本、`rustc -vV`、`cargo -V`、`where.exe cl`、`where.exe link`。在普通 PowerShell 和 x64 Native Tools 环境各看一次 `$env:WindowsSDKVersion`、`$env:VCToolsVersion`、`$env:WindowsSdkDir`、`$env:VCToolsInstallDir`。缺失时写 unknown，区分已安装版本、当前实际选中版本与跑通过的组合。不要向文档粘贴完整 PATH、用户名、凭据或安装目录。
2. 建议使用较短仓库路径，另做含空格和中文的路径回归。先运行仓库脚本测试。遇到失败先保留最小可复现场景，再修复。`doctor` 会做本地依赖预检，空缓存首次失败时查看缺项。`fetch` 在本机方案下可联网获取锁定依赖和 V8。
3. 验证本机提取。以下 `win-build`、`win-code` 等名字都只用于一次实验，已有同名内容请换名。使用 `--profile system` 不会切换日常方案。

```powershell
py -3 -B tests/repo_check.py
py -3 -B repo.py doctor --profile system
py -3 -B repo.py fetch --profile system
py -3 -B repo.py test --profile system --offline --all
py -3 -B repo.py env report
py -3 -B repo.py pack export win-rust --profile system --components rust --rust-source installed --offline
py -3 -B repo.py pack export win-build --profile system --scope build --offline
py -3 -B repo.py git export
```

4. 将最后生成的纯源码 ZIP 解到空的 `.work/win-code/`。使用只含已提交代码的副本。记录导出的完整 SHA-256，传递时单独比对。仅在测试进程里移除旧 Rust、Cargo、Node 的 PATH 项，将 `RUSTUP_HOME`、`CARGO_HOME` 指向副本内空目录，保留 MSVC/SDK 和 Python。不要卸载工具或调用 `setx`。使用输出给出的实际编号替换 `PACK_ID`。确认 `doctor` 显示的是包内工具，删除副本的可再生部署后重试。

```powershell
Set-Location .work/win-code
py -3 -B repo.py pack import ../../resources/exports/win-build.zip
py -3 -B repo.py env save local --package PACK_ID --use
py -3 -B repo.py doctor
py -3 -B repo.py build --offline
py -3 -B repo.py test --offline --all
py -3 -B repo.py env report
py -3 -B repo.py pack purge PACK_ID --yes
py -3 -B repo.py doctor
```

5. 同机混搭另测 `env save hybrid --base local --set rust=system`，恢复本机 Rust 的进程环境，执行 `test --offline --profile hybrid`。`env show` 应保持 local。然后按需准备 Node、Playwright 与匹配 Chromium 做 `--scope ui` 和 `test --offline --ui`。
6. 检查是否有 Windows 路径长度、MSVC 动态库、DLL 搜索、子进程本机同名工具抢占、UTF-8、只读文件、文件占用、重解析点或杀毒扫描造成的失败。模拟中断、换包、改锁文件、SDK 缺失及恶意同名可执行文件，失败不得改动已有数据或回退到别的来源。若锁定项目实际需要额外 CMake、Perl、NASM 等，请以原生构建日志为依据补充选择或说明。

## 4. Windows SDK 的下一步

- 在 Windows 实机上先查安装方式、版本、使用条款及文件清单，避免直接复制 `Windows Kits`、已安装 Visual Studio、注册表或用户配置。不同版本许可可能不同。微软公开的 [Windows 10 SDK 条款样例](https://github.com/microsoft/win32metadata/blob/main/licenses/sdk_license.txt) 对完整副本、备份用途和可分发内容分别规定。公开分发需另核对具体组件许可，[Visual Studio 可再分发清单](https://learn.microsoft.com/en-us/visualstudio/releases/2022/redistribution) 不能作为整个工具链可自由分发的依据。
- **优先验证免全局安装的可行性**。评估微软提供的 [Microsoft.Windows.SDK.CPP](https://www.nuget.org/packages/Microsoft.Windows.SDK.CPP) 和 [Microsoft.Windows.SDK.CPP.x64](https://www.nuget.org/packages/Microsoft.Windows.SDK.CPP.x64) 原始包，核对许可、共同版本、实际目录、UCRT、库、`rc.exe` 等是否满足本项目，先在获准使用的本机材料副本上测试。不能预设 NuGet 版本与已安装 SDK 文件版本逐项相同。保留原包、许可和摘要，不执行其中附带脚本。
- 若能满足许可和技术要求，新增独立、默认不选的 `windows-sdk` 组件，允许本地提取或指定完整原包，标明平台及实际版本。选择后仅向子进程提供相应路径。依据[微软命令行工具说明](https://learn.microsoft.com/en-us/cpp/build/building-on-the-command-line?view=msvc-160) 对照 x64 开发命令行的 PATH、INCLUDE、LIB、LIBPATH、WindowsSdkDir、WindowsSDKVersion、UCRTVersion 及相关工具变量。先做包含 windows.h、CRT 和系统调用的 C/C++ 编译链接探针，再做 Rust 链接、全项目构建、测试和清理。必须证明没有偷偷读另一套已安装 SDK。保留 MSVC 的真实依赖说明。不要修改注册表、永久环境变量、系统默认 Rust 或自动运行系统安装器。
- 若无法证明便携使用，提供明确分开的离线安装资料路径。微软支持[导出安装配置](https://learn.microsoft.com/en-us/visualstudio/install/import-export-installation-configurations)及[制作可转移的网络布局](https://learn.microsoft.com/en-us/visualstudio/install/create-a-network-installation-of-visual-studio)。`.vsconfig` 只描述组件，实际安装文件还需布局目录。离线安装使用官方流程，可能涉及管理员权限或系统更改，必须单独说明并征求许可。不要把它标记为解包即用。

## 5. 修改入口与验收收尾

- [选择与范围](../tools/repository/profiles.py)、[菜单与命令](../tools/repository/commands.py)、[材料采集](../tools/repository/collect.py)、[组合导出](../tools/repository/bundles.py)、[进程绑定和预检](../tools/repository/environment.py)、[报告](../tools/repository/reports.py)。如增加平台专属可选项要让旧方案、非 Windows 平台和普通本机构建继续可用。SDK 缺失应在清理发布程序之前发现。
- [自动检查](../tests/repository/) 包含 Windows 环境变量模拟、来源选择、混用、离线和清理测试。新增 Windows 实机结果时记录实际命令、退出码、工具及 SDK 版本、是否隔离系统 Rust/SDK、是否允许联网、跳过项和剩余限制。把结论同步到本页、[进度](仓库环境改造进度.md)、[构建说明](构建.md)。未运行的组合一律保留未验证标记。
