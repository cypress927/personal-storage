# Personal Storage · 0.4.0

[简体中文](README.md) · **English**

Run a personal drive and photo library on your own computer. Keep documents in folders and browse photos by date, album, person or location. Both spaces share a quota and deduplicate identical files. You can search them together or narrow the results to one space.

A single Rust executable includes SQLite, the web interface and offline OCR for English and Simplified Chinese. You can use the drive offline without installing Node.js or running a separate database server. It’s designed for personal use, with separate accounts for family members if needed.

[Quick start](#quick-start) · [Photos](#photo-library) · [Search](#search) · [Uploads and quota](#uploads-and-quota) · [Backup and recovery](#migration-and-recovery) · [Development](#development-and-testing)

![My Files with a photo selected. The details panel shows a preview, version sizes, sharing status, description and tags.](docs/screenshots/files.png)

The screenshots show the Simplified Chinese interface with a demo account and [sample photos](docs/screenshots/README.md).

## Quick start

If you already have the executable, skip to [Running the server](#running-the-server). To build from source, install Python 3.9 or newer, a recent stable Rust toolchain with Cargo, and a C compiler. The first build fetches the dependencies pinned in `Cargo.lock`.

```sh
git clone https://github.com/cypress927/personal-storage.git
cd personal-storage
```

| Platform | C toolchain | Build | Run |
| --- | --- | --- | --- |
| macOS | Xcode Command Line Tools | `python3 repo.py build` | `./dist/cloud-drive` |
| Linux | C compiler and system development headers | `python3 repo.py build` | `./dist/cloud-drive` |
| Windows PowerShell | Rust MSVC toolchain, Visual Studio C++ Build Tools and Windows SDK | `py -3 repo.py build` | `.\dist\cloud-drive.exe` |

Open [http://127.0.0.1:7878/](http://127.0.0.1:7878/) and create the administrator account. Upload a file or photo to get started. **The interface is in Simplified Chinese.** This guide includes the Chinese labels for key controls.

> **Your data lives in `data/` beside the executable.** The commands above use `dist/data/`. This development version uses a new database schema. If you already have accounts on an older development build, keep the old executable and its entire data directory together and start this version in a separate directory.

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
| Resolve a conflict | Open **Tasks & History** (任务与记录). Rename the item, choose another destination or free space, then retry. Saving a plan leaves the original in place. Bulk renames commit together. Regular moves, copies and Trash operations run item by item and keep unfinished items available. |
| Undo a change | Review the old name and location in recent activity to undo an unchanged rename or move. Restore items from **Trash** (回收站). Permanent deletion is irreversible. |
| Update a file | Choose **Upload new version** (上传新版本) in file details. Download, restore or delete previous versions. Restoring keeps the current version in history. Share links stay pinned to the version originally shared. |
| Control sharing | In **Manage shares**, set an access code and expiration, or pause, resume or revoke a link. Moving a member to Trash immediately revokes the link. Restoring the file leaves that link revoked. |
| Reset preferences | **Settings** (个人设置) controls the file view and recent activity. You can clear recent items or reset preferences. |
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

**Photo indexes.** In **Admin → Photo indexes** (管理员 → 照片索引), location and thumbnails are enabled by default. The server generates thumbnails in memory on demand. For face grouping, scene and object recognition, and semantic search, [install the local models](docs/照片分析模型.md) and enable each feature separately. Semantic search accepts Chinese descriptions. Analysis runs locally in your browser. Check progress, pause or retry in **Tasks & History**.

Turning a feature off preserves its index for reuse. To clear automatic results, turn the feature off first and confirm the separate clear action. Rebuilding recomputes the results and preserves your manual corrections. See [Photos and unified search](docs/照片空间与统一搜索.md) for details in Chinese.

### Optional local models

Face grouping, scene recognition and semantic search are off by default. To install both model packs (about 210 MB) for the executable in `dist/`, run the following commands from the repository root. On Windows, replace `python3` with `py -3`.

```sh
python3 tools/models.py install all --dist
python3 tools/models.py verify all --dist
```

For a single pack, use `faces` or `clip` in place of `all`. Omit `--dist` if the executable is in the repository root. On an offline machine, copy the verified `models/` directory beside the executable.

In **Admin → Photo indexes**, click **Refresh model status** (刷新模型状态), then enable the features you want. Your browser runs inference locally. Try **Advanced search → Semantic search** (高级搜索 → 语义搜索) with a Chinese phrase such as `一只猫` (“a cat”). Review suggested matches before organizing photos. To remove a model, turn off every feature that uses it, then choose **Remove** (移除) on the host computer.

## Organizing and transferring files

| Task | How it works |
| --- | --- |
| Rename in bulk | Select several items, add a prefix, suffix or number, or replace text. Edit individual names in the preview. The server checks every name and revision together, so you can swap names. Preview an undo in **Tasks & History** if the items have stayed unchanged. |
| Pin folders and save views | Choose **Pin folder** (添加常用位置) in a folder or **Save view** (保存视图) in search results. Open or remove either in **Organize & Find** (整理与查找). A view reruns your keywords, filters, scope and sort order against current data. |
| Compare content | **Organize & Find** groups current files by SHA-256 and shows paths, version storage and share links. On request, your browser groups visually similar images by brightness patterns and average color. Matches can be wrong. These groups disappear when you leave the page. Neither report deletes files. |
| Import changes | In the destination folder, choose **Incremental import and photo archiving** (增量导入与照片归档). Your browser computes SHA-256 in chunks and skips files whose path, name and content all match. Name conflicts wait for your decision. You can explicitly save changed files as new versions. |
| File photos by month | The importer reads capture dates from EXIF in the first 1 MiB of each JPEG. Review the year and month groups. Choose a month for undated photos or skip them. The importer creates missing folders before queuing uploads. Those folders remain if you cancel. |
| Manage uploads | In **Tasks & History**, pause the queue, move a waiting file to the front or remove it. Active uploads have their own pause control. **Settings → Upload limits and notifications** (个人设置 → 上传限速与通知) caps the page’s total upload speed in KiB/s. Set it to zero for unlimited speed. Review failures together and recheck destinations before retrying. |
| Preview files | Rotate and zoom images, read text, page through PDFs, browse ZIP contents and read extracted Office text without the original layout. Audio and video support local VTT and SRT subtitles. Playback history is off by default. Disable or clear it in Settings. |
| Manage versions | Compare UTF-8 text line by line, add notes and mark versions to keep. Preview cleanup by age or count. Cleanup skips the current version, protected versions and versions used by unexpired shares. Permanently deleting a file deletes every version. |
| Share specific versions | Select multiple files and choose a version for each under **Share link** (分享链接). In **Manage shares** (分享管理), inspect the list, revoke links in bulk, or pause and resume sharing. By default, the app reminds you three days before expiry. Moving any member to Trash revokes the entire link. |
| Review tasks | **Tasks & History** shows uploads, plans, text indexing, failures and recent outcomes. **Export task details** (导出任务明细) downloads the page’s records as JSON, omitting passwords, access codes and link tokens. The page shows up to 500 actions and 100 failures. |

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

### Text indexing

| Source | Coverage |
| --- | --- |
| Text files | TXT, Markdown, CSV, JSON, logs, HTML, XML and common source code formats in UTF-8, UTF-16 with a byte order mark, or GB18030. |
| Documents | PDFs with a text layer, DOCX, XLSX, PPTX, ODT, ODS and ODP. Legacy binary DOC, XLS and PPT files are unsupported. OCR skips scanned PDFs and images embedded in documents. |
| Image text | Your browser runs the bundled Simplified Chinese and English OCR models on PNG, JPEG, WebP, BMP and GIF files. Clear print works best. Handwriting, low resolution and complex layouts can reduce accuracy. |

While you are signed in with the page open, your account’s indexing queue processes one item at a time. Closing the page pauses further work until you return. The local server supplies the language packs. Your browser decodes and recognizes images locally, and SQLite stores extracted text on the server. You can search names, descriptions and tags immediately.

- **Tasks & History → Text indexing** (任务与记录 → 文字索引) shows progress, failure reasons and retry controls. If indexing is incomplete, failed or disabled, missing text alone cannot satisfy an exclusion filter.
- **Admin → System settings** (管理员 → 系统设置) enables document content search and image text search by default. Turning either off pauses extraction and matching for that category while keeping its index. Names, tags and descriptions remain searchable. Re-enabling the feature reuses unchanged results and fills gaps.
- **Admin → Storage maintenance → Text indexes** (管理员 → 存储维护 → 文字索引) shows entry counts and text sizes separately for documents and images. Rebuild an enabled index, or disable it and confirm **Clear text index** to remove its entries. Only the chosen category changes. Indexes are outside personal quotas. SQLite can reuse freed pages. Existing backups stay intact.
- **Extraction limits.** The indexer accepts documents and images up to 32 MiB each. Extracted document text is limited to 2 MiB and decompressed Office text XML to 32 MiB total. OCR scales images to at most 3,200 pixels on the longest side and keeps up to 512 KiB of text. Larger files can still be stored and downloaded.

## Uploads and quota

**Available quota = limit − current files and photos − previous versions − Trash − upload reservations.** The app displays decimal units and counts every byte.

1. **Reserve space.** Each upload task records the file name and destination and reserves the full file size. If you lack quota, the task waits before accepting any chunks. Keep the tab open for files still in the browser queue until the server creates their tasks.
2. **Resume an upload.** Chunks go into temporary storage. After a refresh or restart, open **Tasks & History → Uploads** (任务与记录 → 上传空间) and select the original file again. The browser checks the chunks already received before sending the rest. By default, you have 24 hours to resume an inactive upload. You can extend that period. The server removes expired uploads at startup and every 10 minutes.
3. **Save or resolve a conflict.** The server keeps verified uploads until you save or discard them. By default, it tries to save once. If a name conflicts, the destination changes, or someone updates the target version, both the original and the upload remain available. Saving converts the reservation into used space, so it can succeed even with zero quota left.
4. **Understand deduplication.** Two identical 1 GB files use 2 GB of your quota. Whole-file deduplication is on by default. The server checks the size, SHA-256 hash and actual bytes before storing a single copy. Accounts can share the underlying bytes while retaining separate permissions. Upload and verification still need temporary disk space for a full copy.
5. **Reclaim space.** Trash shows the estimated quota you will recover before you confirm permanent deletion. Admins can also see how many bytes the server expects to free on disk. A file version or verified upload can keep the same content in use. Existing backups remain unchanged.

In **Admin → System settings** (管理员 → 系统设置), you can change automatic saving, upload retention, version history, deduplication for new writes and the default lifetime of new share links. Turning off deduplication leaves shared content intact. Turning off version history keeps existing versions and requires confirmation before overwriting a version.

## Storage and maintenance

The server looks for data beside its executable, regardless of the directory you launch it from. A lock prevents two instances from using the same data directory at once.

| Path beside the executable | Contents and cleanup |
| --- | --- |
| `models/` | Optional face and Chinese image–text models. Verify or remove them separately. Full backups include the indexes in the database and exclude the model files. |
| `data/state/` | SQLite database and transaction files, including accounts, folders, settings and tasks. Avoid copying the database alone while the server is running. |
| `data/objects/` | Immutable file contents. The server reclaims unreferenced objects and records failed attempts for retry. |
| `data/staging/` | Uploads in progress and temporary download archives. The server removes archives after download and checks for tracked leftovers or reserved file names at startup. |
| `data/backups/` | Full ZIP backups. You can download or delete manual backups in Admin. |
| `data/maintenance/` | Backup and restore workspace, including the previous instance after a restore. Remove the old copy through Storage maintenance after verification. |
| `data/instance.lock` | The server releases the lock on shutdown. The empty file can stay in place. |

**Admin → Storage maintenance** (管理员 → 存储维护) shows disk space used by stored content and savings from deduplication. It excludes the database, upload chunks, backups, previous instances and file system overhead.

- **Check and clean up** (检查与清理) checks the database and object sizes and removes expired tasks.
- **Verify file contents** (校验文件内容) recomputes each SHA-256 hash.
- **Consolidate duplicates** (整理已有重复内容) merges identical content stored separately. Account quotas stay the same. Verification, consolidation and backups can delay other operations.

The server keeps activity records and the information it uses to prevent duplicate operations for 30 days. Clearing completed tasks leaves duplicate protection and admin records in place until expiry. Trash cleanup is off by default. Verified uploads awaiting a decision and manual backups have no automatic expiry.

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

Since 0.2.1, backups include and verify extracted document text and OCR results with the SQLite snapshot. They preserve completed indexes even when search is disabled and finish without waiting for pending extraction. A restore reuses completed results and keeps disabled features off. Missing entries are generated when the corresponding search feature is on and the account opens the web app. Retry failed extraction under **Tasks & History → Text indexing** (任务与记录 → 文字索引).

### Restore a full backup

Stop the server. Place a trusted backup from the same version in `data/backups/`, keeping its original file name. Allow enough space for both the old and restored instances. Run these commands beside the executable, substituting the actual ZIP name.

```sh
./cloud-drive --restore "backup-file-name.zip"
./cloud-drive
```

The server checks the archive structure, database and content hashes before switching instances. It keeps the old data in `data/maintenance/`. After restoration, access is local only, scheduled backups and periodic checks are paused, and automatic Trash cleanup is off. Sign in again, review the data and run **Storage maintenance → Verify file contents** (存储维护 → 校验文件内容) before removing the old copy or re-enabling schedules.

## Development and testing

The Rust server uses Axum and Tokio. It limits concurrency for blocking work and serializes SQLite writes. Upload, verification, saving and storage reclamation are separate steps. The server checks operation IDs, chunk offsets, hashes and revisions so retries can safely resume. The repository bundles Vue 3, JavaScript, CSS and Lucide icons. See `web/` and the running server’s `/licenses` page for licenses.

The repository script keeps tool caches, build output and temporary files under `.work/`. Each build cleans previous build artifacts and publishes the executable to `dist/`. It preserves `dist/data/` and any instance running from the repository root. Stop the server and back up its data before replacing an executable.

```sh
python3 repo.py build
python3 repo.py docs --check
python3 repo.py verify
```

Run `python3 repo.py docs` after editing the design document or its illustrations. To include browser tests, run `python3 repo.py verify --ui` with Node.js, Playwright and Chromium available. Verification checks the documentation, cleans the build directory, compiles the release and runs the selected tests before publishing the binary.

To investigate a specific failure on macOS or Linux, use the commands below. The integration tests expect a release build. Browser tests also need Playwright on the Node module path and an installed test browser. Tests use separate instances under `.work/` and intentionally submit damaged archives and mismatched file data to check error handling.

```sh
python3 repo.py test
./dev python3 -B tests/repo_check.py
./dev cargo clippy --locked --all-targets -- -D warnings
PROFILE=release ./dev python3 -B tests/smoke.py
PROFILE=release ./dev python3 -B tests/library.py
PROFILE=release ./dev python3 -B tests/collections_check.py
PROFILE=release ./dev python3 -B tests/photos.py
PROFILE=release ./dev python3 -B tests/live.py
PROFILE=release ./dev python3 -B tests/ops.py
PROFILE=release ./dev node tests/ui.cjs
```

**Scope and compatibility.** This version was tested on Apple Silicon macOS. Native Linux and Windows builds of this version remain unverified. The app loads each account’s directory, version and photo metadata into the browser, which suits personal collections. Cross-device sync, automatic phone backups and automatic upgrades are outside this release.

Further documentation in Chinese includes [build instructions](docs/构建.md), the [design document](docs/网盘设计方案.md), an [offline HTML copy](docs/网盘设计方案.html) and the [photo model guide](docs/照片分析模型.md). The design document distinguishes shipped features from future plans.
