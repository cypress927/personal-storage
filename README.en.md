# Personal Storage · 0.5.0

[简体中文](README.md) · **English**

Run a personal drive and photo library on your own computer. Keep documents in folders and browse photos by date, album, person or location. Both spaces share a quota and deduplicate identical files. You can search them together or narrow the results to one space.

A single Rust executable includes SQLite, the web interface and offline OCR for English and Simplified Chinese. As long as the server is running, it keeps indexing, verifying complete uploads and processing submitted batches after you close the browser or sign out. You can use the drive offline without installing Node.js or running a separate database server. It’s designed for personal use, with separate accounts for family members if needed.

[Quick start](#quick-start) · [Photos](#photo-library) · [Search](#search) · [Background indexing](#background-indexing) · [Uploads and quota](#uploads-and-quota) · [Backup and recovery](#migration-and-recovery) · [Development](#development-and-testing)

![My Files with a photo selected. The details panel shows a preview, version sizes, sharing status, description and tags.](docs/screenshots/files.png)

The screenshots show the Simplified Chinese interface with a demo account and [sample photos](docs/screenshots/README.md).

## Quick start

If you already have the executable, skip to [Running the server](#running-the-server). To build from source, install Python 3.9 or newer, a recent stable Rust toolchain with Cargo, and a native C/C++ toolchain. The first build fetches the dependencies pinned in `Cargo.lock` and a verified V8 static library for your platform.

```sh
git clone https://github.com/cypress927/personal-storage.git
cd personal-storage
```

Run `python3 repo.py` or, on Windows, `py -3 repo.py` to open the interactive menu. Choose **3** to check your environment, then **1** to build a release. The menu explains what will be cleaned before you confirm and prints the output path and launch command when the build succeeds. Choose **11** for startup, shutdown, upgrade and cleanup instructions. You can also run the commands below directly.

| Platform | Native toolchain | Build | Run |
| --- | --- | --- | --- |
| macOS | Xcode Command Line Tools | `python3 repo.py build` | `./dist/cloud-drive` |
| Linux | C/C++ compilers and system development headers | `python3 repo.py build` | `./dist/cloud-drive` |
| Windows PowerShell | Rust MSVC toolchain, Visual Studio C++ Build Tools and Windows SDK | `py -3 repo.py build` | `.\dist\cloud-drive.exe` |

Open [http://127.0.0.1:7878/](http://127.0.0.1:7878/) and create the administrator account. Upload a file or photo to get started. **The interface is in Simplified Chinese.** This guide includes the Chinese labels for key controls.

> **The server uses `data/` and `models/` beside the executable.** The commands above use `dist/data/` and `dist/models/`. For a long-term installation, copy the executable into a dedicated empty directory before starting it. **0.5.0 changes the database and full backup formats.** The server rejects earlier development databases and full backups. Keep older development builds with their original data and start this version in a separate directory.

## Running the server

From the directory containing the executable, run `./cloud-drive` on macOS or Linux, or `.\cloud-drive.exe` on Windows. Leave the terminal open. The first person to complete setup becomes the owner, so set up the account on a trusted computer. There are no preset credentials. The initial 50 GB quota is adjustable.

- **Network access.** The server listens on `127.0.0.1` by default. Use `--port 7879` to change ports. From the host computer, open **Admin → System settings → Access** (管理员 → 系统设置 → 访问范围) to listen temporarily on a private IPv4 address as well. HTTP traffic, including credentials and file contents, is unencrypted. Use this only on trusted networks. Allow LAN access for individual links under **Manage shares** (分享管理). Restarting the server or turning LAN access off invalidates remote sessions and LAN sharing permissions.
- **Shutdown.** From the account menu at the top right, choose **Admin → Overview → Safe shutdown** (管理员 → 概览 → 安全停机), or press Ctrl+C in the terminal. Wait for `已安全停止` before moving the directory. Closing the browser leaves the server running.
- **Account recovery.** Sessions last seven days. If you forget the owner password, stop the server and run `./cloud-drive --reset-owner`. Type `RESET` to confirm. The terminal prints a new password and the server invalidates existing administrator sessions. Sign in and change the password under **Settings → Change password** (个人设置 → 修改密码).
- **Disk access.** Use a writable local directory. Keep sync tools from modifying the data directory while the server is running. The executable does not register a background service or start at login.

## Finding your way around

On short screens or at high zoom, scroll through the toolbar, file list and status area. The sidebar and details panel scroll independently. Long dialogs scroll from the title to the last action. Press Esc to dismiss an idle dialog.

| Task | Where to go |
| --- | --- |
| Browse photos | Choose **Photos** (照片空间) in the sidebar or under **More** (更多) on mobile. Upload photos, pair Live Photos, organize albums and people, explore places or search the library. |
| Find a file or setting | The top search box matches names, descriptions, tags, document text, image text and settings. Search for `去重` to find deduplication settings and maintenance tools. |
| Edit a description | Select **Add description** (添加描述) in the details panel or use **More**. Save an empty description to clear it. Descriptions allow up to 2,000 characters and survive renames and version changes. Copies can be edited independently. |
| Organize files | In **My Files** (我的文件), click to select and double-click or press Enter to open. On mobile, tap the row to open it. Use checkboxes for multiple items. **More** lets you rename, move, copy, favorite, tag, inspect versions or share. |
| Upload or download | Select several files or drag them into a folder. **Upload folder** (上传文件夹) creates a new folder before receiving files. Download a folder or selection as a ZIP. |
| Resolve a conflict | Open **Tasks & History** (任务与记录) to find the upload, saved plan or background file task. Check the reason, rename the item, choose another destination or free space, then retry. Saving a plan leaves the original in place. |
| Undo a change | Review the old name and location in recent activity to undo an unchanged rename or move. Restore items from **Trash** (回收站). Permanent deletion is irreversible. |
| Update a file | Choose **Upload new version** (上传新版本) in file details. Download, restore or delete previous versions. Restoring keeps the current version in history. Share links stay pinned to the version originally shared. |
| Control sharing | In **Manage shares**, set an access code and expiration, or pause, resume or revoke a link. Moving a member to Trash immediately revokes the link. Restoring the file leaves that link revoked. |
| Reset preferences | **Settings** (个人设置) controls the file view and recent activity. You can clear recent items or reset preferences. |
| Reduce motion | **Settings → Interface motion** (个人设置 → 界面动效) follows your system by default. Choose **Reduce motion** (减少动态效果) to keep text and icons without animations. Search for `界面动效` to jump to this control. |
| Keep file positions stable | Desktop views reserve room for details. Turn off **Auto-show details** (自动显示详情栏) in Settings to use the full width. You can still open details from **More** (更多 → 查看详情). |
| Restore site defaults | **Admin → System settings → Restore defaults** (管理员 → 系统设置 → 恢复默认值) fills in a draft. Review and confirm to apply changes, or discard the draft with **Undo changes** (撤销修改). |
| Manage accounts | **Admin → Accounts and quotas** (管理员 → 账号与配额) lets you change quotas, reset passwords and enable or disable accounts. Disabling ends sessions and revokes shares. To delete an account, disable it and confirm its name. The owner account cannot be deleted. |

Preview support for images, audio, video, PDFs and text depends on your browser. Browser folder uploads rely on relative paths and skip empty folders. ZIP downloads preserve empty folders already in the drive. Your browser manages local downloads and exported copies.

## Photo library

![Ten photos grouped by capture month, with controls for favorites and batch selection.](docs/screenshots/photos.jpg)

**Where photos go.** Images you import or file by month in **My Files** (我的文件) stay in folders. To add pictures to the separate library, open **Photos → Upload photos** (照片空间 → 上传照片) or drag them into Photos. The server checks the file header and dimensions for JPEG, PNG, WebP, GIF, BMP, HEIC and HEIF images. Photos can share a filename and still have separate identities.

Both spaces share your quota and use the same storage. Two identical 10 MB photos count as 20 MB toward your quota. With deduplication enabled, the server stores just 10 MB of image data. Adding a photo to several albums costs no extra space.

**Live Photos.** Choose **Add Live Photo** (添加实况照片) in your browser. Select the still image and its companion MOV or MP4, check the names and combined size, then confirm. You decide which files belong together. The app never pairs files by name, reads your phone’s photo library or starts a phone backup. Uploading only the still image creates a regular photo.

Each file uploads and passes verification separately. The server saves both together. If interrupted, resume from **Tasks & History → Upload space** (任务与记录 → 上传空间). Choose **Add Live Photo** on a verified upload to pair it again. You can also download it, save it separately or discard it.

A Live Photo appears as one item. Both originals count toward your quota and stay together when you share, archive, trash, restore, permanently delete or back up the item. You can preview and download both files. Version cleanup leaves the companion video intact. HEIC display and MOV or HEVC playback depend on your browser and device. The server does no transcoding, so you can still download the originals if playback fails.

> **Before sharing**, check the original files for timestamps, GPS coordinates and other EXIF data. Editing a location in Photos leaves the original metadata intact.

**Browse and organize.** Browse by capture or upload time, group by year, month or day, step through images or start a slideshow. You can correct the capture time or location, revert to the original values and tag people or fix face matches. The offline map estimates place names from nearby locations. Filter by distance or by the visible map area. Deleting an album leaves its photos in the library.

After searching Photos, choose **Save smart album** (保存智能相册). Open **Albums → Smart albums** (相册 → 智能相册) to run the search again. Duplicate and similar image reports suggest candidates for you to review.

**Copy or move between spaces.** Select images and choose the destination space. Review the effects before you confirm.

- **Copy** creates a separate item with the current original, description and tags. It counts toward your quota. If a file has version history, copy its current version.
- **Move** preserves favorites and share links without using additional quota. Moving a photo out of Photos removes its album memberships, people tags, metadata corrections and analysis results.
- **Live Photos** can be exported as a ZIP containing both originals. Importing a personal export writes to My Files. Use a full backup to preserve photo relationships, manual corrections and indexes.

**Photo indexes.** In **Admin → Photo indexes** (管理员 → 照片索引), location and thumbnails are enabled by default. The server generates thumbnails in memory on demand. Face grouping, scene and object recognition, and semantic search each require an optional model and a separate switch. Analysis and semantic queries run on the host computer. The server never sends photos, extracted features or queries to model providers. See [Background indexing](#background-indexing) for task controls and [Photos and unified search](docs/照片空间与统一搜索.md) for details in Chinese.

### Optional local models

1. Sign in as the administrator on the host computer using its local address. Open **Admin → Photo indexes → Photo analysis models** (管理员 → 照片索引 → 照片分析模型) and choose **Download and install** (下载并安装). The two fixed packs provide face grouping (7.41 MB) and Chinese image–text matching for scenes, objects and semantic search (202.23 MB). OCR is already bundled.
2. The host downloads from fixed sources, verifies sizes and SHA-256 hashes and installs into the running instance’s `models/` directory. You can close the browser and return to check progress, cancel a download, retry, verify or repair a pack. Restart an interrupted download manually after server shutdown.
3. Enable the features you want. All three are off by default. Try **Advanced search → Semantic search** (高级搜索 → 语义搜索) with a Chinese phrase such as `一只猫` (“a cat”). Review suggested matches before organizing photos. The host can analyze still images from JPEG, PNG, WebP, BMP and GIF files. Your browser may display other formats such as HEIC that the host cannot analyze.
4. To remove a pack, turn off every feature that uses it, then confirm **Remove** (移除). Photos, manual tags and existing indexes stay intact.

Only a local administrator can manage model files from the web interface. You can also choose **9** in the repository menu or run these commands from the repository root for a server in `dist/`. On Windows, replace `python3` with `py -3`.

```sh
python3 tools/models.py install all --dist
python3 tools/models.py verify all --dist
```

For a single pack, use `faces` or `clip` in place of `all`. Omit `--dist` if the executable is in the repository root. For offline installs, copy a verified `models/` directory with its licenses beside the executable or add `--from-dir models` to the install command. Click **Refresh model status** (刷新模型状态) afterward. Avoid simultaneous writes from the script and web interface. See the [model guide](docs/照片分析模型.md) for details in Chinese.

## Organizing and transferring files

| Task | How it works |
| --- | --- |
| Rename in bulk | Select several items, add a prefix, suffix or number, or replace text. Edit individual names in the preview. The server checks every name and revision together, so you can swap names. Preview an undo in **Tasks & History** if the items have stayed unchanged. |
| Run a batch | Submit one confirmed list to move, copy, trash, restore or permanently delete items, including emptying Trash. The server checks and processes each item even after you close the page. Under **Tasks & History → Background file tasks** (任务与记录 → 后台文件任务), pause or resume the batch, resolve a conflict, skip the item or stop remaining work. Completed changes stay in place and retries skip successes. The panel shows the last 20 batch results. |
| Pin folders and save views | Choose **Pin folder** (添加常用位置) in a folder or **Save view** (保存视图) in search results. Open or remove either in **Organize & Find** (整理与查找). A view reruns your keywords, filters, scope and sort order against current data. |
| Find duplicates | **Organize & Find** groups current files by SHA-256 and shows paths, version storage and share links for manual review. |
| Find similar images | Start a report in **Organize & Find** for both spaces or **Photos → Duplicates and similar images** (照片空间 → 重复与相似) for the library alone. The host groups pictures by brightness patterns and average color even after you close the page. Rerunning replaces the report for that scope. Pause, resume, stop, retry failures or clear groups. Matches can be wrong. Reports never merge or delete files automatically. |
| Import changes | In the destination folder, choose **Incremental import and photo archiving** (增量导入与照片归档). Your browser computes SHA-256 in chunks and skips files whose path, name and content all match. Name conflicts wait for your decision. You can explicitly save changed files as new versions. |
| File photos by month | The importer reads capture dates from EXIF in the first 1 MiB of each JPEG. Review the year and month groups. Choose a month for undated photos or skip them. The importer creates missing folders before queuing uploads. Those folders remain if you cancel. |
| Manage uploads | In **Tasks & History**, pause the queue, move a waiting file to the front or remove it. Active uploads have their own pause control. **Settings → Upload limits and notifications** (个人设置 → 上传限速与通知) caps the page’s total upload speed in KiB/s. Set it to zero for unlimited speed. Review failures together and recheck destinations before retrying. |
| Preview files | Rotate and zoom images, read text, page through PDFs, browse ZIP contents and read extracted Office text without the original layout. Audio and video support local VTT and SRT subtitles. Playback history is off by default. Disable or clear it in Settings. |
| Manage versions | Compare UTF-8 text line by line, add notes and mark versions to keep. Preview cleanup by age or count. Cleanup skips the current version, protected versions and versions used by unexpired shares. Permanently deleting a file deletes every version. |
| Share specific versions | Select multiple files and choose a version for each under **Share link** (分享链接). Recipients see files in selection order with each Live Photo video immediately after its still. In **Manage shares** (分享管理), inspect the list, revoke links in bulk, or pause and resume sharing. By default, the app reminds you three days before expiry. Moving any member to Trash revokes the entire link. |
| Review tasks | **Tasks & History** shows uploads, plans, background file tasks, indexing, failures and recent outcomes. **Export task details** (导出任务明细) downloads task details as JSON, omitting passwords, access codes and link tokens. The page shows up to 500 actions and 100 failures. |

### Export and reimport

- Choose **Download ZIP** (打包下载) for a folder archive. For versions, a manifest or a split archive, select items and choose **Export files** (导出文件). **Settings → Export personal data** (个人设置 → 导出个人数据) can also include preferences, items in Trash and verified uploads awaiting save. Choose current versions, historical versions or both. The manifest includes SHA-256 hashes for individual files and has its own checksum.
- Split volumes are consecutive pieces of a single ZIP. Select all pieces together in **Import export package** (导入导出包). To extract manually, concatenate the pieces in numerical order first. Closing the export panel or reaching the 15-minute limit removes the temporary server copy. Downloads stay with you.
- Select files, preview conflicts and skip or number duplicates before importing. Verified files enter the regular upload flow. Historical versions become separate files. Existing originals stay intact. Import leaves out version relationships, original tags and descriptions, and account settings. To preserve the full instance, use a full backup or move the entire installation directory.

## Search

![A search for 秋色 (autumn colors) across both spaces highlights matches in an album name, filenames and the text of a field note.](docs/screenshots/search.png)

The top search box normally searches active items in both spaces. Searching from Photos or Trash starts in that space or view. Above the results, change the space, choose active items, trashed items or both, or narrow the search to a folder and its subfolders or a specific album.

Advanced filters include space, item status, album, person, location, capture date, camera, scenes and objects, Live Photos and semantic search. Adding **Item status** (数据状态) includes Trash in the search. A trashed folder appears as a single top-level item. Content search covers the current version only.

Results show the path and matching snippets with keywords highlighted in yellow. Click the path or **Open location** (打开所在位置) to scroll to and select the item in its original folder, Photos or Trash. Use your browser’s Back button to return to the results.

### Combine filters

**Advanced search** (高级搜索) supports up to 24 conditions and four levels of grouping. Choose **Match all** (AND) or **Match any** (OR) for each group. Exclude a condition or an entire group with **Exclude** (NOT). Results must also match the top search box. Text conditions support contains, exact, starts with and ends with. Combine them with path, category, size, modification date, favorite and sharing filters. A paused link still counts as shared until it expires.

To find documents that mention “budget” in the text or have a “finance” tag, while excluding drafts, follow these steps.

1. Set the outer group to **Match all** and choose **File category → Document**.
2. Add a **Match any** group with **File content contains budget** and **Tags contain finance**.
3. In the outer group, add **Name contains draft** and check **Exclude**.

Results support list and grid views, multiple selection, moving, copying, ZIP downloads and moving items to Trash. Open a destination folder before uploading, creating items or dragging files in.

### Find a match in a preview

- **Images and photos.** Boxes mark matching image text in the results grid, details panel and preview. Open a preview and choose **Previous** (上一处), **Next** (下一处) or **Zoom to match** (定位放大). You can hide or show the highlights. Boxes follow the image as you resize, rotate or zoom. Originals stay unchanged. Live Photos show boxes only on the still image.
- **What gets a box.** Only positive matches in recognized text qualify. A name, description, tag, album, semantic match or exclusion alone cannot produce a box. When coordinates are unavailable, the preview shows a text snippet.
- **Text and documents.** Step through highlighted matches in plain text and extracted Office text with **Locate text** (定位正文). For PDFs with a text layer, the preview shows a page number and highlighted excerpt. Jumping to the page depends on your browser’s PDF reader.

### Text indexing

| Source | Coverage |
| --- | --- |
| Text files | TXT, Markdown, CSV, JSON, logs, HTML, XML and common source code formats in UTF-8, UTF-16 with a byte order mark, or GB18030. |
| Documents | PDFs with a text layer, DOCX, XLSX, PPTX, ODT, ODS and ODP. Legacy binary DOC, XLS and PPT files are unsupported. OCR skips scanned PDFs and images embedded in documents. |
| Image text | The host runs bundled Simplified Chinese and English OCR on PNG, JPEG, WebP, BMP and GIF files. Clear print works best. Handwriting, low resolution and complex layouts can reduce accuracy. |

You can search names, descriptions and tags immediately. If indexing is incomplete, failed or disabled, missing text alone cannot satisfy an exclusion filter.

**Extraction limits.** The text indexer accepts documents and images up to 32 MiB each. Extracted document text is limited to 2 MiB and decompressed Office text XML to 32 MiB total. The memory budget limits the image dimensions that the server can decode. OCR scales images to at most 3,200 pixels on the longest side and keeps up to 512 KiB of text. Larger files can still be stored and downloaded.

## Background indexing

The host indexes document text, image text and coordinates, locations, faces, scenes, objects and semantic features. Progress is stored in SQLite. Indexing continues without a signed-in user and resumes after a server restart. Missing entries for items in Trash wait until you restore them. If results change during a search, a refresh prompt lets you keep your current selection until you’re ready.

- **Tasks & History → Background indexing** (任务与记录 → 后台索引) shows progress and failure reasons for your account. Retry one failed item or all failures. Pause all indexing or just one category. The current item finishes, existing results stay searchable and your pause survives a restart.
- **Admin → Background indexing** (管理员 → 后台索引) controls indexing across all accounts. Resuming it site-wide preserves each account’s own pauses. Start similar-image reports separately. Manage submitted batches under **Background file tasks**.
- **Indexing resources** (索引资源设置) lets the administrator choose sequential processing or parallel document and image processing, set the interval between tasks and configure automatic retries and memory budget. Image inference runs one item at a time. The budget limits image dimensions and the V8 heap. Models, runtime libraries and the server use additional memory. Total process and system memory use can exceed this budget.

Document and image text search are enabled by default in **Admin → System settings** (管理员 → 系统设置). Rebuild or clear them in **Admin → Storage maintenance → Text indexes** (管理员 → 存储维护 → 文字索引). **Admin → Photo indexes** (管理员 → 照片索引) has the corresponding photo controls. These changes apply to all accounts.

| Action | Effect |
| --- | --- |
| Disable a feature | Stops extraction and matching for that category. Keeps the index and text coordinates. Re-enabling reuses valid results and fills gaps once processing is active. |
| Rebuild | Available while enabled. Replaces each result only after the new calculation succeeds. Failed items keep their previous results. |
| Clear | Disable the feature first and confirm separately. Removes that category’s automatic results. Originals, manual corrections and existing backups stay intact. Enabling it again requires fresh computation. |

Indexes and optional models are outside personal quotas. SQLite can reuse cleared pages even if the database file stays the same size.

## Uploads and quota

**Available quota = limit − current files and photos − previous versions − Trash − upload reservations.** The app displays decimal units and counts every byte.

1. **Reserve space.** Each upload task records the file name, destination and automatic save option and reserves the full file size. If you lack quota, the task waits before accepting any chunks. Keep the tab open while files are queued in the browser or still sending bytes.
2. **Resume an upload.** Chunks go into temporary storage. After a refresh or restart, open **Tasks & History → Uploads** (任务与记录 → 上传空间) and select the original file again. The browser checks the chunks already received before sending the rest. By default, you have 24 hours to resume an inactive upload. You can extend that period. The server removes expired uploads at startup and every 10 minutes.
3. **Save or resolve a conflict.** After the final chunk arrives, the server verifies the upload even if you close the browser. It tries to save once if automatic saving was enabled for that task, the default for ordinary uploads. Live Photos still require confirmation of the pair. If a name conflicts, the destination changes or someone updates the target version, the original remains intact and the verified upload stays available until you save or discard it. Saving converts the reservation into used space, so it can succeed even with zero quota left.
4. **Understand deduplication.** Two identical 1 GB files use 2 GB of your quota. Whole-file deduplication is on by default. The server checks the size, SHA-256 hash and actual bytes before storing a single copy. Accounts can share the underlying bytes while retaining separate permissions. Upload and verification still need temporary disk space for a full copy.
5. **Reclaim space.** Trash shows the estimated quota you will recover before you confirm permanent deletion. Admins can also see how many bytes the server expects to free on disk. A file version or verified upload can keep the same content in use. Existing backups remain unchanged.

In **Admin → System settings** (管理员 → 系统设置), you can change automatic saving, upload retention, version history, deduplication for new writes and the default lifetime of new share links. Turning off deduplication leaves shared content intact. Turning off version history keeps existing versions and requires confirmation before overwriting a version.

## Storage and maintenance

The server looks for data beside its executable, regardless of the directory you launch it from. A lock prevents two instances from using the same data directory at once.

| Path beside the executable | Contents and cleanup |
| --- | --- |
| `models/` | Optional model files and download staging. The server cleans staging after completion, cancellation or failure and checks for known leftovers at startup. Verify or remove models separately. Full backups exclude model files. |
| `data/state/` | SQLite database and transaction files, including accounts, folders, settings, task progress, indexes, image text coordinates and similar-image reports. Avoid copying the database alone while the server is running. |
| `data/objects/` | Immutable file contents. The server reclaims unreferenced objects and records failed attempts for retry. |
| `data/staging/` | Uploads in progress and temporary download archives. The server removes archives after download and checks for tracked leftovers or reserved file names at startup. |
| `data/backups/` | Full ZIP backups. You can download or delete manual backups in Admin. |
| `data/maintenance/` | Backup and restore workspace, including the previous instance after a restore. Remove the old copy through Storage maintenance after verification. |
| `data/instance.lock` | The server releases the lock on shutdown. The empty file can stay in place. |

**Admin → Storage maintenance** (管理员 → 存储维护) shows disk space used by stored content and savings from deduplication. It excludes the database, upload chunks, backups, previous instances and file system overhead.

- **Check and clean up** (检查与清理) checks the database and object sizes and removes expired tasks.
- **Verify file contents** (校验文件内容) recomputes each SHA-256 hash.
- **Consolidate duplicates** (整理已有重复内容) merges identical content stored separately. Account quotas stay the same. Verification, consolidation and backups can delay other operations.

The server keeps activity records and the information it uses to prevent duplicate operations for 30 days. Clearing completed tasks leaves duplicate protection and admin records in place until expiry. **Admin → Activity log** (管理员 → 管理记录) includes changes to photo indexing, rebuilds, index removal, site-wide pauses and retries, and indexing resource settings. Personal pauses and retries appear only in the account’s own history. Trash cleanup is off by default. Verified uploads awaiting a decision and manual backups have no automatic expiry.

**Start over.** Shut down safely and rename the entire `data/` directory to preserve your old instance. Restart to return to first-time setup. Before switching back, stop the server and save any new data.

**Remove the service.** Stop the server and remove the executable, its entire `data/` directory and any optional `models/` directory for that instance. Clear browser sessions, downloads and separately saved copies yourself.

### Space and scheduled tasks

- **Space** (空间) lists large files, folder sizes including previous versions, duplicate reports and 90 days of usage history. Parent totals already include subfolders. Each UTC day retains its last sample. Switching off tracking stops new samples. You can clear existing samples manually or let them expire after 90 days.
- **Trash** (回收站) is shared. My Files and Photos each have a shortcut that selects their own items. Switch scope at the top. Emptying Trash affects only the items you confirmed. Anything added later stays in Trash. Restoring a photo restores membership in surviving albums. Deleted albums and revoked links stay deleted.
- **Automatic cleanup** under Space has separate rules for My Files and Photos (文件空间自动清理规则 and 照片空间自动清理规则). Both are off by default. Choose a retention period of 1–3,650 days. A new rule applies to items moved to Trash after you save it. You can also review the list and include existing items. The server checks hourly and skips an entire item if it contains a protected version. Restoring an item removes it from the schedule. Disabling a rule leaves Trash intact.
- **Storage maintenance** shows available disk space reported by the operating system and objects pending cleanup. The server checks free space before receiving chunks, exporting and preparing backups. It tries to reserve 8 MiB for the database and cleanup. Other writes, concurrent operations and database growth can still fill the disk.
- **Admin → Maintenance schedules** (管理员 → 维护计划) lets you enable, pause or disable periodic checks and scheduled backups independently. The server checks for due tasks every minute and runs at most one catch-up per missed schedule. Each check handles up to 64 objects and usually reads up to 64 MiB, finishing even a larger single object. It can skip objects verified in the last seven days if their size and modification time match. Manual full checks always recompute hashes.
- **Backup rotation** runs after a successful scheduled backup and keeps the configured number of copies. Manual backups are independent. Compare a backup with the live instance or another backup to see file changes and storage totals. A restore rehearsal verifies the contents in an isolated copy and removes it afterward. Downloadable health reports omit usernames, file names and paths.
- **Before upgrading**, make a manual backup and run **Upgrade check** (升级检查) to confirm the current program can restore it. Shut down safely, replace the executable in a separate copy and verify that copy. To roll back, stop the server, preserve the new directory and any new writes, then launch the complete old copy. The app never downloads or installs upgrades automatically.

## Migration and recovery

### Move to another computer

1. Review pending tasks and space usage in **Admin → Backup and migration → Migrate** (管理员 → 备份与迁移 → 迁移).
2. Shut down safely. Copy the executable, the entire `data/` directory and any `models/` directory. When switching platforms, use a build of the same version for the destination system.
3. Start the new instance and verify its contents. Keep the original directory until you finish checking. Run only one instance at a time.

### Create a full backup

Open **Admin → Backup and migration → Backup** (管理员 → 备份与迁移 → 备份). The ZIP includes accounts, settings, folders, files, descriptions, previous versions, Trash, saved operation plans, verified uploads awaiting save, photos, Live Photo videos, albums, people, manual corrections, and text and photo indexes. It excludes incomplete uploads, sessions, share links and activity records.

**Local data and backup ZIPs are unencrypted.** Protect both. Keep a copy on a separate storage device to guard against disk failure.

The SQLite snapshot preserves completed indexes and image text coordinates, including results retained while a feature is disabled. Backups finish without waiting for pending extraction. A restore reuses completed results and keeps disabled features off. The host fills gaps when the feature and background processing are active and any required models are available. Similar-image reports are preserved, with in-progress analysis paused on restore. Restoring skips replay of batch file operations and leaves verified uploads awaiting your decision.

### Restore a full backup

Startup, owner password reset and restoration check the same database schema. If the database is missing but objects or staged uploads remain, startup stops. Preserve the directory and check that the copy is complete.

Stop the server. Place a trusted backup from the same version in `data/backups/`, keeping its original file name. Allow enough space for both the old and restored instances. Run these commands beside the executable, substituting the actual ZIP name.

```sh
./cloud-drive --restore "backup-file-name.zip"
./cloud-drive
```

The server checks the archive structure, database and content hashes before switching instances. It keeps the old data in `data/maintenance/`. After restoration, access is local only, scheduled backups and periodic checks are paused, and automatic Trash cleanup is off. Sign in again, review the data and run **Storage maintenance → Verify file contents** (存储维护 → 校验文件内容) before removing the old copy or re-enabling schedules.

## Development and testing

The [development principles](AGENTS.md) explain how this project keeps shared rules consistent, makes operations safe to retry, and limits maintenance costs.

The Rust server uses Axum and Tokio. It limits concurrency for blocking work and serializes SQLite writes. Upload, verification, saving and storage reclamation are separate steps. The server checks operation IDs, chunk offsets, hashes and revisions so retries can safely resume. For OCR, photo analysis and semantic queries, the host launches the same executable as a child process on demand. It runs embedded V8 and WebAssembly and exits after a period of inactivity. The main process rechecks the account, version and settings before committing results. The repository bundles Vue 3, JavaScript, CSS and Lucide icons. See `web/` and the running server’s `/licenses` page for licenses.

The repository script keeps tool caches, compiler output and temporary files under `.work/`.

- `python3 repo.py fetch` downloads locked dependencies and the [V8 static library](tools/v8.json) in advance for `python3 repo.py build --offline`. Building does not install photo models.
- `python3 repo.py clean` (menu **7**) clears `.work/target/` and the current platform’s executable in `dist/`. You can run it repeatedly. Stop any program using those files first. Each `build` runs this cleanup before compiling and publishing. If compilation fails, the old build has already been removed. Correct the issue and run the build again.
- `python3 repo.py clean-cache` (menu **8**) separately removes Cargo registry and V8 download caches. Both cleanup options preserve `dist/data/`, `dist/models/` and instances in the repository root. Before upgrading a compatible installation, back it up and stop the server safely.

```sh
python3 repo.py build
python3 repo.py docs --check
python3 repo.py verify
```

Run `python3 repo.py docs` after editing the design document or illustrations. The [developer guide](AGENTS.md) maps common scenarios to code and regression tests.

| Goal | Command | Build output |
| --- | --- | --- |
| Rust unit tests only | `python3 repo.py test` | Keeps `dist/` intact |
| Check docs, formatting, Clippy, repository tools, Rust tests and all API suites | `python3 repo.py test --all` (menu **13**) | Builds incrementally in `.work/` and preserves `dist/` on success or failure |
| Include browser interaction, zoom and scrolling | `python3 repo.py test --ui` | Includes `--all` and preserves `dist/` |
| Clean build, verify and publish | `python3 repo.py verify --ui` (menu **6**) | Checks docs before cleaning and publishes only after all checks pass. Omit `--ui` to skip browser tests |

Use `--offline` with cached dependencies. Browser tests need Node.js, Playwright and Chromium. Tests run in temporary instances under `.work/`. To rerun one suite on macOS or Linux after a release build, use a command such as `PROFILE=release ./dev python3 -B tests/jobs.py` or `PROFILE=release ./dev node tests/ui.cjs`.

Standard verification runs without optional photo models. The [model guide](docs/照片分析模型.md#来源与复测) explains separate tests for real downloads and inference.

**Scope and compatibility.** This version was tested on Apple Silicon macOS. Native Linux and Windows builds of this version remain unverified. The app loads each account’s directory, version and photo metadata into the browser, which suits personal collections. Cross-device sync, automatic phone backups and automatic upgrades are outside this release.

Further documentation in Chinese includes [build instructions](docs/构建.md), the [design document](docs/网盘设计方案.md), an [offline HTML copy](docs/网盘设计方案.html), [background tasks and match navigation](docs/后台任务与搜索定位.md) and the [photo model guide](docs/照片分析模型.md). The design document distinguishes shipped features from future plans.
