# StreamDock

StreamDock 是一个本地优先的媒体解析与文件处理工作台。它将多平台视频解析、文件格式转换、字幕处理、PDF 深度解析和异步任务管理集中在同一个 FastAPI Web 应用中，结果默认保存在用户指定的本地目录。

> 请仅处理你拥有或已获授权使用的内容，并遵守来源平台条款与当地法律。

## 项目界面

<p align="center">
  <img src="docs/images/streamdock-home.png" alt="StreamDock 产品首页" width="100%" />
</p>

<table>
  <tr>
    <td width="50%" align="center"><strong>文件转换中心</strong></td>
    <td width="50%" align="center"><strong>网页存档工作台</strong></td>
  </tr>
  <tr>
    <td><img src="docs/images/streamdock-convert.png" alt="StreamDock 文件转换中心" /></td>
    <td><img src="docs/images/streamdock-web-archive.png" alt="StreamDock 网页存档工作台" /></td>
  </tr>
</table>

<table>
  <tr>
    <td width="50%" align="center"><strong>文件转换能力矩阵</strong></td>
    <td width="50%" align="center"><strong>平台解析能力</strong></td>
  </tr>
  <tr>
    <td><img src="docs/images/streamdock-conversion-matrix.png" alt="StreamDock 文件转换能力矩阵" /></td>
    <td><img src="docs/images/streamdock-platform-capabilities.png" alt="StreamDock 平台解析能力" /></td>
  </tr>
</table>

截图来自当前代码在本机 `1440 × 900` 视口下的实际运行页面。

## 功能概览

### 多平台媒体解析

- 统一处理链接识别、短链还原、作品信息提取、候选流分析、清晰度选择、下载和输出校验。
- 优先使用页面或接口中的结构化数据，失败时可回退到 Playwright 浏览器播放态。
- 支持视频、音频、图文作品、封面和原生字幕等资源；分离的音视频流通过 FFmpeg 合并。
- 视频文件校验完成后即可结束媒体任务，ASR/OCR 字幕识别在独立后台队列继续执行。

| 平台 | 主要能力 |
| --- | --- |
| 抖音 | 分享文案与短链解析、视频及图文下载、无水印图片集、封面保存、浏览器登录态 |
| Bilibili | DASH、progressive `durl`、多档画质、音视频合并、可选 Cookie |
| 快手 | 视频候选源、HLS 下载与合并 |
| 小红书 | 视频、图文识别、浏览器回退 |
| 微博 | 视频变体识别、浏览器回退 |
| 视频号 | 分享链接、预览接口、浏览器回退 |
| YouTube | 公开视频格式枚举、音视频合并 |
| TikTok | 公开分享页、候选源与浏览器回退 |
| X / Twitter | 推文原生视频、公开 SDK 兜底与码率选择 |

支持单项与批量媒体任务、封面保存、后台字幕生成，以及任务暂停、恢复和重试。平台访问条件以当前账号权限和登录状态为准。

### 文件格式转换

- 当前能力矩阵登记了 179 条转换记录；合并格式别名后为 **173 条转换路径、74 种格式**，其中 157 条为本地能力，16 条为专业工具建议。
- 成熟路径使用 Pillow、openpyxl、python-docx、FFmpeg 等本地引擎。
- Office 与开放文档格式可调用 LibreOffice；复杂排版、公式、批注和动画可能有损。
- 支持格式探测、目标格式校验、同格式批量任务、可编辑的待处理清单、批次历史恢复、超时控制和结果打开。
- 工作台可直接选择文件夹打包为 ZIP / TAR.GZ；在支持 File System Access API 的浏览器中会保留空目录。
- 已完成的视频任务可单独生成或重做字幕，编辑器会关联原视频与选中字幕轨，修订版可保存回原任务。
- 每个转换任务使用独立的输入/输出工作区；下载接口按任务 ID 读取带 SHA-256 清单的不可变产物，用户目录中的同名发布文件不会反向污染历史任务。
- 对暂不适合本地处理的复杂格式给出专业工具建议，而不是伪造转换结果。

<details>
<summary><strong>展开查看完整文件转换矩阵</strong></summary>

> `stable` 与 `basic` 合并格式别名后共 157 条本地路径；实际可用性仍取决于 FFmpeg、LibreOffice、PDF 引擎等运行时依赖。`vendor` 共 16 条，仅提供专业工具建议。下表按原始登记列出，包含 `jpeg`、`markdown` 等别名。

| 分类 | 转换路径 |
| --- | --- |
| 数据表格（23） | `csv → xlsx/json/tsv/txt`；`tsv → csv/xlsx/json`；`xlsx → csv/json/tsv`；`json → csv/xlsx/txt/yaml/xml/toml`；`txt → csv/xlsx`；`ndjson → json/csv`；`yaml/xml/toml → json` |
| 图片（28） | `png → jpg/webp/bmp/tiff/ico/ppm/gif`；`jpg → png/webp/bmp/tiff/ico`；`jpeg → png/webp`；`webp/bmp/tiff/ico/ppm → png/jpg`；`pgm/pbm/pnm → png`；`gif → png` |
| 音频（25） | `mp3 → wav/m4a/aac/flac/ogg/opus`；`wav → mp3/m4a/flac/ogg`；`m4a → mp3/wav/aac`；`aac/flac/aiff/wma/amr → mp3/wav`；`ogg/opus → mp3` |
| 视频（19） | `mp4 → mp3/wav/m4a/gif/webm`；`mov → mp4/gif/webm`；`mkv → mp4/webm`；`webm/avi/flv → mp4/gif`；`m4v/3gp/ts → mp4` |
| 字幕（7） | `srt ↔ vtt`；`ass → srt/vtt`；`txt → srt`；`lrc → srt/vtt` |
| 压缩包（14） | `zip/tar/tar.gz → folder` 及相互打包转换；`gz/bz2 → folder`；`folder → zip/tar.gz`；`7z/rar → folder/zip` |
| 轻文档（20） | `md/markdown → html/txt/docx/pdf`；`html → txt/md/docx/pdf`；`txt → html/md/docx/rtf/pdf`；`rtf → txt/html/docx` |
| Office 基础（20） | `docx → txt/html/md/rtf/pdf`；`doc/odt → docx/txt/html`；`ppt/odp → pptx`；`pptx → pdf`；`xls/ods → xlsx/csv`；`xlsx → pdf/html` |
| 电子书（4） | `epub → txt/html/md/pdf` |
| 矢量图文档（3） | `svg → png/jpg/pdf` |
| 专业工具建议（16） | `pptx → png`；`pdf → docx/xlsx/pptx`；`scan-pdf/image-ocr → docx/xlsx`；`complex-docx/complex-pptx → pdf`；`cad → pdf/png`；`psd → png`；`ai → pdf`；`sketch → figma`；`figma → pdf` |

</details>

### 字幕工作台

- 导入并解析 SRT、VTT 和 TXT。
- 在浏览器中编辑字幕时间轴与文本，并导出为 SRT、VTT 或 TXT。
- 媒体解析按“平台原生字幕 → ASR → 画面 OCR”顺序补充字幕。
- ASR/OCR 失败不会覆盖已经成功下载的视频结果。
- 中文语音识别结果默认用 OpenCC 转为简体；已有繁体字幕可在字幕工作台点击“转为简体中文”，确认后导出或保存新版本。转换不改变时间轴，导入原文不会自动改写。

### PDF 深度解析

- 分析文本层、图片比例和页面特征，推荐自动、文本或 OCR 策略。
- 使用独立的 MinerU 环境执行深度解析，避免与主程序依赖冲突。
- 通过异步任务展示进度、结构化 Markdown、结果文件和归档状态。
- MinerU 不可用时会通过健康检查给出明确提示，不影响其他工作台使用。

### 网页存档

- 通过 Crawl4AI 渲染网页并提取完整 Markdown，保留标题、正文、表格、代码块和 Unicode 内容。
- 将页面图片下载到本地并重写 Markdown 链接，形成可离线阅读的存档目录。
- 可选传入用户授权的 Cookie 处理需要登录的页面，任务过程在本地队列中执行。

### 任务与运行状态

- 媒体、字幕、文件转换和 PDF 任务统一进入本地任务中心。
- 支持查看详情、重试、删除、清理已完成任务，以及暂停和恢复媒体等待队列。
- 生产环境使用 SQLite WAL 与事务持久化任务状态；服务异常退出后会标记未完成的后台工作，并避免并发更新互相覆盖。
- 错误目录提供结构化错误码、可重试状态和建议操作。
- 环境检查覆盖 Python、FFmpeg/FFprobe、Playwright、ASR、OCR、PDF 引擎和输出目录。

## 快速开始

StreamDock 的推荐部署方式是：**在需要使用它的电脑上安装并运行，然后通过本机浏览器访问**。默认只监听 `127.0.0.1`，不会向局域网或公网开放；用户选择的文件、输出目录、浏览器登录态和任务历史也都属于当前电脑。

### 环境要求

- Python 3.11+
- FFmpeg 和 FFprobe
- Git
- macOS、Linux 或 Windows（项目当前主要在 macOS 环境验证）
- 至少预留数 GB 磁盘空间；浏览器、ASR 和 PDF 模型会占用额外空间

安装后先确认基础命令可用：

```bash
python --version
ffmpeg -version
ffprobe -version
git --version
```

如果系统使用 `python3` 命令，请将后续示例中的 `python` 替换为 `python3`。

#### macOS

```bash
brew install python@3.11 ffmpeg
python3.11 --version
```

#### Ubuntu / Debian

```bash
sudo apt update
sudo apt install -y git python3 python3-venv python3-pip ffmpeg
python3 --version
```

如果系统自带 Python 低于 3.11，请先通过系统软件源、pyenv 或 Conda 安装 Python 3.11，再继续创建环境。

#### Windows

可以通过 winget 安装 Git、Python 3.11 和 FFmpeg：

```powershell
winget install --id Git.Git
winget install --id Python.Python.3.11
winget install --id Gyan.FFmpeg
```

安装后重新打开 PowerShell，并确认 `python`、`ffmpeg` 和 `ffprobe` 已加入 `PATH`。

### 拉取代码

```bash
git clone https://github.com/lkxdsb/stream-dock.git
cd stream-dock
```

### 创建 Python 环境

macOS / Linux：

```bash
# macOS Homebrew 可使用 python3.11；Linux 使用已确认版本不低于 3.11 的 python3
python3.11 -m venv .venv
source .venv/bin/activate

python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

如需在平台没有原生字幕时启用本地 ASR，再安装媒体可选依赖：

```bash
python -m pip install -r requirements-media.txt
```

Linux 如果命令名是 `python3`：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Windows PowerShell：

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1

python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

如果 PowerShell 禁止执行激活脚本，也可以不激活环境，直接使用：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

也可以使用 Conda：

```bash
conda create -n streamdock python=3.11 -y
conda activate streamdock
python -m pip install -r requirements.txt
```

### 安装浏览器解析组件

Playwright 用于抖音等平台的浏览器回退链路，建议安装：

```bash
python -m playwright install chromium
```

Ubuntu / Debian 如果提示缺少 Chromium 系统依赖：

```bash
python -m playwright install --with-deps chromium
```

### 命令行

在已安装依赖的 Python 环境中注册命令。

```bash
python -m pip install -e .
```

输入文件路径后，`sd` 会列出该文件可转换的格式，输入编号或格式名即可处理。多个文件会显示共同可用的目标格式。

```bash
sd ./report.csv
sd ./a.png ./b.jpg -o ./converted
```

脚本可通过 `--to` 指定目标，使用 `--json` 获取结构化结果。进度和诊断信息写入标准错误。

```bash
sd ./report.csv --to xlsx -o ./converted
sd ./photos --recursive --to webp -o ./webp
sd ./project --to zip -o ./archives
sd ./report.csv --to json --json
```

输入媒体链接或带链接的分享文案，会直接按默认画质下载，完成后退出；视频默认保存 MP4，音频保存 M4A，图文保存原图及 ZIP。需要时用参数指定格式或平台提供的画质标签，也可先探测可选流。

```bash
sd "链接或分享文案" -o ./downloads
sd "链接" --quality "1080P" --save-assets
sd "链接" --format mp3 -o ./audio
sd media probe "链接或分享文案"
sd media download "链接" -o ./downloads
sd media download "链接" --stream "sid:..." --save-assets
sd media download --input-file links.txt -o ./downloads
```

`--cookies-file` 可为本次命令导入 B站、抖音、快手、微博、小红书、视频号的 Cookie；配置成功不代表登录态已验证。`--save-assets` 保存封面和原生字幕，需要本地语音识别时可设置 `--subtitle-strategy native-asr`。画质取决于平台返回的资源与账号权限。

视频转换可设置码率、音频采样率和编码方式。默认使用软件编码；`videotoolbox` 仅适用于 MP4，需本机 FFmpeg 和 Apple 硬件支持，已知不支持时会在试运行和执行前明确报错。MP4 的正码率设置与 `--video-crf` 不能同时指定，VideoToolbox 也不接受 CRF。显式设置音频码率或正数采样率时，输入须含音轨；采样率 `0` 表示使用默认设置。

```bash
sd ./clip.mov --to mp4 --video-bitrate 2000 --audio-sample-rate 48000
sd ./clip.mov --to mp4 --hardware-acceleration videotoolbox
```

终端结果会显示作者、实际选中流、路径引擎、输出路径与批次汇总；范围限制、转换损失和附件警告写入标准错误。路径引擎说明所选转换路线使用的工具，包含备选引擎时不表示本次全部使用。媒体“结构校验通过”表示已检查文件结构，不代表已完整解码。

```bash
sd formats --from png
sd formats --media
sd doctor --for convert --from docx --to rtf
sd doctor
sd --help
```

完整命令名 `streamdock` 和 `python -m streamdock` 也可使用。默认输出目录为 `./streamdock-output`。无交互终端或设置 `--json` 时，需要使用 `--to` 明确转换目标，未提供时会返回候选格式及退出码 `2`。批量中任一项失败返回 `1`，全部成功或按设置跳过返回 `0`，Ctrl+C 取消返回 `130`。单项超时可使用 `--timeout` 调整。

### 启动

在项目目录中使用已安装依赖的 Python 环境运行以下命令，适用于 macOS、Linux 和 Windows。

```bash
python app.py
```

`python app.py` 默认在后台运行服务，就绪后输出访问地址和日志路径并返回。关闭启动终端后服务继续运行，重复执行会复用已运行的实例。

以下命令分别用于查看状态和停止后台服务。

```bash
python app.py status
python app.py stop
```

日志默认写入 `~/.streamdock/run/<项目标识>-<端口>/server.log`，启动时会显示实际路径。可通过 `STREAMDOCK_RUNTIME_DIR` 指定状态和日志目录，通过 `STREAMDOCK_PORT` 指定端口，管理服务时使用相同的配置。后台服务运行至手动停止、进程退出或系统关机。

需要前台调试时运行以下命令。日志直接显示在终端中，按 `Ctrl+C` 停止服务。

```powershell
python app.py --foreground
```

如果没有激活 Windows 虚拟环境：

```powershell
.\.venv\Scripts\python.exe app.py
```

启动成功后，在运行服务的电脑上打开 <http://127.0.0.1:8002>。

macOS 用户也可双击已有的 `start_streamdock.command` 或构建出的 `StreamDock.app`。它们调用同一个 `app.py` 入口并自动打开浏览器，优先使用 `STREAMDOCK_PYTHON` 指定的解释器，其次使用项目 `.venv/bin/python`，最后尝试 Conda 的 `jj` 环境。

### 验证安装

打开健康检查页面：

<http://127.0.0.1:8002/api/health>

或者在另一个终端中执行：

```bash
curl http://127.0.0.1:8002/api/health
curl 'http://127.0.0.1:8002/api/health/ready?outputPath=~/Downloads/StreamDock'
```

页面会分别显示 Python、FFmpeg/FFprobe、Playwright、图片/表格转换、ASR、OCR、PDF 引擎和输出目录状态。核心依赖正常后即可使用；可选能力缺失不会阻止其他工作台启动。

### 服务器模式（M9）

默认 `desktop` 模式仅供本机使用。如需通过反向代理或局域网提供服务，必须显式启用服务器模式，并同时配置访问令牌、Host/Origin 白名单和专用输出根目录：

```bash
export STREAMDOCK_MODE=server
export STREAMDOCK_API_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
export STREAMDOCK_TRUSTED_HOSTS=streamdock.example.com
export STREAMDOCK_ALLOWED_ORIGINS=https://streamdock.example.com
export STREAMDOCK_SERVER_OUTPUT_ROOT=/srv/streamdock/output
export STREAMDOCK_BUILD_VERSION="$(git rev-parse --short HEAD)"
python -m uvicorn app:app --host 0.0.0.0 --port 8002
```

启动后先访问 `/auth` 建立 HttpOnly 会话；自动化客户端可使用 `Authorization: Bearer <token>`。服务器模式下：

- 缺少任一必需配置时启动失败，仅 liveness 语义可报告未配置状态；
- 拒绝未信任的 `Host` 和 `Origin`，令牌不进入 URL；
- 禁用 Finder/系统选择器/本机打开文件 API；
- 所有任务输出必须位于 `STREAMDOCK_SERVER_OUTPUT_ROOT` 内，用户通过 task-scoped 下载接口取得产物。

`STREAMDOCK_ALLOW_LAN_API=1` 会被视为服务器模式，不再允许无认证的 LAN 暴露。当前是单信任用户部署边界，不是多租户账号系统。生产环境请在 TLS 反向代理后运行，并设置 `STREAMDOCK_SECURE_COOKIE=1`。

### 媒体解析运行时与部署诊断

- 抖音浏览器兜底按目标作品 ID 匹配详情，从该作品的详情中取得播放地址；页面动画和其他推荐资源不会当成目标视频交付。访客解析使用浏览器自身的 User-Agent，并将其沿用到下载请求。
- CLI 的浏览器临时文件使用独立短目录，下载结果仍保存在指定输出目录；父进程会在完成、超时或取消后清理临时目录。
- 媒体输出文件名按 UTF-8 字节预算截断，主标题 120 字节、附件标签 48 字节，避免长中文或 emoji 标题超过文件系统限制；作品展示标题保留。
- 若出现 `tls_certificate_error`，检查服务账号能否正常读写浏览器的 NSS 证书库，以及它是否信任系统或公司代理的 CA。HTTP 客户端能访问，不代表浏览器已加载相同信任配置；无需关闭 HTTPS 校验。
- TikTok 元数据与 yt-dlp 下载在明确的证书校验失败后，会在原调用时限内尝试一次现有系统信任库，全程保留 HTTPS 校验；限流、代理拒绝及登录要求不会因此自动重试。元数据必须包含匹配的作品 ID 和视频流，下载必须实际产生非空文件。
- X 页面无法解析时默认尝试已安装 yt-dlp SDK 的公开元数据接口，再直接下载其返回的原生 MP4 流。必须确认返回的实际推文 ID 与目标一致；仅含引用视频、包含多个原生视频或无法确认原帖关系的转推会明确失败，避免下载其他作品。登录、验证和限流要求仍会停止采集。
- 小红书支持 `xhslink.cn` 分享短链及官方 Rednote 跳转，页面和浏览器回退均按目标笔记 ID 取媒体。官方登录页、不可用页或仅有推荐内容时会报告失败；不会从主页或推荐列表任选视频。
- 快手支持官方 `www.gifshow.com` 与 `*.m.chenzhongtech.com` 移动页面的 `photo` / `long-video` 路由，短链最终 URL 按完整地址校验并保留目标和查询参数。链接识别通过后仍需平台返回可用媒体；授权域、请求头和媒体解析策略不变。

- B站默认启用自动兜底（`STREAMDOCK_BILIBILI_REQUEST_STRATEGY=auto`），无需手动开关：网页解析失败或网页要求验证时，可以继续读取独立的官方公开 view API；浏览器元数据接口遇到兼容性拒绝时，最多切换一次兼容元数据 UA。管理员可设为 `browser` 固定浏览器元数据 UA，或 `curl` 固定兼容元数据 UA。API 或下载明确要求验证、登录、权限或限流时停止并报告，不会自动完成交互验证。兼容请求沿用授权与分 P，不能保证恢复所有服务器网络限制。
- B站的元数据请求与媒体下载分开选择 UA：即使解析使用 curl，CDN 下载与资源抽样仍使用浏览器 UA 和作品 Referer。
- B站媒体下载会在适合重试的访问或网络错误后尝试平台返回的同流备源，再尝试有限字节范围下载。视频清晰度与音轨保持选择结果；分段范围、实际字节数和总长度必须校验通过才会交付文件。普通成功请求不会增加兜底请求。此功能由 Web 和 CLI 共用，不会自动生成 Cookie。
- 兼容 CDN 在 HTTP 200 中附带完整 `Content-Range` 的响应，仅接受从零开始、完整覆盖 `0..N-1/N` 的对象，并核对声明长度、实际字节数及平台大小。部分区间、截断、超长、错误编码或登录/验证响应仍会拒绝。
- 解析失败返回的诊断编号会关联到后台 `media_probe_failure` 日志，记录错误阶段和脱敏的失败原因，便于定位网页、API 或兼容尝试失败。不要将浏览器登录态、完整签名地址或令牌粘贴到公开日志中。
- `STREAMDOCK_BROWSER_MODE=auto`（默认）先使用 Playwright 自带 Chromium，**只有启动失败**才尝试系统 Chrome；也可设为 `chromium`、`chrome` 或 `disabled`。不在请求期间安装浏览器。`STREAMDOCK_BROWSER_LAUNCH_TIMEOUT_MS=10000` 与 `STREAMDOCK_BROWSER_CONCURRENCY=2` 控制启动及并发；缺少浏览器不影响纯 HTTP 解析或文件转换。
- `/api/health/ready` 只读取浏览器检查缓存，未主动检查时显示 `unchecked`。在页面“重新检查”或调用 `POST /api/health/browser/refresh` 后，服务账号会实际启动浏览器并执行本地 JavaScript/DOM 检查，结果缓存 5 分钟。此检查**不证明**媒体平台可访问。
- `GET /api/media/auth` 只返回六个平台的配置状态；`PUT/DELETE /api/media/auth/{platform}` 粘贴导入或撤销 Cookie，`POST /api/media/auth/{platform}/import` 可上传单行 Cookie Header、Netscape Cookie 文件或不含 localStorage 的 Playwright Cookie 状态。文件只接受所选平台域名的根路径 Cookie；不导入完整浏览器档案。`POST /api/media/auth/{platform}/verify` 每平台每分钟至多一次，目前仅 B站能作登录态专用验证，其余平台返回 `unknown`，不能将导入成功标为有效。服务器导入凭据要求 HTTPS；应用会话令牌与媒体平台授权互不替代。默认仅当前服务进程内存保存授权，重启失效。
- 登录态验证结论默认仅在 60 分钟内作为“最近确认”，超时显示 `unknown`（可用 `STREAMDOCK_AUTH_VERIFICATION_TTL_MINUTES` 调整）；它不是账号持续有效的保证。
- 桌面模式也不会默认读取日常浏览器档案。若明确要复用本机 B站/抖音的浏览器 Cookie，才设置 `STREAMDOCK_ALLOW_DESKTOP_BROWSER_COOKIES=1`；服务器模式始终忽略该开关，优先使用受控平台授权配置。
- 若确需重启保留授权，请分别配置 `STREAMDOCK_MEDIA_AUTH_KEY`（Fernet 密钥，可由 `python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'` 生成）与 `STREAMDOCK_MEDIA_AUTH_STORE`（仅服务账号可读的密文文件），并在导入时选择保存。密钥不要与密文文件放在同一位置。当前授权存储是进程内状态加可选密文快照，**必须以单 worker 运行**；多 worker 共享/并发更新尚未实现。
- `POST /api/media/diagnostics` 接受 1–10 条链接，`GET /api/media/diagnostics/{id}` 查询诊断结果；诊断复用任务中心，任务记录只保存输入哈希、授权配置 ID/版本、阶段与结果，不保存原始链接或授权原文。默认只解析并读取至多 1 KiB 媒体前缀；解析子进程受 `STREAMDOCK_MEDIA_PROBE_TIMEOUT_MS=90000` 总预算约束。显式传 `fullDownload=true` 时每次至多 2 条，选定的视频/分离音轨下载到临时目录，按单文件默认 64 MiB（`STREAMDOCK_DIAGNOSTIC_MAX_BYTES`，硬上限 256 MiB）、180 秒预算执行 FFprobe、FFmpeg 全程解码与视频抽帧；图文逐张下载并解码，结束后均清理临时文件。诊断可通过 `DELETE /api/tasks/{id}` 取消；yt-dlp 虚拟地址不在完整下载诊断范围。重启时未完成诊断标记中断，已完成摘要仍可查询。建议部署时设置 `STREAMDOCK_BUILD_VERSION` 为实际提交号，便于结果对照。
- 服务器上线后，先用原 60 条链接复测三轮，再准备当前可播放正向样本、按平台验证授权与下载质量。`resourceSampled` 只表示前缀可读；必须通过服务器实际交付文件的完整 FFprobe/FFmpeg 解码和内容抽帧，才能标记完整质量通过。浏览器组件恢复不能直接说明六个平台已恢复。
- 平台直接声明的文件大小会标为 `platform-declared`，不会用于“最小体积”推荐；`range-verified` 才代表有界资源请求核实了总长度。平台页的“近期交付格式可解析”只对应已交付产物的结构检查，不等于全片解码或稳定性通过。

### 可选依赖

| 能力 | 依赖 |
| --- | --- |
| Office / OpenDocument 转换 | LibreOffice |
| 语音字幕 | `faster-whisper`、OpenAI Whisper 或 Whisper CLI |
| 画面字幕 OCR | Tesseract OCR、FFmpeg |
| PDF 深度解析 | 独立 MinerU 环境 |

macOS 可安装 OCR 与 Office 转换依赖：

```bash
brew install tesseract tesseract-lang
brew install --cask libreoffice
```

Ubuntu / Debian：

```bash
sudo apt install -y tesseract-ocr tesseract-ocr-chi-sim libreoffice
```

PDF 环境安装脚本需要 Bash 和 Conda，适用于 macOS/Linux：

```bash
bash scripts/setup_mineru_env.sh
```

Windows 用户可以通过 WSL 使用该脚本，或自行安装 MinerU 后通过 `STREAMDOCK_MINERU_EXECUTABLE` 指定可执行文件。PDF 深度解析是可选能力，不影响媒体解析、格式转换和字幕工作台。

首次执行深度解析时可能下载模型。模型文件不应提交到 Git 仓库，相关第三方许可见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。

### 本机数据位置

- 任务历史默认保存在用户目录下的 `.streamdock/tasks.sqlite3`；首次升级会备份并迁移旧的 `tasks.json`。
- PDF 临时输入默认保存在 `.streamdock/pdf-inputs/`。
- 媒体、转换和 PDF 结果保存在页面中选择的本机输出目录。
- 平台登录态仅来自主动导入的 Cookie；桌面模式显式开启 `STREAMDOCK_ALLOW_DESKTOP_BROWSER_COOKIES=1` 时才会读取本机浏览器 Cookie，不会从其他设备自动同步。
- 不要把 Cookie、下载结果、模型文件或 `.streamdock` 数据提交到 Git。

## 页面入口

| 地址 | 功能 |
| --- | --- |
| `/` | 产品首页与运行环境概览 |
| `/use` | 媒体链接解析与下载 |
| `/platforms` | 平台能力、限制和运行状态 |
| `/convert` | 文件转换、批量任务和能力矩阵 |
| `/web-archive` | 网页正文、表格、代码和图片本地存档 |
| `/subtitles` | 字幕导入、编辑与导出 |
| `/pdf` | PDF 分析和深度解析 |
| `/updates` | 产品更新记录 |
| `/about` | 项目说明 |

存活接口（无文件或外部进程副作用）：<http://127.0.0.1:8002/api/health>

完整就绪检查：<http://127.0.0.1:8002/api/health/ready>

转换发布门禁状态：<http://127.0.0.1:8002/api/convert/release-status>

## 常用配置

| 环境变量 | 用途 |
| --- | --- |
| `STREAMDOCK_PORT` | `python app.py` 使用的监听端口，默认 `8002` |
| `STREAMDOCK_PYTHON` | macOS 双击启动脚本使用的 Python 解释器路径 |
| `STREAMDOCK_RUNTIME_DIR` | 后台启动器的状态、锁文件和日志目录 |
| `STREAMDOCK_TASK_STORAGE_PATH` | 自定义任务状态存储路径 |
| `STREAMDOCK_ARTIFACT_ROOT` | 自定义转换任务工作区与产物清单目录（默认 `~/.streamdock/artifacts`） |
| `STREAMDOCK_MAX_API_REQUEST_BYTES` | API 请求体声明大小上限，默认 1 GiB；反向代理仍应配置对应限制 |
| `STREAMDOCK_MAX_ARCHIVE_EXTRACTED_BYTES` | 压缩包最大展开字节数，默认 2 GiB |
| `STREAMDOCK_MAX_IMAGE_PIXELS` / `STREAMDOCK_MAX_IMAGE_FRAMES` | 图片像素和动画帧预算 |
| `STREAMDOCK_MAX_REMOTE_DOWNLOAD_BYTES` | 单个媒体直链最大下载字节数，默认 2 GiB |
| `STREAMDOCK_MAX_ASSET_DOWNLOAD_BYTES` | 字幕、封面和图集单项资源上限，默认 256 MiB |
| `STREAMDOCK_MAX_COMPARISON_INPUT_BYTES` | 转换前后对比最大读取文件大小，默认 16 MiB |
| `STREAMDOCK_MINERU_EXECUTABLE` | 指定 MinerU 可执行文件 |
| `STREAMDOCK_SUBTITLE_ASR_MODEL` | 指定 ASR 模型，默认 `small`；可选更大模型，需更多内存和处理时间 |
| `STREAMDOCK_SUBTITLE_ASR_DEVICE` | 指定 ASR 设备，默认 `cpu` |
| `STREAMDOCK_SUBTITLE_ASR_LANG` | 指定 ASR 语言，默认 `zh` |
| `STREAMDOCK_SUBTITLE_OCR_LANG` | 指定 Tesseract 语言，默认 `chi_sim+eng` |
| `BILIBILI_COOKIE` | 手动提供 Bilibili Cookie |
| `BILIBILI_COOKIE_FILE` | 从本地文件读取 Bilibili Cookie |

Cookie 仅应通过本机环境或未跟踪文件提供，不要写入源码、日志、Issue 或提交记录。

## 测试

CI 使用 Python 3.11 生成的 `requirements-lock-py311.txt`，避免开发机上的框架和工具版本漂移。准备一致的测试环境可执行：

```bash
python3.11 -m venv .venv-test
source .venv-test/bin/activate
python -m pip install -r requirements-lock-py311.txt
python -m pip check
```

运行完整回归测试：

```bash
conda run -n jj python -m unittest discover -s tests -v
```

也可以在已经安装 pytest 的开发环境中运行：

```bash
conda run -n jj python -m pytest -q
```

检查前端脚本和 Git diff：

```bash
for file in static/js/*.js; do node --check "$file"; done
git diff --check
```

文件转换不能只跑单元测试；还必须执行真实文件黄金样例、随机模糊测试和全路径矩阵：

```bash
python scripts/test_conversion_robustness.py
python scripts/test_conversion_fuzz.py --iterations 100
python scripts/test_conversion_matrix_real.py
python scripts/fetch_complex_conversion_corpus.py
python scripts/test_conversion_complex_corpus.py
python scripts/verify_conversion_release.py
python scripts/test_frontend_m5_browser.py
python scripts/test_frontend_m6_browser.py
python scripts/test_frontend_m8_browser.py
python scripts/test_frontend_m9_browser.py
python scripts/test_parser_browser.py
```

媒体解析与文件转换提供真实文件回归脚本，覆盖格式解析、内容检查和浏览器交互。开发者可参考 [`scripts/`](scripts/) 及 [转换质量验证说明](docs/CONVERSION_QUALITY_VALIDATION.md)。

## 项目结构

```text
stream-dock/
├── app.py                 # FastAPI 页面、API 与任务编排
├── fetchers/
│   ├── adapters/          # 各平台链接规范化与媒体信息提取
│   ├── pipeline.py        # 统一探测、下载、导出与字幕策略
│   └── downloader.py      # 直链、HLS 与 yt-dlp 下载
├── converters/
│   ├── adapters/          # 文档、图片、媒体、字幕和归档转换器
│   ├── registry.py        # 转换能力矩阵
│   └── pipeline.py        # 转换探测与执行
├── subtitles/             # 字幕解析、校验和导出
├── pdf_engine/            # PDF 分析、策略、质量评估与 MinerU 适配
├── web_archive/          # 网页渲染、Markdown 提取、图片本地化与任务队列
├── tasks/                 # 媒体、字幕、转换、PDF 队列与状态存储
├── templates/             # Jinja2 页面模板
├── static/                # 样式、交互脚本和图标
├── runtime_checks.py      # 环境、代理、输出和媒体质量检查
├── tests/                 # 单元、API、任务与平台回归测试
└── scripts/               # 环境安装、鲁棒性测试和构建脚本
```

核心媒体流程：

```text
输入链接
  → 平台识别与链接规范化
  → 结构化信息提取
  → 浏览器回退（按需）
  → 媒体候选与清晰度选择
  → 下载 / FFmpeg 合并
  → 输出质量检查
  → 后台字幕任务（按需）
```

## 隐私与安全

- 服务默认仅监听 `127.0.0.1`，API 默认拒绝非本机来源。
- 上传文件、转换结果和任务结果保存在本地，不需要上传到 StreamDock 服务器。
- 上传大小、批量数量、任务超时、磁盘空间、输出目录和临时文件均有边界控制。
- 浏览器登录态只用于用户主动授权的平台解析，不会提升账号本身权限。
- `.gitignore` 已排除常见 Cookie、日志、输出目录、缓存和临时下载文件；发布前仍应人工检查。

## 当前边界

- 平台页面、接口和风控策略会变化，实验性平台不保证长期稳定。
- 受登录、会员、地区、版权、作者设置或下架状态限制的内容可能无法解析。
- 本地格式转换以可验证结果为目标，不承诺复杂排版和专有格式的完全保真。
- ASR、OCR 和 PDF 模型会占用额外磁盘、内存和处理时间。

## License

项目当前尚未添加统一的开源许可证。在明确许可证之前，仓库公开可见不代表自动授予复制、修改或再分发权限。
