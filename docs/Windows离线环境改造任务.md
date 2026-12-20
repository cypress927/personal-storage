# Windows 离线开发环境 · 下一阶段实施与验收

> **本页是 `3134967` 的原始任务书。继续工作请先读 [Windows 离线环境复核](Windows离线环境复核.md)和[当前进度](仓库环境改造进度.md)。** 下文 A 至 G 的问题与实现说明以 `ede26de` 为基线，macOS 参考实现为 `6b8c0b6`。Windows 已在 `8e9c475` 完成一轮修正，`8eb56e0` 记录了实测结果。后续只需处理复核发现的缺口，保留已经通过的回归用例。

**阅读顺序**　初次接手可从[项目意图](#项目意图)、[已有边界](#已有边界)和[原生工具参考](#macos-如何实现和验证)了解设计。下文旧包命令只用于复测当时的材料。新合包与当前拆包的名称、摘要及选择方式见 [Windows 环境接手](Windows环境接手.md)。当前修复及验证顺序见[复核任务](Windows离线环境复核.md#本次要解决什么)。

## 从具体问题进入

第一次接手先读[设计取舍](#项目意图)、[模块与资源边界](#已有边界)、[macOS 参考](#macos-如何实现和验证)和 [Windows 实测范围](#windows-已经做到哪里)。下次接续时直接回到对应任务，最后用[实机步骤](#基线检查)和[验收表](#完成定义与继续交接)核对。

| 顺序 | 用户实际遇到的问题 | 先从这里开始 |
| --- | --- | --- |
| [A 清理与恢复](#a-清理和修复必须可重试) | 已显示清理成功，空间却没有回来 | `packages.purge`、`deploy_many` |
| [B 锁文件](#b-同一提交换检出方式仍能使用同一份依赖) | 同一份源码换台电脑，离线依赖被拒绝 | `collect._vendor`、`profiles.resolve` |
| [C 组件选择](#c-选了包实际进程就必须用这份包) | 已经选了包，终端设置仍可能改变实际工具 | `environment.bind_build`、`windows_sdk.bind` |
| [D 读取审计](#d-审计要证明同一次操作确实读到了所选文件) | 看见通过，却无法确定究竟验证了哪次构建 | `windows_isolated.reads`、`audit` |
| [E SDK 来源](#e-windows-sdk-明确来源补齐已安装-sdk-的可选导出) | 想带走本机已安装版本，脚本却需要另一套材料 | `windows_sdk.collect`、`system_sdk` |
| [F MSVC 范围](#f-msvc-导出要让用户知道哪些文件会离开机器) | 担心随工具组带走额外的个人文件 | `windows_msvc.collect`、`_notices` |
| [G 重组报告](#g-重新导出时保留正确的环境信息和证据) | 同一套工具换个终端重打包，报告里的版本变了 | `bundles.export`、`reports.evidence` |

## 项目意图

这个项目首先是一台个人能长期掌控的本地网盘。一个人可能同时是使用者、管理员和多年后唯一能恢复它的人。服务端用 Rust 和 SQLite，网页资源编入程序，文件与媒体共用存储及内容分析能力。任务可以在浏览器关掉后继续。多年后用户可能只剩一份源码、一份自己保存的开发资源、另一台电脑和数据备份。仓库工具要让这个人有把握地重建程序，知道缺了什么、哪一步可以重来、哪些文件可以清理。

**最终希望复现的场景**　今天在自己的机器上勾选想带走的部分，导出后能看到实际收集的组件、来源、版本、大小和验证范围。换机后只准备同平台的系统基础、独立 Python、对应源码和可信资源包。在无外网、无预装 Rust、Node、Visual Studio 和 Windows SDK 的 Windows x64 环境里，在仓库内导入、选择、预检、构建并运行所选测试。再把展开目录清掉，保留原包，换位置还能重建。日常开发者也可以继续使用本机工具，或只替换任一组件。报告必须能区分这些情况。复现目标是可重建且能验证功能，暂未承诺两次编译出的 EXE 逐字节相同。

**这次要填的空白**　已有一条 Windows x64 可工作的路径。现在要让选择真正生效、失败能收回、证据经得起反例，并补齐本机 SDK 的来源选择。优先解决会留下残余、误用宿主工具或给出错误结论的问题。再做导出边界、报告和完整实测。功能范围沿用既有 Rust MSVC 目标 `x86_64-pc-windows-msvc`。不在这一轮新增 ARM64、其他编译器、安装器、资源托管服务或 Windows 虚拟机管理。网盘运行时、备份格式、模型算法和用户数据均无需变动。

### 把前面的产品决策落实到仓库工具

请先读 [AGENTS.md](../AGENTS.md)、[面向人类的产品设计原则](面向人类的产品设计原则.md)、[网盘设计方案](网盘设计方案.md)和[仓库环境与离线资源](仓库环境与离线资源.md)。遇到取舍时，用下列具体行为检查设计。

| 已有的使用体验和代码 | 这里要保持的规律 |
| --- | --- |
| [上传](../src/upload.rs)把接收、校验与保存拆开。3 GB 文件因同名保存失败，改名重试无需重传 | 采集、封包、导入、展开、选用、验证分别完成。导出不切换默认方案。预检失败不要求重打包。换方案不需要再下载 |
| 相同内容可以被多个文件引用。删除其中一个不能损害其他引用 | 多个方案可引用同一整包摘要。删除方案、清展开、删原包分开，删除前列出阻挡它的引用。按完整身份验证，短名只方便操作 |
| [后台任务与搜索定位](后台任务与搜索定位.md)区分关闭索引和清除索引。整站备份保留已经算出的结果 | 选 `off` 不再用该组件，`env reset` 改回默认选择，`pack purge` 回收展开文件，原包另行删除。任何一个动作都不能顺手替用户做另一个决定 |
| [命令入口](../src/commands.rs)把授权、重放和写入边界放在一起。失败后用户能重新提交 | 用包 ID、组件、目标状态表达意图。操作重试先核对真实状态。文件被占用只能报告未完成，释放后同一操作可做完 |
| 设置坏了仍需要独立恢复路径。重要操作要有即时反馈和明确结果 | 打开管理菜单、查看和重置方案不依赖坏掉的工具。长操作显示当前阶段、组件、进度或等待原因。中断明确保留了什么及下一步，不能让用户猜测是否要再点一次 |
| 用户希望程序的内部资源有清楚归属，导出的副本由自己保管 | 受管写入限于仓库。外部材料只读，不全局安装、不改注册表或用户 PATH。清理不能越过自身边界。网盘的[整站备份](../src/backup.rs)、开发资源包和源码快照各有用途，三者不可互相替代 |

让每个模块只负责一件事。可以共用一条判断规则时，把它放回原来的实现和测试。菜单负责采集意图和确认，命令行与菜单共用解析、校验和执行。从用户角度看，菜单里选的名称、命令参数、报告、失败提示和回到设置的入口必须对得上。不要让多份平台分支在不同阶段重复猜测同一个来源。

## 已有边界

### 三种材料和一个入口

- Git 只保管源码、脚本、测试、锁文件、必要清单与文档。资源包由使用者另存、另行传递。Git 拉取不会带下 ZIP、本地方案、账号或实测报告。源码快照可以独立使用，没有 `.git` 时另记来源提交。
- 资源包是某次选定组件的成品。脚本读取包并仅为子进程设置环境。接收方无需安装包里的 Rust，也无需全局执行 npm 安装。包中包含可执行代码，整包 SHA-256 要与可信渠道的值比对。仅从眼前的文件计算一次哈希只能检查转移前后是否一致。
- 网盘日常资料、数据库、照片、索引、备份凭据、运行目录都不属于开发环境。不要在日常实例上做清理或故障实验。真实模型和工具也要按明示的组件边界采集。
- 同一个 `repo.py` 是入口，使用 Python 3.9+ 标准库。Windows 实验用 64 位 Python。Git 操作和覆盖 Git 的测试另需 Git。跟踪实验另需宿主的 MSBuild Tracker。**常规包内构建不能因此要求预装 Visual Studio。** 运行发布的网盘无需 Python、Node 或编译器。系统内核、系统 DLL、驱动、Python 本身仍由目标机提供。

### 先分清“做什么”和“从哪里来”

[profiles.py](../tools/repository/profiles.py) 中 `SCOPES` 表示导出时先勾哪些项，`build_parts()` 表示平台构建会用到什么，`REAL` 表示各组真实测试要准备什么。三者不能互相替代。

| 选择 | 具体内容 | 常见误解 |
| --- | --- | --- |
| `--scope build` | `rust` 工具链含 Cargo 与标准库，`cargo` 是随锁文件保存的依赖源码，`v8` 是匹配目标的 Rusty V8 静态库 | Rust 默认可从本机组件清单提取，完整官方发行包也是可选来源。V8 用于内置 OCR 和照片分析，与 UI 测试的 Node 分开 |
| `--scope ui` | 上述三项加 `node`、`playwright` 和匹配的 `browser` | 三者要一起校验。仅有 Node 不能证明浏览器测试可离线运行 |
| `--scope full` | 再加 `faces`、`clip`、`ffmpeg`、`speech`、`rclone` | 仍须另外选择平台工具和 `fixtures` 样本。`--real all` 涉及样本、FFmpeg、两组模型和 rclone，不能据此声称已经验证语音模型 |
| Windows 额外两项 | `windows-sdk` 与 `msvc`，菜单 17 导出第 13、14 项 | 均默认不勾。要把原生编译也带走，显式加 `--include windows-sdk,msvc`。只导出一项时另一项可留给接收端 |
| macOS 额外两项 | `clt` 与 `macos-sdk` | 按系统和架构使用。不能拿 Mac 编译成功替 Windows 签收 |

`--components` 精确选择，`--include` 给预设追加，两者互斥。`--exclude` 只排除成品，采集时仍可能要借助该工具。`--input` 指向用户显式给的材料，预设模式还会选中对应项。精确模式、同名冲突及取消行为对照 [bundles.select_parts](https://github.com/cypress927/personal-storage/blob/deb938b3f92bd1d6dcbdcde40f3c550baed532b7/tools/repository/bundles.py) 和 [test_export_choices.py](https://github.com/cypress927/personal-storage/blob/deb938b3f92bd1d6dcbdcde40f3c550baed532b7/tests/repository/test_export_choices.py)。

菜单 **16 选择和管理环境、查看验证报告** 决定每个组件使用 `system`、指定包或 `off`。`--profile` 只用于这一次，`env use` 或保存时 `--use` 才切换默认。某个操作需要已关闭组件时应提前说明。菜单 **17 导入、导出和清理离线资源包** 管材料，**18 Git 版本管理与源码导出** 管代码。联网是另一个维度。`offline` 和显式 `--offline` 优先，`ask` 在菜单中逐次确认，在子命令里默认离线，可显式 `--online`。`allow` 也不能把指定包中的缺项悄悄换成本机版本。Git 远端操作另行发起。要证明没有外网，另做网络隔离，保留本机回环。

### 文件归属与代码入口

| 位置 | 谁能改变它，失败后应保留什么 |
| --- | --- |
| `resources/exports/` | 导出的副本和源码快照。由用户保管，导入、切方案或普通清理都不删除它 |
| `resources/packages/<完整摘要>.zip` | 导入后供方案引用的原包，须可用于修复。`pack remove` 检查引用，不能越过未完成的回收 |
| `.work/environments/` | 可重建的部署。Windows 使用摘要前 20 位和 `.package.json` 核对完整身份，清理时也要考虑原先的长目录。不可只凭前缀认领 |
| `.work/tmp/`、`.work/target/` | 暂存与编译产物。临时区可能有其他操作在用，不能清空整个目录。`clean` 只清编译目标和 `dist/` 下本程序 |
| `.work/cargo/`、`.work/vendor-home/` | Cargo、V8 缓存与离线依赖配置。`clean-cache` 只清指定的 `registry` 和 `.rusty_v8`，不等同于清理部署 |
| `.local/profiles/`、`.local/settings.json`、`.local/reports/` | 本机选择和证据。记录可读、可追溯的来源，避免写进个人路径、令牌和环境变量全集。清编译产物不能抹掉它们 |
| `data/`、日常 `dist/`、运行用模型和助手 | 测试不得借用或重置这些资料。`build`、`verify` 会清旧程序，发布实验只在一次性源码副本内做 |

按下列顺序读调用链，比从头读完脚本更容易定位职责。

1. [repo.py](../repo.py) 的 `run_action` 分发命令。`compile_action` 在清理前先走 [environment.preflight](../tools/repository/environment.py)。`doctor` 另有预检入口，改共同规则时两个入口都要验证。`test --all`、`test --ui` 复用产物并保留发布程序，`build`、`verify` 先通过前置检查再清理重建。编译开始后的失败没有旧发布程序自动回滚保证。
2. [profiles.read / resolve](../tools/repository/profiles.py) 按需打开依赖的包，检查目标与锁文件。[packages.py](../tools/repository/packages.py) 读 `manifest.json` 和 `contents.json`，校验内容并按需部署。[paths.py](../tools/repository/paths.py) 提供路径边界、摘要和临时写入后替换。请保留这些公共入口。
3. [environment.bind_build](../tools/repository/environment.py) 组合 Rust、依赖和原生工具，平台模块执行检查，`link_probe` 负责 Rust 最小链接。开发命令也要核对 `development_cargo`。导出从 [bundles.export](https://github.com/cypress927/personal-storage/blob/deb938b3f92bd1d6dcbdcde40f3c550baed532b7/tools/repository/bundles.py) 走另一条路径，用 [collect.py](../tools/repository/collect.py) 和各平台采集器或复用现成组件，不能把完整构建的要求套在单项导出上。
4. [reports.py](../tools/repository/reports.py) 负责版本、源码指纹、差异和运行结果。追踪器在脚本外层，构建成功不代表追踪也通过。`compile_action` 在预检之后才进入记录运行结果的区间，预检失败时要提防把上次 `latest.json` 误认为本次证据。

## macOS 如何实现和验证

建议对照 `git show --stat 6b8c0b6` 和下面的函数阅读。先看输入边界，接着看绑定顺序和验证依据，最后看隔离实验。**可借鉴的是每一步要证明什么。Windows 的安装布局、文件占用、重解析点、运行库和工具发现需要独立处理。**

### 采集阶段分别保存工具和 SDK

1. [apple_tools.collect](../tools/repository/apple_tools.py) 默认从 `/Library/Developer/CommandLineTools` 读取，也可以指定来源。先运行选中目录的 Clang，确认版本和内置资源目录属于这个工具组。按 `TOOLS`、`LIBRARIES`、`ALIASES` 采集编译器、链接器、归档工具、需要的动态库、内置头文件、运行库和本地测试用 Git。`clang++` 等名称会影响启动方式，按相应名称保留普通文件，由包层按内容去重。没有打包整套 Xcode。
2. [apple_sdk._sdk_root / _inside / collect](../tools/repository/apple_sdk.py) 选择 `MacOSX.sdk` 或指定的版本。活动别名只接受同目录版本化 SDK，按 `SDKSettings.json` 确认真实版本。收集原生头文件、库接口和框架。SDK 内部别名逐段解析，检查绝对路径、越界、循环与层数，把所需内容变成普通文件。对已知的 Ruby 自指别名有局部处理。没有给所有链接开例外。
3. 两项都走共同的包层。显式来源有问题就指出具体缺件，不能换另一套碰运气。单独导出一种材料不应该要求另一种也已安装。参考 [CLT 测试](../tests/repository/test_apple_tools.py)与 [SDK 测试](../tests/repository/test_apple_sdk.py)。Windows 对 junction、挂载点、符号链接等继续用自己的拒绝规则，不照搬 Apple 别名逻辑。

### 绑定阶段先分清本机依赖，再改变子进程

- [apple_tools.bind](../tools/repository/apple_tools.py) 在用户选择本机 SDK 时先借助系统 `xcrun` 找它，随后才重定向开发工具目录。选包内 SDK 时直接读部署内的 SDK，把 `SDKROOT` 和用于报告的版本一起设置好。`bind_tools` 清除编译器、目标、链接参数等继承覆盖项，显式设置工具路径、`DEVELOPER_DIR` 和 Cargo 目标链接器。
- 仅设置 `SDKROOT` 仍可能让依赖的构建脚本调用本机 `xcrun`。构建时如果没有 `MACOSX_DEPLOYMENT_TARGET`，用所选 `rustc --print deployment-target` 补齐。这个例子提醒我们还要追到 Rust 依赖的构建脚本和下游工具。在 Windows 同样要考虑 `cc-rs`、`find-msvc-tools`、开发者终端、UCRT 和 DLL 查找。
- 导出复用已有组件时，[bundles.export](https://github.com/cypress927/personal-storage/blob/deb938b3f92bd1d6dcbdcde40f3c550baed532b7/tools/repository/bundles.py) 调用 `apple_tools.bind(..., build=False)`，无需跑一遍完整构建。Windows 应从已校验的组件获得相同含义的版本和来源，可以共享数据提取逻辑，不必为了读元数据临时安装工具。

### 验证分三层，失败时能定位到哪一层

| 层次 | macOS 上的具体证据 | Windows 端应有的对应证据 |
| --- | --- | --- |
| 能编译和链接 | `apple_tools.check` 用 C++17 的 `vector` 和 CoreFoundation 实际编译链接，解析 `-v` 输出中的 `-isysroot`、`-syslibroot` 和实际 `ld`，忽略警告及候选目录。另用 `environment.link_probe` 验证 Rust | [windows_sdk.check](../tools/repository/windows_sdk.py) 验证资源、C++、静态库与链接，另测 Rust。核对包内可执行程序和各次读取的头文件、库，最后核对实际项目链接 |
| 没有借用已知本机工具 | [macos_isolated.py](../tests/macos_isolated.py) 在独立源码副本上用非 CLT 的 Python，临时 HOME 和收窄的 PATH。用 `sandbox-exec` 阻止读取默认 CLT/Xcode，限制指定系统开发命令和非回环 IP。先运行负对照确认限制生效，随后同条件运行 `repo.py` | [windows_isolated.py](../tests/windows_isolated.py) 收窄子进程并用 Tracker 事后检查读取。先证明对照能抓到宿主读取，再查真实任务。跟踪器不能代替禁止访问，不能据此声称已断网 |
| 换目录后还能恢复 | 清空派生物后从分包和合并包在不同副本测试。核对组件清单与文件的摘要、大小、执行标志，覆盖中文及带空格路径 | 同一批材料分别验证分包、合包、重建。再在没有安装开发工具的 Windows x64 虚拟机或独立机器上运行普通命令。若没有这台机器，应单列“尚未验证” |

**已测边界**　[macOS 记录](仓库环境改造进度.md#macos-隔离构建结果)覆盖 Apple Silicon、macOS 27.3、独立 Python 3.12.16、Clang 21.0.0、SDK 27.3 和 Rust 1.100.1。普通包加原生补充包在上述隔离下通过 `doctor --ui` 和 `verify --real all`。合并包核对 14 项、69,421 条路径，在另一副本通过 `doctor --ui` 和隔离脚本的 `test`，后者对应 `test --all`。另一版 SDK 26.5 只测到采集、部署及最小原生链接。两种混搭通过最小 C++ 和 Rust 链接。没有卸载 CLT，也没有证明任意一台新 Mac 都可用。

## Windows 已经做到哪里

以下来自[原生验证和 SDK 记录](仓库环境改造进度.md#2026-12-20--windows-x64-原生验证与-sdk)及[可选 MSVC 记录](仓库环境改造进度.md#2026-12-20--windows-x64-可选-msvc)，是上一轮实测。当前交接没有在 Windows 上重跑。

| 上次记录的条件 | 能用于复查的事实 |
| --- | --- |
| 主机 | Windows x64 10.0.26300，Python 3.15.2，Rust/Cargo 1.100.1，V8 142.2.0。VS 2026 Community 18.12.1，MSVC 14.52.37025。普通 PowerShell 和开发者命令行的宿主版本信息不同 |
| 界面测试 | Node 26.13.1、npm 11.20.0、Playwright 1.62.1、Chromium Headless Shell 151.0.7922.34，修订号 1234 |
| SDK 来源 | 系统安装的是 10.0.26100.0。已导出包中的目录为 10.0.28000.0，材料来自 NuGet 10.0.28000.3231。只有 MSVC 从本机工具组直接提取。旧包不能作为“提取本机已安装 SDK”的证据 |
| 八项合并包 | `win-x64-native.zip` 含 `ui` 的六项和两项原生工具，41,445 条路径，部署约 3.97 GB，另留 ZIP、暂存及编译空间。拆开等价于 `win-x64.zip` 加 `win-msvc.zip`。包不随 Git 到达 |
| 上次通过的检查 | 拆包的从零 `build` 有读取跟踪，合包的 `doctor --ui` 有读取跟踪。两种方案都通过普通 `test --offline --ui`。仓库脚本 132 项通过、2 项跳过，Rust 63 项通过、5 项忽略，14 组接口和 3 组浏览器回归通过 |
| 尚缺的证明 | 两次 UI 回归均不能写成跟踪审计通过。未在无 VS、无 SDK 的干净 Windows 上复测，未实证系统断外网，未完成 Windows `--real all`。后续需重做下文 D 的反例和正例，不能给历史记录追加更强的结论 |

保留上轮已经解决的部分。包括路径缩短但身份校验不缩短、被占用时允许重试、SQL 连接关闭、浏览器临时文件释放、Git 测试配置隔离。V8 请求静态 CRT，现有 `+crt-static` 用于协调 Rust 与原生依赖。遇到 `LNK4098` 等问题先查实际链接输入，不能靠忽略警告交差。

## 本轮实施顺序

以下“现象”来自 `ede26de` 代码和在 Mac 上用小样本、模拟目录与合成日志的复查。它们证明存在能触发问题的输入，不能据此推断上次实机构建已经调用了错误工具。每节的设计是建议，实际代码组织可调整，验收场景要保留。先用小测试让问题出现，修好再接入真实包。A 至 D 影响恢复和结论可信度，优先完成。E、F 控制带走什么，G 控制如何解释结果。

### A 清理和修复必须可重试

**问题**　[packages.purge](../tools/repository/packages.py) 先检查目录，再把它移动到随机 `.work/tmp/<随机名>/old`，靠 `TemporaryDirectory` 退出时删除。已有测试覆盖修复时文件在移动前就被占用的情况。移动成功之后清理失败时，原路径已消失，重试会报告成功，但文件仍占空间。`deploy_many` 更换组件时也有 `component` 和 `old` 两个中间态。Windows 第一次建立短目录后才写归属标记，中途退出也可能留下无法识别的目录。

**第一条测试**　沿用 [PackageTests](../tests/repository/test_packages.py) 的 `self.root`、`self.path`、`rust/compiler`。以下是用于说明故障位置的最小用例，可先放入测试类复现。最终测试应尽量在自己的删除边界注入故障，避免长期依赖 Python 私有接口。

```python
key = packages.import_pack(self.root, self.path)
packages.deploy(self.root, key, "rust")
with patch.object(tempfile.TemporaryDirectory, "_rmtree", side_effect=PermissionError("busy")):
    with self.assertRaises(PermissionError):
        packages.purge(self.root, key)
packages.purge(self.root, key)
self.assertEqual([], list((self.root / ".work").rglob("compiler")))
self.assertEqual(self.details, packages.inspect_pack(self.root, key, verify=True))
```

**建议**　把“哪些待清理文件属于哪个包”保存在可重新找到的受管位置，先建立归属，再同卷移动。可以用按完整包 ID 校验的待清理目录或记录。恢复与清理走相同入口，同一包的替换和清理互斥，优先复用 [repo.py](../repo.py) 的 `repository_lock`，它能阻止并发写入，进程退出后的残留仍要靠磁盘状态恢复。启动新操作时先识别上次停在哪一步，已有可用组件保持可用，未完成的清理继续收尾。重试前再次验证边界。临时目录名、前缀或“恰好空着”都不足以证明归属。首次发布尽量让目录与标记一同可见。对旧的无标记残留无法确认归属时停止并说明位置和处理途径，严禁扫描后删除所有 `.work/tmp`。

**验收**　覆盖写标记中断、移走前失败、移走后失败、部分删除、修复时新组件发布失败、新组件已发布但旧文件仍被占用、退出后重开、连续两次成功清理。检查原包、方案、导出副本和另一个包不变。`pack remove` 有引用时先拒绝，回收没完成时保留原包。短目录冲突、旧长目录、junction、只读硬链接和权限错误维持保护。Windows 实机再做一次持有句柄、释放、重试，并核对磁盘上没有本次操作遗留的副本。

### B 同一提交换检出方式仍能使用同一份依赖

**问题**　[collect._vendor](../tools/repository/collect.py)、[bundles.export](https://github.com/cypress927/personal-storage/blob/deb938b3f92bd1d6dcbdcde40f3c550baed532b7/tools/repository/bundles.py)、[profiles.resolve](../tools/repository/profiles.py) 和 [reports._source](../tools/repository/reports.py) 都涉及 `Cargo.lock` 的原始字节。Windows 检出、Git 源码 ZIP 和另一台机器可能只差 CRLF/LF。基线上两种摘要前缀分别为 `426a322bb3d6` 与 `b847e8cad7c2`。只切行尾就能让 `resolve` 报“Cargo.lock 已变化”。

**复现**　在有 Git 的源码根目录运行以下只读命令，用 Python 保留原始字节，不经 PowerShell 文本重定向。若 HEAD 已变或新增了属性规则，以实际输出为准。回归测试另用人工构造的 LF、CRLF 数据，确保不受本机 Git 配置影响。

```powershell
@'
import hashlib, subprocess
for mode in ("true", "false"):
    data = subprocess.check_output(["git", "-c", "core.autocrlf=" + mode,
                                    "cat-file", "--filters", "--path=Cargo.lock", "HEAD:Cargo.lock"])
    print(mode, hashlib.sha256(data).hexdigest(), data.count(b"\r\n"))
'@ | py -3 -B -
```

**建议与验收**　用一个有明确定义的锁文件指纹函数覆盖采集、写清单、消费和报告。文本只统一 CRLF 与 LF，保留其他内容变化。可以加针对性 `.gitattributes`，同时考虑已检出的工作树和没有 Git 的源码副本。为旧原始摘要明确验证办法或明确报告版本不兼容，优先保住已有大包。不要全仓重写行尾，也不要削弱 ZIP、对象、可执行程序、依赖清单和样本的字节校验。检查 `_source` 里的整体源码指纹，报告要能区分文本差异与依赖不可用。双向测试 LF 包配 CRLF 源码及反向组合，再改一个实际版本或校验值，必须在清理旧程序前拒绝。覆盖 [test_collect.py](../tests/repository/test_collect.py)、[test_environment.py](../tests/repository/test_environment.py) 和 [test_reports.py](../tests/repository/test_reports.py)。

### C 选了包，实际进程就必须用这份包

**问题**　[environment.bind_build](../tools/repository/environment.py) 先将包内 Rust 和 Node 加进 PATH，再运行 [windows_sdk.bind](../tools/repository/windows_sdk.py)。`_without_host_tools` 根据继承的 VC、VS、SDK 等根目录过滤 PATH。如果某个继承根恰好是仓库的祖先目录，刚放进去的包路径也会消失。此时 `CARGO` 等变量即使还指向包内，[program_path](../tools/repository/paths.py) 也可能按剩下的 PATH 找到本机同名程序。

**最小复现**　在 [test_windows_sdk.py](../tests/repository/test_windows_sdk.py) 的临时树准备 `repo/.work/.../node/bin` 和旁边独立的 `host/bin`，各放可辨认的同名工具。仅给测试子进程设置 `VCINSTALLDIR` 为 `repo` 本身，确保假宿主工具位于这个根之外。先 `bind` 再做 Windows 绑定，断言最终解析的 Node 和 Cargo 的规范路径，接着删掉包内程序再试。故障在路径解析阶段就能查到，没必要运行来源不明的程序。再用真实包和不同版本的本机工具核对。还要看 [repo.py](../repo.py) 的 `build_environment`，它会查找本机 stable 工具链、向 PATH 加入 Cargo 目录。只测试最外层终端的 PATH 容易漏掉这条路径。

**建议与验收**

1. 先决定每项来源，只有选为 `system` 的那一项可探测本机。只过滤继承的路径，显式选中的路径最后组装。需要时传确定的可执行程序绝对路径，检查子进程实际解析结果。保留 `windows_sdk.bind` 已有的宿主覆盖清理、`INCLUDE`、`LIB`、`LIBPATH`、`RC`、`MT`、Cargo 链接器、架构与 CRT 设置。
2. 分别检查 `rustc`、`cargo`、`rustdoc`、格式与 Clippy、`node`、Playwright 与浏览器、`cl`、`link`、`lib`、`rc`、`mt`。覆盖 PATH 前置同名程序、大小写不同的变量、带引号及空格的路径、旧开发者终端变量和目标特定编译参数。禁止影响启动脚本的终端或后续独立操作。
3. `system/system`、`包/system`、`system/包`、`包/包` 四种 MSVC/SDK 组合都测。包内两项齐全时，让本机查找函数一调用就失败。部署缺一 DLL 可以从已校验原包恢复。原包损坏、目标不对、组件关闭且被需要时，`doctor`、`build`、`test` 和 `verify` 的相关入口均要真实失败，旧发布程序保持原样。
4. 顺带核对 [profiles.read](../tools/repository/profiles.py)。当前靠字段集合识别旧方案，新方案丢失 `msvc` 键后可能看起来与旧版相同，被补成 `system`。为新写入的方案明确格式身份，防止今后漏字段时无声回退。未标版的历史数据本身存在歧义，应明确兼容或要求重新确认的范围，不能宣称能无损推断原意。测试旧、损坏、关闭、本机及包五种情况，保留 `env reset`。参看 [test_msvc_profiles.py](../tests/repository/test_msvc_profiles.py) 和 [test_environment.py](../tests/repository/test_environment.py)。

### D 审计要证明同一次操作确实读到了所选文件

**问题**　[windows_isolated.reads / audit](../tests/windows_isolated.py) 按 `.read.` 前的名字归组。`commands[process]` 可能继承另一条命令，`links.setdefault(log, set())` 会把不同读取片段拼成一次完整链接。`-rc` 只要读了 `probe.rc` 即可，未确认所选 SDK 的 `rc.exe`。`test` 的预期集合允许只凭原生探针通过，不能据此证明 Rust 或浏览器回归的实际来源。

**先扩展 [test_windows_audit.py](../tests/repository/test_windows_audit.py)**　沿用现有 `WindowsAuditTests`，给 `log` 辅助函数增加可指定后缀的能力，保持 UTF-16。保留正常的其他探针，每个反例只改变一件事。

| 输入 | 预期 |
| --- | --- |
| 前缀相同的 `.read.1.tlog` 只有 VC、SDK、UCRT 和 Rust 标准库，`.read.2.tlog` 只有 `cloud_drive.abc.o`。两个文件各自有链接命令 | 不得合并成一次项目链接。再在一个文件内用两个 `#Command:` 分段重做一次 |
| 先是包内 `link.exe`，再是另一条无来源记录或宿主命令，文件顺序交换 | 后者不能继承前者的身份。命令参数、警告、候选目录、版本字符串不能当作真实文件读取 |
| 不在宿主禁用列表里的另一份 `rc.exe` 读取了 `probe.rc`，或者另一个 `cl.exe` 读到包内头文件 | 选了包时必须核实程序与所读文件两端，禁止只因没命中禁用列表就给出通过 |
| 只提供 C++ 探针，要求证明 `test --ui`。另造一次缓存命中没有新链接的真实测试 | 前者缺证据。后者如实显示复用了产物、哪些进程真的执行过及哪些链接未观察到。保持独立的冷构建检查 |
| 单次真实链接中读到项目对象、所选 Rust 标准库、VC 运行库、SDK 和 UCRT，工具来源也匹配 | 正例通过。另测扩展长度路径、大小写、空格、子进程、缺日志、损坏日志和跟踪器失效 |

**设计建议**　先在 Windows 留取一次受控的真实日志观察分段规则。以可证实的调用边界关联程序、输入和输出。缺少关联依据时标为证据不足。不能只换一个字符串切分方式就假定所有日志都是一文件一进程。控制组要能发现已知的本机读取。对照未通过时，后面的缺记录不具备证明力。

**结果要分开呈现**　`repo.py` 先结束并写报告，外层 Tracker 最后判定。可能出现“构建成功，读取审计失败”。保留真实的编译结果，同时记录对应操作、源码、包身份、已覆盖项、未覆盖项和审计状态。审计命令要求的证据不足或审计失败时返回非零，不能用上次成功覆盖。普通命令没跑审计则标明未执行。建议共用 [reports.py](../tools/repository/reports.py) 的安全字段处理，持久化小型摘要，原始日志只留在本次受管临时区，禁止提交含绝对路径的原始追踪。

### E Windows SDK 明确来源，补齐已安装 SDK 的可选导出

**当前差别**　[windows_sdk.system_sdk](../tools/repository/windows_sdk.py) 可以定位本机 Kits 供混搭构建。`collect` 目前只接受两份固定 `.nupkg` 与 `sdk_license.rtf`，或者按联网策略下载这三份。`verify_package` 绑定了固定版本、原件及摘要。把本机的 `Windows Kits\10` 直接传给现有 `--input windows-sdk=...` 不会导出已安装版。仅仅把界面文案改成“本机提取”会误导用户。

**希望用户能做的选择**　以下是设计目标，尚未实现新选项。参照已有 Rust 来源处理，在 [commands.py](../tools/repository/commands.py)、[bundles.tool / export](https://github.com/cypress927/personal-storage/blob/deb938b3f92bd1d6dcbdcde40f3c550baed532b7/tools/repository/bundles.py) 和脚本帮助中保持同一套叫法。

| 意图 | 应读取什么 | 出错时 |
| --- | --- | --- |
| 复用当前方案里的 SDK | 按原包身份验证已选组件，不扫描系统，保留来源信息 | 指出损坏或缺项，允许重新导入 |
| 提取本机已安装的 SDK | 展示实际 Kits 根、候选版本和将取的 x64 范围。允许显式选版本或指定只读安装目录。未明确指定才按已说明的规则选择 | 没安装、指定版本不全、来源范围无法确认时停止。不能自行改选另一版本、其他目录或联网 |
| 使用固定版本官方原包 | 保留现有两份 `.nupkg` 和许可材料模式，区分显式目录与允许下载。继续校验固定原件 | `--offline` 时列出缺件。用户给定的目录有问题时指明该目录的问题，不替换它 |

**落地建议**

1. 先对照[现有 SDK 用法和许可入口](构建.md#windows-sdk)与本机安装材料，确认适用许可、可带走的文件和目标设备使用范围。不能据此文认定允许复制或分发。若无法确定可采集范围，保留官方材料和已有混搭途径，明确记录限制和未达成项。能独立做的来源标识、预检、测试和报告继续做。
2. 参考 `system_sdk`、`SDK_FILES`、`check_layout` 拆出一次解析得到的版本和布局。对选中的 `Include`、`Lib`、`bin` 及实际用到的 UCRT、资源工具、相邻 DLL 和必要声明建立清单。结合真实编译、依赖和跟踪确认范围。避免复制整个 Kits、注册表、安装器、缓存和其他版本。拒绝路径越界、重解析点、错架构、混版本、同名冲突和不完整内容。
3. 分清“从哪来”“安装目录版本”“原包发行版本”“实测过的机器”。本机 10.0.26100.0 不应标作 NuGet 10.0.28000.3231。让校验、绑定、SDK 路径拼接、报告都读同一份已验证布局。现有固定原包保留独立校验，不能为兼容本地提取而把原件校验改成全部可选。
4. **验收**　在有两版 Kits 的机器上显式选旧版，导出后只用新 ZIP，在原目录不可见的接收端编译。单项导出不要求本机有 MSVC，复用时拦截所有系统发现和下载。移走必需文件、修改元数据、缺原件、传入错误版本时不发布半包。测试见 [test_windows_sdk.py](../tests/repository/test_windows_sdk.py)、[test_export_choices.py](https://github.com/cypress927/personal-storage/blob/deb938b3f92bd1d6dcbdcde40f3c550baed532b7/tests/repository/test_export_choices.py)。把实测版本记录为已知可用组合，不推断最低版本。

### F MSVC 导出要让用户知道哪些文件会离开机器

**问题**　[windows_msvc.collect](../tools/repository/windows_msvc.py) 会递归复制 `bin/Hostx64/x64`、`include` 和 `lib/x64`，现有检查能发现点开头的路径、部分同名程序、结构和架构问题，仍会包含非隐藏的额外文件。在 [test_windows_msvc.py](../tests/repository/test_windows_msvc.py) 的临时工具组放入 `include/local-settings.ini`，采集后能在包内找到这份文件。`_notices` 在标准安装布局还会读取上层 VS 的 `Licenses/<数字语言目录>` 中两个指定名称的文件。

**建议**　沿用 `_check`、`_language`、`verify_package` 和现有 PE 头校验。先从真实工具组清单和项目依赖范围确定允许纳入的项目，把收集决定与复制操作分开。注意 `vector` 等无扩展名头文件、语言 DLL、运行库、链接工具和声明材料。避免只凭扩展名或点前缀判断。对无法确认的材料默认不纳入，影响完整性时明确停止并说明。展示将读取的根目录、许可材料来源、文件数和体积，必要时提供可复查的相对路径清单。显式路径不能导致意料之外的旁路扫描。

**验收**　分别添加普通配置、日志、无关文档、同名工具、隐藏项和目录链接。逐一断言输出、`contents.json` 和实际 ZIP 都不含额外内容。保留合法工具、头文件、语言文件与许可说明。核对标准和非标准安装路径，原目录不变。用真实工具组再做最小探针及项目构建，检查有无因收窄范围造成的漏件。此前 555 个工具组文件是一次观测，无需写死为通用数量。

### G 重新导出时保留正确的环境信息和证据

**问题**　[修订前的导出入口](https://github.com/cypress927/personal-storage/blob/deb938b3f92bd1d6dcbdcde40f3c550baed532b7/tools/repository/bundles.py) 对 Apple 有非构建绑定，Windows 复用组件时没有相同的版本传递。[reports.host_info / evidence / _differences](../tools/repository/reports.py) 可能读到启动脚本的开发者终端变量或 `unknown`。即使同一套包刚验证过，重新导出时也可能丢掉可匹配的 `source_runs`。新采集的原生组件标成 `explicit` 避免冒用系统跑过的记录，这个保护要保留。

**最小复现**　在 [test_reports.py](../tests/repository/test_reports.py) 固定源码、目标、方案、时间条件和一次成功的构建记录。用包内 SDK、MSVC 版本记录，再在没有对应变量的普通 shell 以及指向另一版本的开发者 shell 下复用相同包，检查导出的 `manifest.json`。另测单独只导出 MSVC 或 SDK，不应调用另一项的本机发现或运行安装器。

**验收**　明确区分宿主条件、选定组件及来源、实际执行所得证据。用已校验元数据形成导出上下文，匹配同一源码、目标、所用组件和执行范围。确实有差异就保留差异或标未验证。改变锁文件、组件身份、版本或测试范围时不能错误沿用成功。不要把新采集、只导出一部分、混搭本机和完整重建混为一谈。新 ZIP 的 `package_tested` 仍为 `false`。只有新副本实际导入并执行后的结果才可证明接收端。菜单、`pack show` 和 `env report` 应让人看出哪个包、在哪种环境里、跑过什么。

## 基线检查

以下命令按 Windows PowerShell 写，均为当前已有入口。每行查看退出码，遇到非预期的非零结果先停在该步。PowerShell 中原生命令失败后下一行仍可能继续执行，不要把多阶段实验不加检查地整段粘贴。

### 1. 确认分支、版本、脚本和材料

从已有仓库根目录开始。先看工作区，保留未提交工作。只有在分支可安全切换且能够联网时才执行更新。已经有正确版本或正在断网实验时跳过获取远端。遇到分叉先比较双方提交，禁止强制重置。

```powershell
git status -sb
git fetch origin
git switch codex/repository-environments
git merge --ff-only origin/codex/repository-environments
git rev-parse HEAD
git log -5 --oneline
py -3 -B -c "import sys, platform; print(platform.platform(), platform.machine(), sys.version, sys.maxsize > 2**32)"
py -3 -B repo.py env list
py -3 -B repo.py env show
py -3 -B repo.py pack list
py -3 -B repo.py pack export --help
py -3 -B tests/windows_isolated.py --help
```

在本机单独核对普通 PowerShell 和 x64 开发者命令行所见版本。可参考[原生基线](Windows环境接手.md#3-首先做-windows-x64-原生基线)。记录 `where.exe cl`、`where.exe link` 是否命中，记录 Windows、Python、架构和 SDK、MSVC、Rust、Node 的版本。某个命令在 PATH 找不到，不足以证明机器没安装它。不要往共享文档粘贴个人目录、完整环境、令牌或机器名。

### 2. 在改动前后都跑轻量检查

```powershell
py -3 -B -m unittest discover -s tests/repository -p "test_packages.py" -v
py -3 -B -m unittest discover -s tests/repository -p "test_windows*.py" -v
py -3 -B tests/repo_check.py
py -3 -B repo.py docs --check
git diff --check
```

`tests/repo_check.py` 会发现 [tests/repository](../tests/repository) 下的测试，包含其他平台可以跑的模拟测试。单独的 `test_windows*.py` 没有覆盖 `test_msvc_profiles.py`、生命周期和报告，不能替代全套。`docs --check` 检查产品方案和离线预览，新增交接文档的链接还需要单独核对。没有真实 SDK 或旧包仍可先完成大部分失败用例。

### 3. 准备不会污染日常目录的源码副本

只在确认想测试的是当前 **已提交 HEAD** 时使用下面的快照。`git export` 调用 [vcs._archive](../tools/repository/vcs.py)，生成 `resources/exports/source-<完整提交号>.zip`。ZIP 根层就是源码，没有 `.git`，不会带走未提交修改。工作中的修复可先在当前仓库跑隔离单测，再把必要的改动文件和新测试显式复制到本次副本，逐项核对。若有删除或改名也要同步。最终实测请用含修复的提交重新生成副本，防止一直跑到修复前的代码。

```powershell
$repoRoot = (Get-Location).Path
$revision = git rev-parse HEAD
if ($LASTEXITCODE -ne 0) { throw "请在 Git 仓库根目录执行" }
py -3 -B repo.py git export
if ($LASTEXITCODE -ne 0) { throw "源码快照导出失败" }
$sourceZip = Join-Path $repoRoot "resources/exports/source-$revision.zip"
$case = Join-Path $repoRoot ".work/离线 验收"
if (Test-Path -LiteralPath $case) { throw "该副本已存在，请换新名称，保留原现场" }
py -3 -B -m zipfile -e "$sourceZip" "$case"
if ($LASTEXITCODE -ne 0) { throw "解压失败，请检查磁盘空间和路径" }
Set-Location -LiteralPath $case
Get-Location
py -3 -B repo.py env show
```

使用一次性 PowerShell 会话。副本仍在仓库的 `.work/` 下，避免过长目录。测试自身产生的临时文件也放在该副本的 `.work/` 内。禁止把日常仓库整棵递归复制进自身。结束后 `Set-Location -LiteralPath $repoRoot`，只回收自己创建且已确认没有要留存的材料的副本，不清空工作根。保留用户保管的导出物。

### 4. 在副本导入已知包并完成一次普通运行

以下命令只适用于上一轮那份已知的合并包。若只有拆包，用[分包命令](Windows环境接手.md#为已有-windows-包补充-msvc)并将输入位置指向原仓库保管的 ZIP，切换到副本里的方案。若只有其他包，用各自可信摘要和导入返回的编号。不存在原包就记录实际缺项，不自动下载其他版本代替。

```powershell
if ((Get-Location).Path -ne $case) { throw "请先确认当前在实验副本" }
$bundle = Join-Path $repoRoot "resources/exports/win-x64-native.zip"
$expected = "51d079d6bd8c186d4fc7628137d7f31453a3969bb909c9497a5e21459454d684"
if (-not (Test-Path -LiteralPath $bundle -PathType Leaf)) { throw "找不到该次归档" }
if ((Get-FileHash -LiteralPath $bundle -Algorithm SHA256).Hash -ne $expected) { throw "原包摘要不同" }
py -3 -B repo.py pack import "$bundle" --sha256 $expected
if ($LASTEXITCODE -ne 0) { throw "原包导入失败" }
py -3 -B repo.py pack show 51d079d6bd8c
py -3 -B repo.py env save win-portable --package 51d079d6bd8c --use
if ($LASTEXITCODE -ne 0) { throw "创建方案失败" }
py -3 -B repo.py env show
```

确认当前方案为 `win-portable`、网络为 `offline`、八项均指向该包，再按顺序执行。普通预检不接收 `--offline`，其依赖检查本身离线。每次执行后记下 `$LASTEXITCODE`，随后再查报告。还原出来的源码没有独立 Git 提交信息，需要一起记录上面的 `$revision`。

```powershell
if ((Get-Location).Path -ne $case) { throw "请先确认当前在实验副本" }
py -3 -B repo.py doctor --ui
py -3 -B repo.py build --offline
py -3 -B repo.py env report
py -3 -B repo.py test --offline --ui
py -3 -B repo.py env report
```

第一次构建观察能否从空目标目录发布 `dist/cloud-drive.exe`，后续测试应保留它。记录一次成功后，在独立副本内做下面的负对照。它创建临时方案并在单次命令中禁用 MSVC。预期构建返回非零、提示 `msvc` 未启用、旧程序摘要相同、活动方案仍为 `win-portable`。不要拿原仓库的 ZIP 或用户安装目录做损坏试验。

```powershell
if ((Get-Location).Path -ne $case) { throw "请先确认当前在实验副本" }
$before = (Get-FileHash -LiteralPath "dist/cloud-drive.exe" -Algorithm SHA256 -ErrorAction Stop).Hash
py -3 -B repo.py env save win-no-msvc --base win-portable --set msvc=off
if ($LASTEXITCODE -ne 0) { throw "未能建立负对照" }
py -3 -B repo.py build --profile win-no-msvc --offline
if ($LASTEXITCODE -eq 0) { throw "已关闭的必需组件仍被使用" }
$after = (Get-FileHash -LiteralPath "dist/cloud-drive.exe" -Algorithm SHA256 -ErrorAction Stop).Hash
if ($before -ne $after) { throw "预检失败却改变了已有程序" }
py -3 -B repo.py env show
```

### 5. 收集读取证据和干净机器证据

**有 MSBuild Tracker 的开发机**　[实验入口](../tests/windows_isolated.py) 读当前活动方案，调用 x64 `Tracker.exe` 和 `FileTracker64.dll`。只支持 `doctor`、`build`、`test`。`build` 不带 `--ui`，`test` 未加 `--ui` 时执行 `--all`。不要传 `--profile`、`--real` 或 `verify` 给这个脚本。在副本内确认已切换目标方案，留意 `build` 会清理旧程序。

```powershell
if ((Get-Location).Path -ne $case) { throw "请先确认当前在实验副本" }
py -3 -B tests/windows_isolated.py doctor --ui
py -3 -B tests/windows_isolated.py build
py -3 -B tests/windows_isolated.py test --ui
```

拆包、合包分别测试。记录对照是否命中、命令返回码、已证实的读取范围和未能归属的部分。原有跟踪器会删除本次原始日志，D 完成前先保留脱敏后的摘要。即使 PATH 已清空，仍可能从注册表或已安装 DLL 获取依赖。Tracker 自己来自宿主，不能把这种实验写成“机器没有开发工具”。

**干净 Windows x64**　优先使用未安装 VS、Build Tools、Windows SDK、Rust 和 Node 的独立系统或已有干净虚拟机。只带独立 Python、源码快照和所选包。测试 Git 相关功能再准备 Git，缺失时记录 [test_vcs.py](../tests/repository/test_vcs.py) 的跳过项。若机器无 `py` 启动器，改用同一独立解释器的 `python.exe -B`。切断实验环境的外网并保留回环，记录隔离方法和确认结果。不要卸载用户工具、改全局防火墙或注册表。重复第 4 步的普通命令，无需 Tracker。没有条件就标明具体缺什么，继续完成可以独立验证的部分。

### 6. 重组、恢复与真实资源

- 在已经选用拆包的副本里执行 `py -3 -B repo.py pack export win-combined --scope ui --include windows-sdk,msvc --offline`。比较每个组件 `contents.json` 中的相对路径、摘要、长度和执行位。新包的元数据可能变化，不用整包哈希相同来判断内容等价。再换一个空副本，只带新 ZIP，按新摘要导入并从零运行。
- 在合并包实验副本中执行 `py -3 -B repo.py pack purge 51d079d6bd8c --yes`。确认原包、方案、导出副本仍在，部署和本次待清理物已消失，重复一次再跑 `doctor --ui` 验证从原包恢复。`pack remove` 的引用保护及失败恢复用小型测试包验证，不要删除用户保管的材料。
- UI 旧包没有真实模型和助手。材料充分时，`--scope full --include fixtures,windows-sdk,msvc` 还需提供对应组件，`fixtures` 使用仓库规定的 `astronaut.png`、`chelsea.png`。对照 [real.py](../tools/repository/real.py)、[test_real.py](../tests/repository/test_real.py) 和[离线资源用法](构建.md#媒体模型和离线资源)，在单独副本执行 `py -3 -B repo.py verify --offline --real all`。只在真的运行过后登记成功。若当前目标只是编译及 UI，缺少此组材料不会阻止 A 至 G 的实现。
- 回到日常入口检查菜单 16、17、18。窄终端能否看清当前操作、最终选择、来源、联网和清理范围。取消是否保留原选择。故障提示能否直接指出重试入口。临时切换后再次进入能否看见真实默认值。输出较长时用户应能保留上一条错误信息，避免重复刷屏。

## 完成定义与继续交接

| 需要能回答的问题 | 最少留下的证据 |
| --- | --- |
| 选定的工具和材料真的生效了吗 | 组件来源、版本、目标、终端条件、探针和单次调用的读取证据，四种原生工具组合的通过或失败原因 |
| 清理或修复中途失败怎样恢复 | 故障所在阶段、预期非零返回、再次执行结果、原包和方案状态、实际剩余文件，外部目录哨兵不变 |
| 老包换目录、换行尾还能重建吗 | 源码提交及有无未提交修改、锁文件指纹、输入包完整摘要、新旧格式处理、中文空格路径和冷构建结果 |
| 没有网络或没有宿主开发工具也行吗 | 将脚本离线、Tracker、操作系统网络隔离、干净机分别记录。标出未运行、失败、跳过与实测通过 |
| 另一个人能从这里继续吗 | 实现提交、测试入口、真实命令和退出码、仍然不确定的地方、下次先看哪个文件和先跑哪个测试 |

**更新位置**　阶段记录写入[仓库环境改造进度](仓库环境改造进度.md)并更新顶部交接入口。正式命令、恢复办法和实际边界写入[构建](构建.md)及 [Windows 环境接手](Windows环境接手.md)。通用决策变化更新[设计基线](仓库环境与离线资源.md)。每完成一项或即将被中断时就记录，不必等全部完成。下面的模板可直接复制。

```text
日期 / 分支 / 基线提交 / 实现提交
当前子目标与状态（待复现、已复现、已修复待实机、实机通过、受限）
本次改动及理由，哪些旧行为保留，涉及的文件和测试
复现步骤、修复前后的实际结果、失败时保留的内容
系统与架构、Python、工具组和 SDK 版本、组件来源与整包摘要
源码与锁文件指纹、是否空白副本、联网限制、宿主工具可见性
逐条命令、退出码、通过数、跳过原因、读取证据与结论范围
临时副本与归档的去留，未验证项和具体限制
下一步从哪个测试或函数继续，预期看到什么
```

提交前核对 `git status -sb`、`git diff --check` 和暂存区，仅纳入本次相关源码、测试及文档。不要提交 ZIP、环境目录、模型、二进制工具、日志或凭据。共享模块改动要跑跨平台模拟用例，Mac 上的真实隔离回归留给有条件的机器。某项工作因设备、材料或许可边界暂时不能完成时，明确把它留在待办里，不扩大已验证范围。
