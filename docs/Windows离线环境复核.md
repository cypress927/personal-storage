# Windows 离线环境复核与后续验收

> 2026-12-20，分支 `codex/repository-environments`。本次复核针对实现 `8e9c475` 和实测记录 `8eb56e0`。**本次仅记录问题，下面八项尚未修复。** 后续进度以[改造进度](仓库环境改造进度.md)顶部为准。

**Windows 接手从第 1 项开始。** 先用微型包重现重复导入失败后残留 ZIP，再补第 2 至 4 项的反例。前四项可以在没有真实资源包的情况下推进。第 5 至 8 项涉及跨平台恢复、MSVC 采集与实测记录。安装版 SDK 和干净机验证另见[仍受限的能力](#仍受限的能力)。

## 本次要解决什么

用户希望把源码和自己保管的资源包带到另一台机器上，明确选择使用哪些组件，离线重建，随时清理，出错后从同一个入口重试。下一次只剩一份报告时，还要能看出**哪条命令跑过、使用了哪些材料、验证到了哪一步**。以[开发原则](../AGENTS.md)、[产品原则](面向人类的产品设计原则.md)和[原始设计](仓库环境与离线资源.md)为准。原任务书保留[项目取舍](Windows离线环境改造任务.md#项目意图)和 [macOS 实现参考](Windows离线环境改造任务.md#macos-如何实现和验证)。

| 原任务 | 本轮结论 | 后续入口 |
| --- | --- | --- |
| A 清理恢复 | 部署移走后重试已有持久记录，导入导出暂存和只读目录仍有缺口 | [1 暂存 ZIP](#1-暂存-zip-无法回收)、[5 只读目录](#5-只读目录阻塞后续操作) |
| B 锁文件 | LF 与 CRLF 统一指纹通过复核。对象、ZIP 和二进制仍需逐字节校验 | 继续跑 `test_collect.py` 和 `test_workflow.py` |
| C 来源选择 | 已修复包内 PATH 被宿主过滤的问题。另发现一个原有的方案删除问题 | [3 活动方案](#3-大小写不同可以删除活动方案) |
| D 读取审计 | 链接已按调用分开。浏览器仍可能跨进程误判 | [2 调用归属](#2-浏览器审计可能误通过) |
| E SDK 来源 | 官方原包可用，已安装 Kits 仅能预检 | [SDK 边界](#仍受限的能力) |
| F MSVC 收集 | 新采集范围已收窄。清单适用版本与旧包复用要分别处理 | [6 工具组版本](#6-msvc-采集清单缺少版本边界)、[7 旧包重组](#7-旧包可能再次带出额外文件) |
| G 环境证据 | 重组时能使用包内版本，结果查询和源码指纹仍需修正 | [4 报告](#4-失败提示与报告入口不一致)、[8 编译输入](#8-源码指纹漏掉编译输入) |

以下反例来自 macOS 上的独立小样本、临时文件和合成日志。每节的复现和当前结果是复核事实，修复办法是建议。沿用现有仓库锁、组件校验、测试助手和管理入口。每项先写能失败的测试，再修复并记录前后结果。不要据模拟样本推断已有的 Windows 资源包中含有私人文件、实际使用了错误工具，或已测工具组缺件。

## 优先修复

### 1 暂存 ZIP 无法回收

**现象**　用户重复导入或导出同一个包，临时 ZIP 被占用，第一次命令报错。释放后重试成功，再执行清理部署和删除导入包，之前失败的 `import.zip` 和 `export.zip` 仍留在 `.work/tmp/<随机目录>/`。实际使用中每份可能有数 GB。既有 `.work/pending/` 只覆盖部署阶段。

**最小复现**　从 [PackageTests](../tests/repository/test_packages.py) 的 `setUp` 开始。`self.path` 已经生成，先成功导入。只对第二次调用的退出清理注入一次故障。下面的代码放在测试方法内，当前版本最后一条断言失败。长期测试可改为对项目自己的回收函数注入故障。

```python
key = packages.import_pack(self.root, self.path)
for operation in (lambda: packages.import_pack(self.root, self.path), self.export):
    with patch.object(tempfile.TemporaryDirectory, "_rmtree", side_effect=PermissionError("busy")):
        with self.assertRaises(PermissionError):
            operation()
    operation()
packages.purge(self.root, key)
packages.remove(self.root, key)
self.assertEqual([], list((self.root / ".work").rglob("*.zip")))
```

**修复与验收**　查看 [packages.create / import_pack](../tools/repository/packages.py#L230)、[bundles.export](../tools/repository/bundles.py#L107) 和 `_exchange / _finish`。导入开始时可能还不知道完整摘要，先确定本次操作有权回收的暂存范围，再写文件。重试或重启后能接续，无法回收时保留可定位的状态和明确的重试提示。检查校验失败、同名不同内容、重复操作、写到一半退出、发布后清理失败，另测整个采集目录的回收。保留原始输入、已发布副本、其他操作的暂存和无归属文件。不能清空整个 `.work/tmp`。窗口关闭或进程退出后再跑一次，并用 Windows 文件占用实测。

### 2 浏览器审计可能误通过

**现象**　[windows_isolated.audit](../tests/windows_isolated.py#L195) 把三组脚本和 Chromium 各自放进全局 `seen`。只有遇到空片段时才检查部分父进程关系。合成日志中三组脚本都使用其他浏览器，无关 Node 调用启动了正确 Chromium，结果仍为 `passed`，`missing` 为空。

**最小复现**　改用 [WindowsAuditTests](../tests/repository/test_windows_audit.py#L147) 已有的 UTF-16 日志助手，保留通过的 Cargo 和原生探针。构造下列调用关系。

| 调用链 | 记录 |
| --- | --- |
| `node.0`、`node.1`、`node.2` | 各自读取包内 Playwright 和对应的 `ui.cjs`、`media_ui.cjs`、`visual_ui.cjs` |
| 以上三条链的浏览器子进程 | 各自读取另一目录的可执行文件和 `icudtl.dat`，该目录不在已发现的宿主禁用列表中 |
| 无关的 `node.77` | 启动选定包内的 Chromium，读取同目录的 `icudtl.dat` |

现有测试的成功样本也用了 `node.0/1/2` 配 `node.22`。更新成功样本时要给三组脚本分别提供同一调用链上的正确主进程证据，保留错配样本作为反例。

**修复与验收**　先在真实 Tracker 日志里确认父子调用标识的含义，再按每组 UI 任务核验所选 Node、脚本、Playwright、Chromium 主进程和配套文件。不能可靠归属的任务列为证据不足，审计返回非零。只错一组、三组都错、无关进程补证、无命令头、命令头前有孤立读取、零字节片段、缓存命中分别测试。`invocations` 当前遇到第一个命令头会重置先前的读取集合，不能无声丢掉非空片段。空片段不得贡献证据。冷构建链接证据和复用产物的 UI 回归继续分开记录。不要更改已成功的子命令退出码来表示审计失败。

### 3 大小写不同可以删除活动方案

**现象**　[profiles.run](../tools/repository/profiles.py#L241) 按字符串判断是否是当前方案，删除时由文件系统解析名称。已在大小写不敏感的 macOS 临时目录复现。请在 Windows 常用文件系统复测。这是原有行为。

**复现**　仅在新建的一次性源码副本内运行，不能使用日常方案。以下第二条命令按设计应拒绝，当前可能成功删除正在使用的方案，第三条随即提示找不到 `mine`。

```powershell
py -3 -B repo.py env save mine --use
py -3 -B repo.py env delete MINE --yes
py -3 -B repo.py env show
```

**修复与验收**　比较 `configure`、`read`、`active` 和删除入口。按已保存名称和实际文件身份保护活动项，保留链接边界。测试原拼写、大小写变体、非当前方案、已不存在的方案、大小写敏感目录中的同名变体。不能误删其他方案。菜单和 CLI 结果一致，出错后 `env show` 仍可用。副本中可用 `env reset` 恢复本机默认。

### 4 失败提示与报告入口不一致

**现象**　[reports.latest](../tools/repository/reports.py#L146) 优先读取 `attempt.json`，[compare](../tools/repository/reports.py#L309) 只读 `latest.json`。`doctor` 自身也会保存最近尝试。两次操作顺序不同，会产生两种误导。

| 在 [ReportsTests](../tests/repository/test_reports.py) 中复现 | 当前结果 | 应有结果 |
| --- | --- | --- |
| 构建成功，同来源下一次构建预检失败，随后比较 | `env report` 显示构建失败，比较却显示“上次 build 通过” | 显示最近一次预检失败，并明确上一次实际完成构建的时间和结果 |
| 构建退出 101，随后 `doctor` 通过 | 提示“上次 build 失败，请查看 env report”，进入后只能看到 `doctor` 成功 | 所指失败记录仍有稳定可达的入口，能与本次预检区分 |

**修复与验收**　复用 `operation`、`record`、`scopes.json` 和审计 ID。把最近尝试、指定命令的执行结果、读取审计各自的含义讲清楚，同一条记录在菜单、比较和查询中显示一致。建议保留当前默认查询并允许按执行范围查看。覆盖预检未过、子命令成功但外层失败、证据不足、重试成功、记录写入失败、不同任务交错。不要将新的预检成功当作构建或 UI 验证通过。

## 还需要处理的边界

### 5 只读目录阻塞后续操作

**复现**　在 [PackageTests](../tests/repository/test_packages.py) 的临时目录里部署 `rust`，将该组件目录设为 `0555`，用普通 macOS 用户调用 `purge`。`3134967` 可以连续清理两次。`8eb56e0` 把目录移入 `.work/pending/<前缀>/old` 后，删除 `old/rust/compiler` 时报权限错误。重试清理、重新部署和删除包都会在 `_finish` 受阻。原包仍在。测试收尾要能恢复临时目录权限。

**修复与验收**　[packages._discard](../tools/repository/packages.py#L368) 对 Windows 有只读处理，其他平台直接调用 `shutil.rmtree`。先验证受管范围和目录身份，再只对确认属于本次操作的目录补上必要权限，不能更改外部硬链接指向的文件。无权处理时准确指出待回收位置和恢复方法。加入 POSIX 回归和外部文件哨兵测试，保留 Windows 文件占用、只读、重解析点和目录归属冲突用例。Windows 可先完成共用逻辑和测试，交给 Mac 复验真实权限行为，跳过不计为通过。

### 6 MSVC 采集清单缺少版本边界

**复现**　[windows_msvc.py](../tools/repository/windows_msvc.py#L13) 按 14.52 的文件名清单筛选，`_check` 接受任意 `14.x.y`。在 [MsvcCollectionTests](../tests/repository/test_windows_msvc.py) 的模拟工具组中使用虚构版本 `14.53.99999`，让 `include/vector` 引用该目录下确实存在的 `__msvc_vector_helper.hpp`。采集、生成 ZIP、导入、部署与 `verify_package` 均成功，部署目录却没有该头文件。这个反例只证明清单与版本不匹配时有漏件风险。实机验证过的版本是 `14.52.37025`。

**修复与验收**　让文件范围与实测工具组版本对应，或在隔离的采集结果上验证实际依赖。不能确认的版本要明确标出缺少哪项验证，并给出使用本机工具或选已验证包的入口。保留文件清单边界，禁止把整棵安装树放进包。测试已知版本、未知版本、漏掉依赖头、缺语言 DLL、正常无扩展名头文件及无关配置，最后在真实机器上做最小 C++ 探针及项目冷构建。

### 7 旧包可能再次带出额外文件

**复现**　[旧包复用测试](../tests/repository/test_windows_msvc.py#L131) 目前保证旧组件逐文件保留。用假工具组创建一份额外含 `include/local-settings.ini` 的旧包，在一次性副本里导入，创建指向该包的方案，再执行 `py -3 -B repo.py pack export renew --components msvc --offline`。新包的 `contents.json` 和归档对象仍有这份模拟配置。新采集已排除此文件。文档说明了原样复用，菜单确认前用户看不到这次会带走哪些额外内容。

**修复与验收**　保留用户主动选择原样复用的能力。让 [bundles.export](../tools/repository/bundles.py#L117) 和[菜单确认](../tools/repository/commands.py#L308) 共用同一份来源和范围判断。在确认之前显示包编号、复用方式、清单外项数量、体积及查看相对路径的方式。用户能取消或改选本机重采。CLI 也要在产生结果前明确行为，避免无交互命令突然等待输入。测试原样保留、取消后没有新 ZIP、重采后无额外内容，三种路径均不改旧包和默认方案。

### 8 源码指纹漏掉编译输入

**复现**　在没有 `.git` 的 [ReportsTests](../tests/repository/test_reports.py) 临时目录里写入 `web/VUE-LICENSE`，记录一次模拟构建成功，随后修改或移除该文件。当前 [reports._source](../tools/repository/reports.py#L92) 的 `code` 值不变，`evidence` 仍保留 `source_runs.build`。[assets.rs](../src/assets.rs#L88) 的 `include_str!` 编译时必需此文件。

**修复与验收**　除了 `web/VUE-LICENSE`，还要覆盖 `web/LUCIDE-LICENSE`、`web/ocr/LICENSE.md`、`web/ocr/CORE-LICENSE`、`tools/licenses/rusty-v8-LICENSE`、`tools/licenses/V8-LICENSE`。建议把实际编译输入与指纹覆盖关系放进测试，防止新增资源时再次漏掉。修改、删除任一输入都要使旧证据失效。继续验证 LF/CRLF 文本等价、二进制按字节区分、本地缓存和用户数据不入指纹。校验规则改变后说明旧报告为何需要重测。

## 仍受限的能力

- **本机 Windows SDK**　[check_installed](../tools/repository/windows_sdk.py#L209) 在检查成功后仍会主动停止，返回非零，不生成 ZIP。[verify_package](../tools/repository/windows_sdk.py#L69) 当前只接受固定官方来源。已安装 Kits 仍可直接用于本机混搭。原任务 E 已允许在无法确认采集范围时记录限制。后续先核对[现有依据](Windows环境接手.md#安装版-sdk-的检查边界)，不要单纯移除报错、自动下载替代版本或把预检算作导出成功。
- **独立系统验证**　上一轮 Windows 主机装有 VS、SDK、Rust 和 Node。脚本离线和 Tracker 读取审计均有实测，尚未在没有上述工具且系统断外网、保留回环的独立 Windows x64 上验证。普通构建不要求 Tracker。缺少真实模型、助手与样本时，`verify --offline --real all` 单列未执行。无需为这些条件暂停八项问题的修复。

## Windows 接手与验证

### 先在仓库根目录确认版本并跑基线

已有检出先看 `git status -sb`，保留本地工作。确认处于 `codex/repository-environments` 后再快进更新。当前任务只需开发分支。只含源码的 ZIP 没有 Git 历史，另记其来源提交。每条命令检查 `$LASTEXITCODE` 后再继续。

```powershell
git status -sb
git branch --show-current
py -3 -B repo.py git pull origin
git log -3 --oneline
py -3 -B -m unittest discover -s tests/repository -p "test_packages.py" -v
py -3 -B -m unittest discover -s tests/repository -p "test_windows_audit.py" -v
py -3 -B -m unittest discover -s tests/repository -p "test_reports.py" -v
py -3 -B tests/repo_check.py
py -3 -B repo.py docs --check
git diff --check
```

本次复核在 Mac 上跑了 `tests/repo_check.py`，共 179 项，174 项通过、5 项 Windows 专项跳过。`docs --check` 和差异检查通过。使用旧的 `macos-arm64-full.zip` 和 `macos-arm64-native.zip` 在仓库内含中文与空格的独立源码副本导入。`doctor --ui` 通过，原生补充包连续两次 `purge` 后，重新展开并再次通过预检。临时副本已回收。本次未在 Windows 执行，也未重跑 macOS 完整构建。

`8eb56e0` 复核时计算的源码指纹为 `3062e2b8dd4c1c90e1c4c931796d2545c7210108a613fcc40ba1ff06e21927d9`，锁文件指纹为 `b847e8cad7c2055a5a2878e085f2563b5d246e558f5dd58fe604504d4efaa613`，与[上轮 Windows UI 回归记录](仓库环境改造进度.md#实机验收七--结果与下一步)一致。它们用于核对复核基线。修复代码或改变指纹覆盖范围后需重新计算。

### 再用真实材料复测

1. 按[建立一次性副本](Windows离线环境改造任务.md#3-准备不会污染日常目录的源码副本)把要验证的提交放到 `.work/`。`git export` 只含 HEAD，务必核对修复已经进入副本。不要在日常实例做故障注入、清理或发布。勿把其他人的临时目录当作本次测试残留。
2. 使用[新合包](Windows环境接手.md#使用含-msvc-的合并包) `win-joined.zip`（`17fdad6499d5…`）或[拆包](Windows环境接手.md#为已有-windows-包补充-msvc) `win-x64.zip` 加 `win-msvc-x64.zip`。按对应完整摘要验证，输入路径指向实际保管的 ZIP。它们不随 Git 到达。`win-x64-native.zip` 与 `51d079d6bd8c…` 属于旧包复测，不能混用编号。
3. 只在实验副本内执行 `py -3 -B repo.py env use win-portable`，接着用 `py -3 -B repo.py env show` 核对八项来源。两种组合分别用独立目录，避免从上次构建继承缓存。跟踪脚本读取当前活动方案。
4. 在有 Tracker 的开发机上按下列顺序执行。每次命令刚结束就记原始退出码，再读报告。给三组 UI 脚本各留一条可复核的脱敏证据，同时检查一次失败后重试。若某步失败，先记录现场再决定是否继续。

```powershell
py -3 -B tests/windows_isolated.py doctor --ui
py -3 -B repo.py env report
py -3 -B tests/windows_isolated.py build
py -3 -B repo.py env report
py -3 -B tests/windows_isolated.py test --ui
py -3 -B repo.py env report
```

5. 在无开发工具的独立 Windows 环境里仅跑 `py -3 -B repo.py doctor --ui`、`py -3 -B repo.py build --offline` 和 `py -3 -B repo.py test --offline --ui`。记录 Python、Git 是否可用、真实网络限制、系统工具可见性和跳过项。不要为实验卸载日常机器上的工具或改动其全局配置。
6. 按[验收模板](Windows离线环境改造任务.md#完成定义与继续交接)更新[进度](仓库环境改造进度.md)。每项注明失败用例、修复提交、测试命令与结果、临时资源去留和剩余验证，不能把平台跳过或合成日志通过算作实机通过。若改变命令或用户可见行为，同步更新[构建](构建.md)与 [Windows 接手说明](Windows环境接手.md)。Git 中只保留相关源码、测试和文档。
