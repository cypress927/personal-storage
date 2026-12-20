# Windows 环境接手 · 2026-12-20

> **继续开发先读 [Windows 离线环境复核](Windows离线环境复核.md)和[当前进度](仓库环境改造进度.md)。** 请从重复导入、导出时的临时 ZIP 回收开始。新版从本机采集 MSVC 时缩小了范围。已安装的 Kits 可按版本检查，便携 SDK 仍使用固定 NuGet 原包。下面命令使用本轮实测包，上一轮的包仍可用。

分支 `codex/repository-environments`，设计起点 `07fc0d5`，核心实现 `21b6bae`。`25bc359` 完成逐项选择和 Rust 提取，`6b8c0b6` 增加了 macOS 可选原生组件和独立验证脚本。Windows x64 在此基础上增加独立的 `windows-sdk` 和 `msvc` 选项。日常操作见[构建用法](构建.md#便携-msvc)，实测与限制见[进度](仓库环境改造进度.md)。复测前请读 [AGENTS.md](../AGENTS.md) 和 [设计基线](仓库环境与离线资源.md)。

## 1. 哪些工具可以带走

Windows x64 使用菜单 **17** 或 `pack export` 逐项选择。`rust` 包括编译器、标准库和 Cargo 等工具，`cargo` 专指锁定依赖源码，`v8` 是独立静态库。Rust 默认按本机组件清单提取，接收端无需安装 Rust。`windows-sdk` 和 `msvc` 默认不选，可分别单独导出。Git 只保存源码、脚本、版本锁、校验信息和说明。不要向 Git 提交资源或个人环境，也不要对实际网盘做测试。

| 组件 | 来源与边界 |
| --- | --- |
| Windows SDK | 已安装的系统 SDK，或包内的 x64 开发文件。后者取微软官方原包，直接在仓库内提供头文件、UCRT、导入库、资源工具和相邻 DLL。无需为该版本执行系统安装器 |
| MSVC | 本机 Visual Studio C++ 工具、独立 Build Tools，或从许可允许的本地工具组提取的 x64 构建包，含编译器、链接器、库管理器、C++ 头文件和库。无需运行安装器 |
| 其他 | 本机 Windows 和 Python 仍是前提。Git 操作和相应测试要有可用的 Git。Node、Playwright、匹配 Chromium 可另行打包。网盘运行时无需 SDK、编译器或 Python |

本机装有 SDK 10.0.26100.0，便携包使用 10.0.28000.0。MSVC 14.52.37025 从本机提取。本轮拆包和合包均在中文空格路径的独立副本中通过了冷构建及 `test --offline --ui` 的读取审计。旧合包也通过普通构建和 UI 回归。跟踪时使用本机 MSBuild Tracker，只收窄了子进程环境。尚未在无开发工具、系统级断网而保留回环的独立 Windows 上复测。[实测记录](仓库环境改造进度.md#2026-12-20--windows-离线环境修正)分别列出用过的源码、包摘要和未能确认的读取。

### 使用含 MSVC 的合并包

请使用同时支持 `msvc` 和 `windows-sdk` 的源码，旧的 `6b8c0b6` 快照只用于复现本机基线。使用前核对[Visual Studio 许可](https://visualstudio.microsoft.com/license-terms/)和[微软 SDK 许可](https://aka.ms/WinSDKLicenseURL)。下面两种方案任选一种，均保留当前默认方案。同名 ZIP 重新制作后需使用实际摘要和编号。若 `py -3 -B repo.py env show win-portable` 已显示需要的组件来源，可直接执行预检和测试，跳过导入与保存。

```powershell
py -3 -B repo.py pack import resources/exports/win-joined.zip --sha256 17fdad6499d5385cd3145f28e6defd7e8926be6f15e2f4bdf308a0c3b999d933
py -3 -B repo.py env save win-portable --package 17fdad6499d5
py -3 -B repo.py doctor --profile win-portable --ui
py -3 -B repo.py test --profile win-portable --offline --ui
```

### 为已有 Windows 包补充 MSVC

旧的 `win-x64.zip` 已有 Rust、SDK 和界面测试组件。只需额外准备 `win-msvc-x64.zip`，无需再次保存合并包。两个示例都在新副本里使用 `win-portable`。已有同名方案时，请换一个名称并同步替换命令中的 `--profile` 参数。

```powershell
py -3 -B repo.py pack import resources/exports/win-x64.zip --sha256 6479e0d4a86c9a8d3d17c0522c0e8674c1328811843be5b2610fa9be4c1539c7
py -3 -B repo.py pack import resources/exports/win-msvc-x64.zip --sha256 e691b1ed02c2c2be772330617a5a7841cdfb161ea01b00298387268b6b1e9305
py -3 -B repo.py env save win-portable --package 6479e0d4a86c --set msvc=e691b1ed02c2
py -3 -B repo.py doctor --profile win-portable --ui
py -3 -B repo.py test --profile win-portable --offline --ui
```

若手里只有 `218ef80` 时的 `win-x64-native.zip`（合包 `51d079d6bd8c…`）或 `win-msvc.zip`（补充包 `7b47a090311b…`），仍可按[旧包原始记录](仓库环境改造进度.md)核对摘要。复用已有包保持其中的内容，再次从本机采集才会按新清单选取文件。

### Mac 上已经验证了什么

macOS arm64 已在禁止读取系统 CLT、默认位置 Xcode 和执行系统开发命令的条件下，使用普通包加 `clt`、`macos-sdk` 补充包，从零编译并通过 `verify --real all --offline`。入口为独立 Python 3.12.16。Mac 包是本机材料，不会随 Git 到达 Windows。Windows 上普通包导出预设也不会新增 Apple 选项。此结论仅适用于[记录的 Mac 组合](仓库环境改造进度.md)。

`profiles.native_parts()` 给出当前平台构建需要的组件，`available_components()` 决定菜单和命令帮助。`SCOPES` 只用于导出预设。保留[原生工具](../tools/repository/apple_tools.py)、[SDK 包内边界](../tools/repository/apple_sdk.py)和 [Mac 隔离实验](../tests/macos_isolated.py)的平台边界。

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

## 4. MSVC 和 Windows SDK 的来源与验证

### MSVC 提取边界

[Visual Studio Community 2026](https://visualstudio.microsoft.com/license-terms/vs2026-ga-community/) 第 7(c) 节与 [Build Tools 2026](https://visualstudio.microsoft.com/license-terms/vs2026-ga-diagnostic-buildtools/) 的构建设备条款对设备、项目和用途有明确限制。使用者须有相应授权，只在符合条件的构建设备上为适用的项目编译、构建、验证和执行构建相关测试。不要把开发工具当作运行库与程序一起分发。其他版本先核对各自条款。

[采集模块](../tools/repository/windows_msvc.py) 从同一版本的 `bin/Hostx64/x64`、`include`、`lib/x64` 逐项选取列入清单的文件，保留随附声明和许可链接。新增工具组版本时，先核对微软对应的 VSIX 文件清单和实际依赖，确认新增头文件、运行库和工具的用途后再调整清单。版本目录名与各文件的版本可能不同。显式提供的目录不触发上层扫描，`vswhere` 定位的标准安装另取[两份指定声明](构建.md#便携-msvc)。`doctor` 在清理前调用资源编译器、C++ 编译器、库管理器和链接器，解析实际包含的 SDK、UCRT 和 MSVC 头文件。

### 安装版 SDK 的检查边界

在 Windows x64 执行 `py -3 -B repo.py pack export --components windows-sdk --sdk-source installed --offline`，也可指定 `--sdk-version 10.0.26100.0` 和 `--input "windows-sdk=D:\Windows Kits\10"`。只核对候选版本、开发文件及声明。当前安装版的 `Licenses/10.0.26100.0/sdk_license.rtf` 第 1(a) 项要求完整副本，第 1(c) 项说明构建设备用途。未确认其中哪些文件能独立裁剪成一个可携带的开发子集。[微软构建机示例](https://learn.microsoft.com/en-us/visualstudio/ide/walkthrough-creating-a-multiple-computer-build-environment?view=visualstudio#copy-the-windows-sdk-files-to-the-build-computer)针对早期 Kits，提醒核对混装文件所适用的许可，不能直接作为此版本的文件清单。

因此本机检查后返回非零，不发布部分文件。可继续用本机 SDK 搭配包内 MSVC，或按[明确来源](构建.md#windows-sdk)选择 `--sdk-source official`。只有取得适用的独立文件范围并完成收集、恢复及接收端测试后，才可标记为安装版提取通过。

### 为什么使用 NuGet 原包

已安装的 Kits 可含多个版本、体系结构和单独组件。直接复制安装树难以核对文件来源、完整性和许可范围。采用微软明确配套的 [Microsoft.Windows.SDK.CPP](https://www.nuget.org/packages/Microsoft.Windows.SDK.CPP/10.0.28000.3231) 和 [x64 导入库](https://www.nuget.org/packages/Microsoft.Windows.SDK.CPP.x64/10.0.28000.3231)。已核对 `.nuspec` 中的包名、固定同版依赖、许可链接和 NuGet 目录发布的 SHA-512。两包都标记 `requireLicenseAcceptance`，使用前应阅读并接受[其指定许可](https://aka.ms/WinSDKLicenseURL)。保留全部原包和声明，仅供获授权设备使用。公开分发需另核许可，[Visual Studio 可再分发清单](https://learn.microsoft.com/en-us/visualstudio/releases/2026/redistribution) 不代表整套开发工具均可分发。

[采集与绑定](../tools/repository/windows_sdk.py)固定这三份输入的 SHA-256。更新时重查 [CPP 的 NuGet 记录](https://api.nuget.org/v3/catalog0/data/2026.12.01.23.54.15/microsoft.windows.sdk.cpp.10.0.28000.3231.json)、[x64 记录](https://api.nuget.org/v3/catalog0/data/2026.12.02.00.03.05/microsoft.windows.sdk.cpp.x64.10.0.28000.3231.json)所示字段和实际目录。开发文件来自 `c/`，其中通用包按版本提供 `Include` 和 `bin`，x64 包在 `c/um/x64` 和 `c/ucrt/x64` 直接提供库。脚本把后者放到 `Lib/10.0.28000.0/` 下，保留 `offline/` 中的原包和许可，不加载 NuGet 安装脚本或 MSBuild 导入项。

### 怎么确认实际使用的文件

`218ef80` 的旧审计可能拼接同名前缀日志。新版按日志和命令分段核对程序与读取文件，不跨分段补全一次链接。每次跟踪后立即执行 `py -3 -B repo.py env report`，核对原命令的 `status` 和独立的 `audit.status`。`covered`、`missing` 和 `unobserved` 分别列出已证实、必要但缺失、此次未观察到的项目。`env report` 优先显示最近一次尝试，环境比较另读最近一次执行。两处可能显示不同结果，再次运行 `doctor` 也会更新查询结果。详见[报告入口复核](Windows离线环境复核.md#4-失败提示与报告入口不一致)。普通执行不附带跟踪。

`test --ui` 会复用已有编译产物，未观察到新的项目链接时请另看冷构建结果。实测 Chromium 的辅助进程有时只留下 0 字节片段。审计把数量记入 `unobserved`，不从空片段推断任何文件或程序。对于这些空片段，脚本会额外核对同一 Node 调用下的浏览器主进程是否独立记录了包内程序和 `icudtl.dat`。`8eb56e0` 的[审计复核](Windows离线环境复核.md#2-浏览器审计可能误通过)发现，三组 UI 脚本与浏览器启动仍分别统计。历史记录能证明观察到了包内浏览器，尚不能据此确认每组脚本的浏览器来源。

1. 在一次性副本中创建上述方案，执行 `py -3 -B repo.py env use win-portable` 后再运行审计。旧方案未声明的原生组件继续用本机，显式 `off`、缺件和架构不匹配会停止。按[微软命令行工具说明](https://learn.microsoft.com/en-us/cpp/build/building-on-the-command-line?view=msvc-170)核对 x64 环境。绑定仅作用于子进程，设置 `VCINSTALLDIR` 和 `VSCMD_ARG_TGT_ARCH=x64` 使锁定版 `find-msvc-tools` 沿用指定环境，避免从注册表重新选择系统 UCRT。
2. 执行 `py -3 -B tests/windows_isolated.py doctor`，再用 `py -3 -B tests/windows_isolated.py build` 审计从零构建。全包时要求包内编译器读取 `vector`、`vcruntime.h`，包内链接器读取 VC 运行库。完整构建还要求最终链接记录同时出现项目对象文件、包内 Rust 标准库、SDK 和 VC 的库。普通 `doctor` 或 `env report` 无法代替文件审计。
3. [审计脚本](../tests/windows_isolated.py)独立查找本机 x64 MSBuild Tracker。它收窄 PATH，使用独立用户目录，先核验能跟踪孙进程读取已知文件，再扫描实际构建记录，拒绝命中系统 Kits 和外部 Rust 目录。选用包内 MSVC 时，构建子进程不接收本机 VC 配置，审计也拒绝命中已发现的本机 VC 目录。跟踪报错或证据不全时需复测。它不能禁止系统访问，`--offline` 也不提供网络防火墙。审计是事后检查，失败时副本可能已经生成程序，不能把它用于日常发布。
4. SDK、构建、界面材料分包时，用 `env save win-ui --base win --set node=UI_ID --set playwright=UI_ID --set browser=UI_ID --use` 组合。`tests/windows_isolated.py doctor --ui` 可再检查浏览器环境，普通离线回归用 `repo.py test --offline --ui`。若需连测试也跟踪，可另跑 `tests/windows_isolated.py test --ui`，跟踪本身会增加耗时。

**尚待复测**的是没有安装过 Visual Studio、MSVC 或 Kits 的干净 Windows x64。先确认系统没有可用组件，再用普通 `doctor`、`build --offline` 和 `test --offline --ui` 验证。普通构建和回归不要求 MSBuild Tracker。需要另行离线安装时，微软提供[导出安装配置](https://learn.microsoft.com/en-us/visualstudio/install/import-export-installation-configurations)和[制作网络布局](https://learn.microsoft.com/en-us/visualstudio/install/create-a-network-installation-of-visual-studio)流程。`.vsconfig` 只描述组件，安装文件需另备布局目录。安装可能涉及管理员权限或系统更改，仓库工具不执行这一步。

## 5. 修改入口与验收收尾

- [选择与范围](../tools/repository/profiles.py)、[菜单与命令](../tools/repository/commands.py)、[材料采集](../tools/repository/collect.py)、[组合导出](../tools/repository/bundles.py)、[进程绑定和预检](../tools/repository/environment.py)、[报告](../tools/repository/reports.py)。如增加平台专属可选项要让旧方案、非 Windows 平台和普通本机构建继续可用。SDK 缺失应在清理发布程序之前发现。
- [自动检查](../tests/repository/) 包含 Windows 环境变量模拟、来源选择、混用、离线和清理测试。新增 Windows 实机结果时记录实际命令、退出码、工具及 SDK 版本、是否隔离系统 Rust/SDK、是否允许联网、跳过项和剩余限制。把结论同步到本页、[进度](仓库环境改造进度.md)、[构建说明](构建.md)。未运行的组合一律保留未验证标记。
