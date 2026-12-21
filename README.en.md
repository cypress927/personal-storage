# Personal Storage · 0.9.0

[简体中文](README.md) · **English**

Run a personal drive and media library on your own computer. Keep documents in folders and browse photos and videos by date, album, person or location. Both spaces share a quota and deduplicate identical files. You can search them together or narrow the results to one space.

A single Rust executable includes SQLite, the web interface and offline OCR for English and Simplified Chinese. As long as the server is running, it keeps indexing, verifying complete uploads and processing submitted batches after you close the browser or sign out. You can use the drive offline without installing Node.js or running a separate database server. It’s designed for personal use, with separate accounts for family members if needed.

[Quick start](#quick-start) · [Navigation](#finding-your-way-around) · [Reset and recovery](#reset-and-recovery) · [Media](#media-library) · [Search by image](#search-by-image) · [Search](#search) · [Background indexing](#background-indexing) · [Uploads and quota](#uploads-and-quota) · [Backup and recovery](#migration-and-recovery) · [Development](#development-and-testing)

![My Files showing the selected document, available actions and details.](docs/screenshots/drive.png)

[Privacy controls](docs/screenshots/privacy.png) · [Mobile quota](docs/screenshots/mobile-space.png) · [Mobile tasks](docs/screenshots/mobile-tasks.png) · [Screenshots and credits](docs/screenshots/README.md)

## Quick start

If you already have the executable, skip to [Running the server](#running-the-server). Building from source requires a recent stable Rust toolchain with Cargo and the native development tools listed below.

```sh
git clone https://github.com/cypress927/personal-storage.git
cd personal-storage
```

Run `cargo build --release` from the repository root. The default output directory is `target/release/`. Copy `cloud-drive` (`cloud-drive.exe` on Windows) to a dedicated directory before starting it so that cleaning the build directory won’t erase your data. Cargo and the V8 crate’s build script may download files during the first build.

To put the executable in `dist/`, run `python3 repo.py` or `py -3 repo.py` on Windows with Python 3.9+. Choose **Build** (构建程序) in the terminal menu, or use the commands below.

Stop any server using the executable in `dist/` first. Each build clears intermediate files and runs your local `cargo build --release`. It replaces the executable only after compilation succeeds. The build leaves model downloads and tests to separate commands.

| Platform | Native toolchain | Build | Run |
| --- | --- | --- | --- |
| macOS | Xcode Command Line Tools | `python3 repo.py build` | `./dist/cloud-drive` |
| Linux | C/C++ compilers and system development headers | `python3 repo.py build` | `./dist/cloud-drive` |
| Windows PowerShell (x64) | Rust MSVC toolchain, Visual Studio C++ Build Tools and Windows SDK | `py -3 repo.py build` | `.\dist\cloud-drive.exe` |

To get [all optional models](#optional-local-models), run `python3 repo.py models pull all` (`py -3 repo.py models pull all` on Windows). The files go into `models/` at the repository root. **Copy the entire `models/` directory next to the executable yourself.** If running from `dist/`, copy it to `dist/models/`.

For long-term use, place the executable, optional models and any platform-specific `helpers/` in a dedicated directory. Leave any existing `data/` directory behind when creating a fresh instance.

Open [http://127.0.0.1:7878/](http://127.0.0.1:7878/) and create the administrator account. Upload a file or photo to get started. **The interface is in Simplified Chinese.** This guide includes the Chinese labels for key controls.

> **The server uses `data/`, `models/` and `helpers/` beside the executable.** Running the server from `dist/` uses `dist/data/`. Version 0.9.0 uses a new database schema. It cannot open or migrate 0.8.0 or earlier instances or backups. Keep the previous executable and its entire installation directory while trying this version in a separate empty directory.
>
> **Updating from the previous 0.9.0 build?** Shut down and keep a copy of the old program and data first. On the first writable open of a matching database, this build adds a table for album upload destinations. The previous program cannot open the updated database or new backups. Use your pre-upgrade copy to roll back.

## Running the server

From the directory containing the executable, run `./cloud-drive` on macOS or Linux, or `.\cloud-drive.exe` on Windows. Leave the terminal open. The first person to complete setup becomes the owner, so set up the account on a trusted computer. There are no preset credentials. The initial 50 GB quota is adjustable.

- **Network access.** By default the server listens only on `127.0.0.1`. Use `--port 7879` to change the port. See below to connect a phone or another computer.
- **Shutdown.** Choose **Admin → Overview → Safe shutdown** (管理员 → 概览 → 安全停机), or press Ctrl+C in the terminal. Wait for `已安全停止` before moving the directory. Closing the browser leaves the server running.
- **Account recovery.** Sessions last seven days. If you forget the owner password, stop the server and run `./cloud-drive --reset-owner`. Type `RESET` to confirm. The terminal prints a new password and the server invalidates existing administrator sessions. Sign in and change the password under **Settings → Account and data → Change password** (个人设置 → 账号与数据 → 修改密码).
- **Disk access.** Use a writable local directory. Keep sync tools from modifying the data directory while the server is running. The executable does not register a background service or start at login.

### Connecting a phone or another computer

**Use only a trusted network.** HTTP transmits credentials and files without encryption. Create the first administrator account on the host computer.

1. On the host, open **Admin → System settings → Access** (管理员 → 系统设置 → 访问范围), check the suggested private IPv4 address and port, confirm that you trust the network, and choose **开启局域网访问**. You can also start the server with `.\cloud-drive.exe --lan` on Windows or `./cloud-drive --lan` on macOS and Linux.
2. On your other device, open the **LAN address** displayed in the terminal or admin panel, such as `http://192.168.1.10:7878/`. Sign in with your drive account. Each device's `127.0.0.1` points to itself. Enable LAN access for individual shared links under **Manage shares** (分享管理).
3. Turn access off from the host's **访问范围** panel. Turning it off or restarting disconnects remote devices and revokes LAN sessions and sharing grants. Starting again with `--lan` opens a fresh listener.

For multiple network adapters, specify the host address explicitly, for example `./cloud-drive --lan 192.168.1.10 --port 7879`. Check that the devices can reach each other, guest network isolation is off, and the firewall permits the server on your trusted private network.

## Finding your way around

The desktop sidebar groups content, organization and management. On mobile, the bottom bar has **My Files**, **Media**, **Tasks & History** and **More**. Each section of Organize & Find, Tasks & History, Space and Settings has an address such as `#tasks/uploads` or `#settings/privacy`. Use browser Back, Forward, reload or a bookmark to revisit a section.

On short screens or at high zoom, scroll through the toolbar, file list and status area. The sidebar and details panel scroll independently. Long dialogs scroll from the title to the last action. Press Esc to dismiss an idle dialog.

| Task | Where to go |
| --- | --- |
| Browse media | Choose **Media** (媒体空间) in the sidebar or the mobile bottom bar. Upload photos and videos, pair Live Photos, organize albums and people, explore places or search the library. |
| Find a file or setting | Search from My Files to match names, descriptions, tags, document text and image text. The **Features and settings** (功能与设置) group lists entries available to your account. An administrator can search for `并行处理` to focus the parallel processing control without changing it. |
| Edit a description | Select **Add description** (添加描述) in the details panel or use **More**. Save an empty description to clear it. Descriptions allow up to 2,000 characters and survive renames and version changes. Copies can be edited independently. |
| Organize files | In **My Files** (我的文件), click to select and double-click or press Enter to open. On mobile, tap the row to open it. Select one item and open **More** to rename, copy, favorite, tag or inspect versions. With several checkboxes selected, **More** offers batch rename, copy and export where available. |
| Upload or download | Select several files or drag them into a folder. **Import options → Upload folder** (导入方式 → 上传文件夹) creates a new folder before receiving files. Download a folder or selection as a ZIP. |
| Resolve a conflict | Under **Tasks & History** (任务与记录), open **Upload space** (上传空间) for transfers or **File tasks** (文件任务) for saved plans and batches. Check the reason, rename the item, choose another destination or free space, then retry. |
| Undo a change | Review the old name and location under **Tasks & History → Activity** (任务与记录 → 操作记录) to undo an unchanged rename or move. Restore items from **Trash** (回收站). Permanent deletion is irreversible. |
| Update a file | Choose **Upload new version** (上传新版本) in file details. Download, restore or delete previous versions. Restoring keeps the current version in history. Share links stay pinned to the version originally shared. |
| Control sharing | In **Manage shares**, set an access code and expiration, or pause, resume or revoke a link. Moving a member to Trash immediately revokes the link. Restoring the file leaves that link revoked. |
| Reset preferences | **Settings → Browsing and motion → Reset preferences** (个人设置 → 浏览与动效 → 重置偏好) restores display, upload speed and notification defaults. Your pinned folders, saved views and history stay intact. |
| Reduce motion | **Settings → Browsing and motion → Interface motion** (个人设置 → 浏览与动效 → 界面动效) follows your system by default. Choose **Reduce motion** (减少动态效果) to keep text and icons without animations. Search for `界面动效` to jump to this control. |
| Keep file positions stable | Desktop views reserve room for details. Turn off **Auto-show details** (自动显示详情栏) under Settings → Browsing and motion (个人设置 → 浏览与动效) to use the full width. You can still open details from **More** (更多 → 查看详情). |
| Restore site defaults | **Admin → System settings → Restore defaults** (管理员 → 系统设置 → 恢复默认值) fills in a draft. Review and confirm to apply changes, or discard the draft with **Undo changes** (撤销修改). |
| Manage accounts | **Admin → Accounts and quotas** (管理员 → 账号与配额) lets you change quotas, reset passwords and enable or disable accounts. Disabling ends sessions and revokes shares. To delete an account, disable it and confirm its name. The owner account cannot be deleted. |

Preview support for images, audio, video, PDFs and text depends on your browser. Browser folder uploads rely on relative paths and skip empty folders. ZIP downloads preserve empty folders already in the drive. Your browser manages local downloads and exported copies.

## Reset and recovery

| Your goal | Where to go | What stays intact |
| --- | --- | --- |
| Restore personal defaults | **Settings → Browsing and motion → Reset preferences** (个人设置 → 浏览与动效 → 重置偏好) restores list view, automatic details, system motion, unlimited upload speed, progress and share expiry reminders, and a 90% quota warning. | Recording choices and history for recent items, playback and daily usage, plus pinned folders and saved views. |
| Stop recording or clear history | **Settings → History and privacy** (个人设置 → 记录与隐私) controls recent items and playback separately. Manage daily usage in **Space → Usage trends** (空间 → 容量趋势). | Turning recording off keeps existing entries. Clearing one history leaves other histories and originals intact. |
| Remove a shortcut or saved search | **Organize & Find → Locations and views** (整理与查找 → 位置与视图). | The original folder, photos and files. |
| Restore indexing resources | In **Admin → Background indexing** (管理员 → 后台索引), choose **Restore defaults** (恢复默认值), review the draft and select **Save resource settings** (保存资源设置). Reload if another page saved newer settings. | Existing indexes, personal pauses and category pauses. |

### If the settings page is unavailable

Stop the server and wait for it to exit. From the directory containing the executable, run `./cloud-drive --reset-settings` on macOS or Linux, or `.\cloud-drive.exe --reset-settings` on Windows. Check the data directory displayed in the terminal. Type `RESET SETTINGS` to confirm. Any other input cancels the command.

This restores defaults for general site settings, media analysis switches and indexing resources. It **pauses site-wide background indexing**. Document, image and video frame text search, capture information, location, thumbnails and visual indexing default to on. The sampling interval returns to one second. Face, scene, semantic and speech analysis default to off. Existing indexes remain available to enabled searches. The command preserves accounts, personal data, originals, models, backups, Trash rules and maintenance schedules.

The command works only on an existing instance and exits without starting the server. Restart it, check **Admin → System settings** and **Media indexes**, then select **Admin → Background indexing → Resume all indexing** (管理员 → 后台索引 → 继续全部索引). Individual category and account pauses remain in effect. If the database is missing or incompatible, or a restore is incomplete, preserve the directory and check the installation and backups.

## Media library

![Photos grouped by month with sorting, multi-selection and slideshow controls.](docs/screenshots/photos.png)

**Where media files go.** Images you import or file by month in **My Files** (我的文件) stay in folders. To add pictures to the separate library, open **Media → Upload photos and videos** (媒体空间 → 上传照片和视频) or drag them into Media. The server checks the file header and dimensions for JPEG, PNG, WebP, GIF, BMP, HEIC and HEIF images. Standalone MP4, MOV, M4V, WebM, MKV and AVI videos are also supported. Items can share a filename and still have separate identities.

Both spaces share your quota and use the same storage. Two identical 10 MB photos count as 20 MB toward your quota. With deduplication enabled, the server stores just 10 MB of image data. Adding a photo to several albums costs no extra space.

**Regular albums.** Create or open an album in **Media → Albums**. Upload, drop files or pair a Live Photo there to save each item in the library and add it to the open album. Use **Add from library** (从媒体库添加) for existing items, or **Add to album** (添加到相册) from the library, search results or a preview. Moving between albums affects only those two memberships. Removing an item from an album preserves the original. If an album disappears during upload, choose another album or keep just the library item in **Tasks & History → Upload space**. No second upload is needed.

**Live Photos.** Choose **Add Live Photo** (添加实况照片) in your browser. Select the still image and its companion MOV or MP4, check the names and combined size, then confirm. You decide which files belong together. The app never pairs files by name, reads your phone’s photo library or starts a phone backup. Uploading only the still image creates a regular photo.

Each file uploads and passes verification separately. The server saves both together. If interrupted, resume from **Tasks & History → Upload space** (任务与记录 → 上传空间). Choose **Add Live Photo** on a verified upload to pair it again. You can also download it, save it separately or discard it.

A Live Photo appears as one item. Both originals count toward your quota and stay together when you share, archive, trash, restore, permanently delete or back up the item. You can preview and download both files. Version cleanup leaves the companion video intact. HEIC display and MOV or HEVC playback depend on your browser and device. The server does no transcoding, so you can still download the originals if playback fails.

> **Before sharing**, check the original files for timestamps, GPS coordinates and other EXIF data. Editing a location in Media leaves the original metadata intact.

**Browse and organize.** Browse by capture or upload time, group by year, month or day, step through images or start a slideshow. You can correct the capture time or location, revert to the original values and tag people or fix face matches. The offline map estimates place names from nearby locations. Filter by distance or by the visible map area. Deleting an album leaves its photos in the library.

After searching Media, choose **Save smart album** (保存智能相册). Open **Albums → Smart albums** (相册 → 智能相册) to run the search again. Duplicate and similar image reports suggest candidates for you to review.

**Copy or move between spaces.** Select images or videos and choose the destination space. Review the effects before you confirm.

- **Copy** creates a separate item with the current original, description and tags. It counts toward your quota. If a file has version history, copy its current version.
- **Move** preserves favorites and share links without using additional quota. Moving an item out of Media removes its album memberships and manual time and location changes. People tags and analysis results stay with the content.
- **Live Photos** can be exported as a ZIP containing both originals. Importing a personal export writes to My Files. Use a full backup to preserve photo relationships, manual corrections and indexes.

**Media indexes.** In **Admin → Media indexes** (管理员 → 媒体索引), capture information, location, thumbnails and visual indexing are enabled by default. Face grouping, scenes, objects, semantic search and video speech are opt-in. Video frame text uses the image and video OCR switch under **System settings**. Analysis and queries run locally. See [background indexing](#background-indexing) and the [design and handoff notes in Chinese](docs/媒体空间与统一索引.md).

### Video analysis and search

- Keep a video in **My Files** or **Media**. Both spaces offer the same search fields. Select **More → Tag and correct people** (标记与纠正人物) to identify people in either space. Copies referencing the same stored content share analysis and corrections within one account. Names, descriptions and tags belong to each item. Restoring a retained version reuses its index. With deduplication disabled, separate uploads share results after consolidation.
- Combine **Person**, **On-screen text** (画面文字), **Video speech** (视频语音), **Scenes**, **Semantic search** and **Space** in advanced search. Conditions apply to the same video and can match at different times. Opening a result jumps to the first matching time before considering the saved playback position. Use the previous and next controls to inspect other matches. A manual tag for an entire video has no timestamp.
- Storage and downloads work without optional tools. Use the following commands for `dist/helpers/`. Add `--directory "program directory"` for another installation. Transcription also requires `models/ggml-base.bin`. Building the speech tool requires CMake and a C++ compiler. Refresh **Admin → Media indexes** and retry failed tasks under **Background indexing**.

```sh
python3 repo.py media --install
python3 repo.py media --speech --install
```

The visual index samples once per second by default. OCR, face grouping, scene and semantic analysis select up to 64 keyframes. If the visual index is unavailable, these analyses can use up to eight evenly spaced frames. Brief appearances can be missed. Optional speech transcription supports videos up to 30 minutes long. Live Photos are indexed by their still image. Playback depends on the browser and codecs. See the [local video tools guide in Chinese](docs/视频分析工具.md).

### Optional local models

**Deploying from source.** Choose **Download models** (拉取模型) in the terminal menu or use the commands below. Separate multiple IDs with commas. Downloads skip verified files and can be retried. Add `--offline` to reuse only local files.

| Command | Result |
| --- | --- |
| `python3 repo.py models list` | Show available models, sizes and local status in this checkout |
| `python3 repo.py models pull faces,clip` | Get the face and Chinese image–text models, runtime files and licenses |
| `python3 repo.py models pull speech` | Get `ggml-base.bin` without compiling the speech tool |
| `python3 repo.py models pull all` | Get all three model packs, about 358 MB in total |

The model command writes to `models/` in the repository root. It leaves `dist/models/` and analysis settings untouched. The server reads only the `models/` next to its executable. Keep the licenses when copying files. Install [video tools](docs/视频分析工具.md) separately if needed. See the [build guide in Chinese](docs/构建.md#媒体模型和离线资源).

**Managing a running server.** Only a local administrator can manage the two [visual model packs](docs/照片分析模型.md) in the web interface. Avoid simultaneous writes from the script and web interface. After manually copying models, choose **Refresh model status** (刷新模型状态).

1. Sign in as the administrator on the host computer using its local address. Open **Admin → Media indexes → Media analysis models** (管理员 → 媒体索引 → 媒体分析模型) and choose **Download and install** (下载并安装). The two fixed packs provide face grouping (7.41 MB) and Chinese image–text matching for scenes, objects and semantic search (202.23 MB). OCR is already bundled.
2. The host downloads from fixed sources, verifies sizes and SHA-256 hashes and installs into the running instance’s `models/` directory. You can close the browser and return to check progress, cancel a download, retry, verify or repair a pack. Restart an interrupted download manually after server shutdown.
3. Enable the features you want. All three are off by default. Try **Advanced search → Semantic search** (高级搜索 → 语义搜索) with a Chinese phrase such as `一只猫` (“a cat”). Review suggested matches before organizing photos. The host can analyze still images from JPEG, PNG, WebP, BMP and GIF files. Your browser may display other formats such as HEIC that the host cannot analyze.
4. To remove a pack, turn off every feature that uses it, then confirm **Remove** (移除). Photos, manual tags and existing indexes stay intact.

## Organizing and transferring files

| Task | How it works |
| --- | --- |
| Rename in bulk | Select several items, choose **More → Batch rename** (更多 → 批量重命名), then add a prefix, suffix or number, or replace text. Edit individual names in the preview. The server checks every name and revision together, so you can swap names. Preview an undo in **Tasks & History → Activity** if the items have stayed unchanged. |
| Run a batch | Submit one confirmed list to move, copy, trash, restore or permanently delete items, including emptying Trash. The server checks and processes each item even after you close the page. Under **Tasks & History → File tasks** (任务与记录 → 文件任务), pause or resume the batch, resolve a conflict, skip the item or stop remaining work. Completed changes stay in place and retries skip successes. The panel shows the last 20 batch results. |
| Pin folders and save views | Choose **Pin folder** (添加常用位置) in a folder or **Save view** (保存视图) in search results. Open or remove either in **Organize & Find → Locations and views** (整理与查找 → 位置与视图). A view reruns your keywords, filters, scope and sort order against current data. |
| Find duplicates | **Organize & Find → Duplicate files** (整理与查找 → 重复文件) groups current files by SHA-256 and shows paths, version storage and share links for manual review. |
| Find similar images | Start a report in **Organize & Find → Similar images** (整理与查找 → 相似图片) for both spaces or **Media → Duplicates and similar images** (媒体空间 → 重复与相似) for the library alone. The host groups pictures by brightness patterns and average color even after you close the page. Rerunning replaces the report for that scope. Pause, resume, stop, retry failures or clear groups. Matches can be wrong. Reports never merge or delete files automatically. |
| Import changes | In the destination folder, choose **Import options → Incremental import and photo archiving** (导入方式 → 增量导入与照片归档). Your browser computes SHA-256 in chunks and skips files whose path, name and content all match. Name conflicts wait for your decision. You can explicitly save changed files as new versions. |
| File photos by month | The importer reads capture dates from EXIF in the first 1 MiB of each JPEG. Review the year and month groups. Choose a month for undated photos or skip them. The importer creates missing folders before queuing uploads. Those folders remain if you cancel. |
| Manage uploads | In **Tasks & History → Upload space**, pause the queue, move a waiting file to the front or remove it. Active uploads have their own pause control. **Settings → Uploads and reminders → Upload speed limit** (个人设置 → 上传与提醒 → 上传限速) caps the page’s total upload speed in KiB/s. Set it to zero for unlimited speed. Review failures together and recheck destinations before retrying. |
| Preview files | Rotate and zoom images, read text, page through PDFs, browse ZIP contents and read extracted Office text without the original layout. Audio and video support local VTT and SRT subtitles. Playback history is off by default. Disable or clear it in Settings. |
| Manage versions | Compare UTF-8 text line by line, add notes and mark versions to keep. Preview cleanup by age or count. Cleanup skips the current version, protected versions and versions used by unexpired shares. Permanently deleting a file deletes every version. |
| Share specific versions | Select multiple files and choose a version for each under **Share link** (分享链接). Recipients see files in selection order with each Live Photo video immediately after its still. In **Manage shares** (分享管理), inspect the list, revoke links in bulk, or pause and resume sharing. By default, the app reminds you three days before expiry. Moving any member to Trash revokes the entire link. |
| Review tasks | **Tasks & History → Activity** (任务与记录 → 操作记录) shows failures and recent outcomes. **Export task details** (导出任务明细) downloads task details as JSON, omitting passwords, access codes and link tokens. The page shows up to 500 actions and 100 failures. |

### Export and reimport

- Choose **Download ZIP** (打包下载) for a folder archive. For versions, a manifest or a split archive, select items and choose **More → Export files** (更多 → 导出文件). **Settings → Account and data → Export personal data** (个人设置 → 账号与数据 → 导出个人数据) can also include preferences, pinned folders, saved views, recent items, playback positions, items in Trash and verified uploads awaiting save. Choose current versions, historical versions or both. The manifest includes SHA-256 hashes for individual files and has its own checksum.
- Split volumes are consecutive pieces of a single ZIP. Select all pieces together in **Import options → Import export package** (导入方式 → 导入导出包). To extract manually, concatenate the pieces in numerical order first. Closing the export panel or reaching the 15-minute limit removes the temporary server copy. Downloads stay with you.
- Select files, preview conflicts and skip or number duplicates before importing. Verified files enter the regular upload flow. Historical versions become separate files. Existing originals stay intact. Import leaves out version relationships, original tags and descriptions, and account settings. To preserve the full instance, use a full backup or move the entire installation directory.

## Search by image

To find a video from a screenshot, use **Search by image** (以图搜图) next to the search box. Choose a local image, paste or drop a screenshot, or select an image already in the drive. You can also start from a picture preview or the current video frame.

1. Drag to crop out playback controls or black borders. Enter percentages to fine-tune the selection, or restore the full image.
2. Choose **Same frame** (相同画面) to look for the original, **Similar frame** (相似画面) for related layouts and colours, or **Similar content** (相似内容) for semantic matches. The last option requires the local CLIP model and semantic search. The default combines available methods and prioritizes close visual matches.
3. Start the search, then narrow the results by space, keywords or advanced filters. Open a video to jump to the strongest match. Use the previous and next controls to inspect other timestamps. Scores are ranking hints.
4. Click the thumbnail to adjust your query. Removing the picture or leaving search releases the query. Only the selected region goes to your server. The query image stays out of the upload queue, quota, history, saved views and backups.

![Cropping a screenshot and choosing how to match it](docs/screenshots/visual.png)

In **Admin → Media indexes → Search by image**, inspect usage or change the sampling interval to 1, 2 or 5 seconds. Changes apply to future indexing. Rebuild explicitly to update existing results. Video indexing requires the [local decoder](docs/视频分析工具.md). Very long videos use wider intervals. See the [design and verification notes in Chinese](docs/视觉索引与以图搜图.md).

## Search

![A compound search highlights matches in document text and links to the original folders.](docs/screenshots/results.png)

The top search box shows its scope before you type. It normally searches active items in both spaces. Searching from Media, an open album or Trash starts within that view. Above the results, change the space, choose active items, trashed items or both, or narrow the search to a folder and its subfolders or a specific album. Exiting an album search returns you to the original album.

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

- **Tasks & History → Background indexing** (任务与记录 → 后台索引) shows progress and failure reasons for your account. Retry one failed item or all failures. Pause all indexing or just one category. Unpublished work resumes from the beginning of that item. Existing results stay searchable and your pause survives a restart.
- **Admin → Background indexing** (管理员 → 后台索引) controls indexing across all accounts. Resuming it site-wide preserves each account’s own pauses. Start similar-image reports separately. Manage submitted batches under **Tasks & History → File tasks**.
- **Indexing resources** (索引资源设置) defaults to sequential processing, a 100 ms interval, a 1 GiB memory budget and manual retries. The administrator can choose sequential processing or parallel document and image processing, set the interval between tasks and configure automatic retries and memory budget. Image inference runs one item at a time. The budget limits image dimensions and the V8 heap. Models, runtime libraries and the server use additional memory. Total process and system memory use can exceed this budget.

Document, image and video frame text search are enabled by default in **Admin → System settings** (管理员 → 系统设置). Rebuild or clear them in **Admin → Storage maintenance → Text indexes** (管理员 → 存储维护 → 文字索引). **Admin → Media indexes** (管理员 → 媒体索引) has the corresponding media controls. These changes apply to all accounts.

| Action | Effect |
| --- | --- |
| Disable a feature | Stops extraction and matching for that category. Keeps the index and text coordinates. Re-enabling reuses valid results and fills gaps once processing is active. |
| Rebuild | Available while enabled. Replaces each result only after the new calculation succeeds. Failed items keep their previous results. |
| Clear | Disable the feature first and confirm separately. Removes that category’s automatic results. Originals, manual corrections and existing backups stay intact. Enabling it again requires fresh computation. |

Indexes and optional models are outside personal quotas. SQLite can reuse cleared pages even if the database file stays the same size.

## Uploads and quota

**Available quota = limit − current files and media − previous versions − Trash − upload reservations.** The app displays decimal units and counts every byte.

1. **Reserve space.** Each upload task records the file name, destination and automatic save option and reserves the full file size. If you lack quota, the task waits before accepting any chunks. Keep the tab open while files are queued in the browser or still sending bytes.
2. **Resume an upload.** Chunks go into temporary storage. After a refresh or restart, open **Tasks & History → Upload space** (任务与记录 → 上传空间) and select the original file again. The browser checks the chunks already received before sending the rest. By default, you have 24 hours to resume an inactive upload. You can extend that period. The server removes expired uploads at startup and every 10 minutes.
3. **Save or resolve a conflict.** After the final chunk arrives, the server verifies the upload even if you close the browser. It tries to save once if automatic saving was enabled for that task, the default for ordinary uploads. Live Photos still require confirmation of the pair. If a name conflicts, the destination changes or someone updates the target version, the original remains intact and the verified upload stays available until you save or discard it. Saving converts the reservation into used space, so it can succeed even with zero quota left.
4. **Understand deduplication.** Two identical 1 GB files use 2 GB of your quota. Whole-file deduplication is on by default. The server checks the size, SHA-256 hash and actual bytes before storing a single copy. Accounts can share the underlying bytes while retaining separate permissions. Upload and verification still need temporary disk space for a full copy.
5. **Reclaim space.** Trash shows the estimated quota you will recover before you confirm permanent deletion. Admins can also see how many bytes the server expects to free on disk. A file version or verified upload can keep the same content in use. Existing backups remain unchanged.

Choosing **Handle later** (稍后处理) in the upload save dialog closes it and keeps the upload in Upload space. For a rename or move, choose **Add to pending** (加入待处理) to save a plan. Revisit, update or cancel plans in **Tasks & History → File tasks** (任务与记录 → 文件任务). Canceling a plan leaves the original item in place.

In **Admin → System settings** (管理员 → 系统设置), you can change automatic saving, upload retention, version history, deduplication for new writes and the default lifetime of new share links. Turning off deduplication leaves shared content intact. Turning off version history keeps existing versions and requires confirmation before overwriting a version.

## Storage and maintenance

The server looks for data beside its executable, regardless of the directory you launch it from. A lock prevents two instances from using the same data directory at once.

| Path beside the executable | Contents and cleanup |
| --- | --- |
| `models/` | Optional visual and speech models, plus visual model download staging. The server cleans staging after completion, cancellation or failure and checks for known leftovers at startup. Verify or remove models separately. Full backups exclude model files. |
| `helpers/` | Optional tools for backup, video and speech. Reinstall the tools for the destination platform. |
| `data/state/` | SQLite database and transaction files, including accounts, folders, settings, task progress, indexes, image text coordinates and similar-image reports. Avoid copying the database alone while the server is running. |
| `data/objects/` | Immutable file contents. The server reclaims unreferenced objects and records failed attempts for retry. |
| `data/staging/` | Uploads in progress and temporary download archives. The server removes archives after download and checks for tracked leftovers or reserved file names at startup. |
| `data/backups/` | Full ZIP backups. You can download or delete manual backups in Admin. |
| `data/maintenance/` | Temporary video samples and the backup and restore workspace, including the previous instance after a restore. Remove the old copy through Storage maintenance after verification. |
| `data/instance.lock` | The server releases the lock on shutdown. The empty file can stay in place. |

**Admin → Storage maintenance** (管理员 → 存储维护) shows disk space used by stored content and savings from deduplication. It excludes the database, upload chunks, backups, previous instances and file system overhead.

- **Check and clean up** (检查与清理) checks the database and object sizes and removes expired tasks.
- **Verify file contents** (校验文件内容) recomputes each SHA-256 hash.
- **Consolidate duplicates** (整理已有重复内容) merges identical content stored separately. Account quotas stay the same. Verification, consolidation and backups can delay other operations.

The server keeps activity records and the information it uses to prevent duplicate operations for 30 days. Clearing completed activity under **Tasks & History → Activity** leaves duplicate protection and admin records in place until expiry. **Admin → Activity log** (管理员 → 管理记录) includes changes to photo indexing, rebuilds, index removal, site-wide pauses and retries, and indexing resource settings. Personal pauses and retries appear only in the account’s own history. Trash cleanup is off by default. Verified uploads awaiting a decision and manual backups have no automatic expiry.

**Start over.** Shut down safely and rename the entire `data/` directory to preserve your old instance. Restart to return to first-time setup. Before switching back, stop the server and save any new data.

**Remove the service.** Stop the server and remove the executable, its entire `data/` directory and its optional `models/` and `helpers/` directories. Clear browser sessions, downloads and separately saved copies yourself.

### Space and scheduled tasks

- **Space → Quota details** (空间 → 配额明细) breaks down current files, media, previous versions, Trash and upload reservations. **Usage analysis** (占用分析) shows large files and folder sizes including previous versions. **Usage trends** (容量趋势) shows up to 90 days of history. Parent totals already include subfolders. Each UTC day retains its last sample. Switching off tracking stops new samples. You can clear existing samples manually or let them expire after 90 days.
- **Trash** (回收站) is shared. My Files and Media each have a shortcut that selects their own items. Switch scope at the top. Emptying Trash affects only the items you confirmed. Anything added later stays in Trash. Restoring a photo restores membership in surviving albums. Deleted albums and revoked links stay deleted.
- **Space → Automatic cleanup rules** (空间 → 自动清理规则) has separate rules for My Files and Media (文件空间自动清理规则 and 媒体空间自动清理规则). Both are off by default. Choose a retention period of 1–3,650 days. A new rule applies to items moved to Trash after you save it. You can also review the list and include existing items. The server checks hourly and skips an entire item if it contains a protected version. Restoring an item removes it from the schedule. Disabling a rule leaves Trash intact.
- **Storage maintenance** shows available disk space reported by the operating system and objects pending cleanup. The server checks free space before receiving chunks, exporting and preparing backups. It tries to reserve 8 MiB for the database and cleanup. Other writes, concurrent operations and database growth can still fill the disk.
- **Admin → Maintenance schedules** (管理员 → 维护计划) lets you enable, pause or disable periodic checks and scheduled backups independently. The server checks for due tasks every minute and runs at most one catch-up per missed schedule. Each check handles up to 64 objects and usually reads up to 64 MiB, finishing even a larger single object. It can skip objects verified in the last seven days if their size and modification time match. Manual full checks always recompute hashes.
- **Backup rotation** runs after a successful scheduled backup and keeps the configured number of copies. Manual backups are independent. Under **Admin → Backup and migration → Backup verification** (管理员 → 备份与迁移 → 备份验证), compare a backup with the live instance or another backup to see file changes and storage totals. A restore rehearsal verifies the contents in an isolated copy and removes it afterward. Downloadable health reports omit usernames, file names and paths.
- **Before upgrading**, make a manual backup and run **Upgrade check** (升级检查) to confirm the current program can restore it. Shut down safely, replace the executable in a separate copy and verify that copy. To roll back, stop the server, preserve the new directory and any new writes, then launch the complete old copy. The app never downloads or installs upgrades automatically.

## External backups

On the host, sign in as the owner and open **Admin → External backups → Manage storage** (管理员 → 外部备份 → 管理存储). Choose a separate existing local directory or a mounted network share. Direct WebDAV, SFTP and Samba (SMB) access uses the optional rclone helper. Run `python3 repo.py helper --install` for a binary in `dist/`, or add `--directory PATH` for another installation. Omit `--install` to check it offline. Use a dedicated account and read-only access for sources where possible.

Test the connection, then create a task. Each task has one direction. Deleting the source never mirrors that deletion to the destination.

| Goal | What to choose |
| --- | --- |
| Recover a lost server | Back up the entire site to a dedicated directory. Recovery points share unchanged blocks. Preserve the whole directory. |
| Open files on another computer | Back up a drive file or folder as ordinary files manually, on a timer or after changes settle. |
| Keep a copy of external files | For example, import a WebDAV spreadsheet into My Files every hour. Files count against the owner's logical quota. |

Update a copy or keep separate copies when content changes. Conflicts stop the task by default. Resolve them before retrying, or explicitly choose another name or replacement. Replacing files in the drive uses version protection. Rotation only applies to verified copies owned by that task. Rotated drive copies go to Trash and still count against quota. A retention count of zero keeps all copies. Jobs run on the server after the tab closes. Pause, resume, stop, disable, review history or remove a task in the same panel. Removing a task or connection preserves published files.

**Recover on an empty host.** Start the same release, create a temporary owner and reconnect the original storage. Choose 取回整站备份, the original directory and a recovery point. Downloading and verifying it creates a local ZIP without replacing the live site. Rehearse the restore before following the offline steps below. Restores omit external credentials and disable plans. Review connections and create a new task with a fresh directory for future site backups.

Protect the local database, including connection passwords, and the backup destination. Data is unencrypted at rest. Temporary transfers use `data/remote-work/`. See the [one-way backup design](docs/单向备份设计.md) in Chinese for recovery and retention details.

## Migration and recovery

Disable external backup plans before copying a live installation to another host. Reinstall the optional helper for the destination platform and review storage locations and permissions before enabling plans.

### Move to another computer

1. Review pending tasks and space usage in **Admin → Backup and migration → Migrate** (管理员 → 备份与迁移 → 迁移).
2. Shut down safely. Copy the executable and the entire `data/` directory. Include the entire `models/` directory if installed. When switching platforms, use a build of the same version and tools for the destination system.
3. Start the new instance and verify its contents. Keep the original directory until you finish checking. Run only one instance at a time.

### Create a full backup

Open **Admin → Backup and migration → Backup** (管理员 → 备份与迁移 → 备份). The ZIP includes accounts, settings, folders, files, descriptions, previous versions, Trash, saved operation plans, verified uploads awaiting save, photos, Live Photo videos, albums, people, manual corrections, and text and media indexes. It excludes incomplete uploads, sessions, share links and activity records.

**Local data and backup ZIPs are unencrypted.** Protect both. Keep a copy on a separate storage device to guard against disk failure.

The SQLite snapshot preserves completed indexes, video timestamps and image text coordinates, including results retained while a feature is disabled. Backups finish without waiting for pending extraction. A restore reuses completed results and keeps disabled features off. The host fills gaps when the feature and background processing are active and any required models are available. Similar-image reports are preserved, with in-progress analysis paused on restore. Restoring skips replay of batch file operations and leaves verified uploads awaiting your decision.

### Restore a full backup

Startup, offline password and settings resets, and restoration all check the same database schema. If the database is missing but objects or staged uploads remain, startup stops. Preserve the directory and check that the copy is complete.

Stop the server. Place a trusted backup from the same version in `data/backups/`, keeping its original file name. Allow enough space for both the old and restored instances. Run these commands beside the executable, substituting the actual ZIP name.

```sh
./cloud-drive --restore "backup-file-name.zip"
./cloud-drive
```

The server checks the archive structure, database and content hashes before switching instances. It keeps the old data in `data/maintenance/`. After restoration, access is local only, scheduled backups and periodic checks are paused, and automatic Trash cleanup is off. Sign in again, review the data and run **Storage maintenance → Verify file contents** (存储维护 → 校验文件内容) before removing the old copy or re-enabling schedules.

## Development and testing

The [development principles](AGENTS.md) explain how this project keeps shared rules consistent, makes operations safe to retry, and limits maintenance costs.

The Rust server uses Axum and Tokio. It limits concurrency for blocking work and serializes SQLite writes. Upload, verification, saving and storage reclamation are separate steps. The server checks operation IDs, chunk offsets, hashes and revisions so retries can safely resume. For OCR, photo analysis and semantic queries, the host launches the same executable as a child process on demand. It runs embedded V8 and WebAssembly and exits after a period of inactivity. The main process rechecks the account, version and settings before committing results. The repository bundles Vue 3, JavaScript, CSS and Lucide icons. See `web/` and the running server’s `/licenses` page for licenses.

Independent tests run in parallel. Omit `--jobs` for automatic scheduling. For routine checks, run `python3 repo.py test --all`. The full suite also requires a browser and real test data. The first run may download models, helpers and sample images, and compile the speech tool. See the [build guide](docs/构建.md#测试需要哪些额外工具) for prerequisites.

`python3 repo.py clean` removes intermediate build files and the current platform’s executable in `dist/`. It keeps downloaded resources. `clean --all` also removes [known models, tools and test samples](docs/构建.md#文件边界与失败处理). Both commands preserve drive data, manually deployed `dist/models/` and your local Cargo cache. Stop affected programs before cleaning.

Run `python3 repo.py docs` after editing the design document or illustrations. The [developer guide](AGENTS.md) maps common scenarios to code and regression tests.

| Goal | Command | Build output |
| --- | --- | --- |
| File transfers, quota, trash, organization, sharing and versions | `python3 repo.py test --core` | Quick checks without a browser or external models |
| Video face detection, semantic analysis, image search and speech | `python3 repo.py test --models` | Real model tests without a browser. Compiling the speech tool requires CMake and a C++ compiler |
| [Choose modules](docs/构建.md#选择和重试测试模块) | `python3 repo.py test --only library,search` | Runs the selection and its prerequisites with bounded parallelism. Use `test --list` to see all modules. |
| Retry failed and blocked modules | `python3 repo.py test --failed` | Includes required steps and preserves `dist/`. Use `--jobs 1` for serial execution. |
| Rust unit tests only | `python3 repo.py test` | Keeps `dist/` intact |
| Check docs, formatting, Clippy, repository tools, Rust tests and all API suites | `python3 repo.py test --all` | Builds incrementally in `.work/` and preserves `dist/` on success or failure |
| Include browser interaction, zoom and scrolling | `python3 repo.py test --ui` | Includes `--all` and preserves `dist/` |
| Run the full suite | `python3 repo.py test --full` | Rebuilds test artifacts, runs browser and real resource tests and preserves `dist/`. |
| Clean build, verify and publish the executable | `python3 repo.py verify --ui` | Checks docs before cleaning and publishes only after all checks pass. Omit `--ui` to skip browser tests |

The `--offline` flag restricts Cargo’s network access. Dependency build scripts may still download files. Browser tests need Node.js, Playwright and Chromium. Tests run in temporary instances under `.work/`. To rerun one suite on macOS or Linux, run `python3 repo.py test --only build` first, then use a command such as `PROFILE=release ./dev python3 -B tests/jobs.py` or `PROFILE=release ./dev node tests/ui.cjs`.

Standard verification runs without optional media models. The [model guide](docs/照片分析模型.md#来源与复测) explains separate tests for real downloads and inference.

**Scope and compatibility.** This version has been built and tested natively on Apple Silicon macOS and Windows x64. Native Linux builds remain unverified. The app loads each account’s directory, version and photo metadata into the browser, which suits personal collections. Cross-device sync, automatic phone backups and automatic upgrades are outside this release.

Further documentation in Chinese includes the [product design principles](docs/面向人类的产品设计原则.md), the [0.6.0 redesign](docs/面向人类的产品重设计.md), [build instructions](docs/构建.md), the [design document](docs/网盘设计方案.md), an [offline HTML copy](docs/网盘设计方案.html), [background tasks and match navigation](docs/后台任务与搜索定位.md) and the [photo model guide](docs/照片分析模型.md). The design document distinguishes shipped features from future plans.
