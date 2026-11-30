# StreamDock CLI 设计

日期为 2026 年 11 月 27 日。本文是命令接口和实现设计稿，供后续实现使用。

## 使用目标与已确认的选择

用户通过命令行获取媒体资源、转换本地文件，并能把命令接入 Shell、PowerShell 和自动化脚本。用户已确认默认执行方式为直接执行、显示进度、完成后退出。根据用户的后续要求，主命令使用缩写，文件转换默认先接收文件路径，再列出该输入支持的目标格式供选择。

本文建议主命令缩写为 `sd`，同时保留完整的 `streamdock` 别名。两个命令指向同一入口，Python 入口为 `python -m streamdock`。以下命令示例均描述拟实现的接口。

## 架构选择

| 方案 | 执行路径 | 使用条件与影响 |
| --- | --- | --- |
| 直接调用本地核心，本文推荐 | CLI → 媒体或转换核心 → 本地文件 | 适合逐条命令、批处理和脚本，依赖当前电脑的工具与访问条件 |
| HTTP 客户端 | CLI → 已启动的 StreamDock 服务 → 任务接口 | 适合集中服务器处理，需要管理服务地址、认证、轮询和服务器上的文件路径 |

推荐由 CLI 直接调用已有核心，运行每条命令时创建必要的工作进程。命令结束前完成资源清理。Web 服务与 CLI 共用业务核心、格式定义和错误分类。

`app.py` 的模块导入会初始化任务存储与队列。CLI 应从 `fetchers`、`converters` 等核心模块调用所需能力，通过独立的结果适配层生成命令行输出。[app.py](../../../app.py)

## 命令结构

```text
sd
  PATH...       输入路径后选择转换格式
  media
    probe       查看作品、媒体类型和可选流
    download    获取媒体文件及可选附件
  convert       显式进入文件转换，支持交互选择或 --to 参数
  formats       查询转换路径或媒体导出格式
  doctor        检查相关运行依赖
```

通用参数包括 `--help`、`--version`、`--json` 和 `--quiet`。通用参数支持放在具体操作之后，例如 `sd convert data.csv --to json --json`。

`sd ./report.csv` 是文件转换的默认快捷入口，行为与 `sd convert ./report.csv` 一致。首个参数为 `media`、`convert`、`formats` 或 `doctor` 时按子命令解析，其余路径参数交给转换流程。文件恰好与子命令同名时使用显式路径，例如 `sd ./media`，或使用 `sd convert ./media`。包含空格的路径用引号包裹。

## 媒体获取

### 常见操作

```bash
# 查看作品信息与可选清晰度
sd media probe "分享链接或分享文案"

# 自动选择媒体输出类型并保存
sd media download "链接" -o ./downloads

# 保存为音频
sd media download "链接" --format mp3 -o ./audio

# 使用 probe 返回的视频流标识
sd media download "链接" --stream "sid:..." -o ./downloads

# 保存封面与平台原生字幕
sd media download "链接" --save-assets -o ./downloads

# 需要时执行本地语音识别
sd media download "链接" --subtitle-strategy native-asr -o ./downloads

# 使用平台 Cookie 文件
sd media download "链接" --cookies-file ./bilibili-cookies.txt

# 批量处理，每行一条链接或一段分享文案
sd media download --input-file links.txt -o ./downloads
```

`probe` 显示平台、标题、作者、媒体类型，以及视频与音频流的标识、清晰度、编码、分辨率和可获得的大小信息。数据缺失时显示未知。候选资源显示当前验证状态，下载完成以产物校验为准。

### 参数约定

| 参数 | 约定 |
| --- | --- |
| `INPUT...` | 一条或多条链接、分享文案，每个参数作为一个输入项 |
| `--input-file PATH` | UTF-8 文本，每个非空行作为一个输入项，`-` 表示从标准输入读取 |
| `-o, --output DIR` | 输出目录，默认 `./streamdock-output` |
| `--format TYPE` | CLI 默认 `auto`，视频默认 MP4，纯音频默认 M4A，图文默认原图及 ZIP |
| `--stream VIDEO_ID` | 选择 `probe` 返回的视频流 `sid:...`，音轨由核心自动匹配，失效时给出明确错误 |
| `--quality LABEL` | 选择平台返回的清晰度标签，与 `--stream` 互斥，省略时使用核心推荐流 |
| `--save-assets` | 同时保存封面和可用的原生字幕 |
| `--subtitle-strategy STRATEGY` | `native`、`native-asr`、`native-asr-ocr`、`ocr`，显式设置时同时启用附件保存 |
| `--cookies-file PATH` | 按当前平台校验并使用 Cookie 文件 |
| `--timeout SECONDS` | 单项总预算，探测默认 90 秒，下载默认 1200 秒 |
| `--fail-fast` | 批量处理中遇到失败即停止后续项目，默认逐项继续 |

`--stream` 与 `--quality` 用于视频输出。显式选择 MP3 等音频格式时，设置 `--stream` 或 `--quality` 中任一选项均返回参数错误。`auto` 探测得到图文或纯音频后，如视频选流参数无法适用，该输入返回类型不兼容结果。音频输出沿用核心自动匹配的音轨，并在结果中展示实际选中音轨。

可显式导出的视频和音频格式从 `fetchers.exporters.OUTPUT_FORMATS` 读取。当前登记的格式包括 MP4、MKV、MOV、WEBM、MP3、M4A、WAV、FLAC、AAC、OGG 和 OPUS。图文的 `auto` 或 `zip` 输出原图及 ZIP。对图文显式请求音视频格式时返回类型不匹配错误。[exporters.py](../../../fetchers/exporters.py)

`auto` 与图文格式匹配是本设计新增的 CLI 规则，需要在实现时适配。当前 `run_pipeline` 的图文分支会直接保存图片和 ZIP，其 `outputType` 参数在该分支中未用于选择输出类型。[pipeline.py](../../../fetchers/pipeline.py)

媒体字幕默认行为由 CLI 显式映射。普通下载使用 `save_assets=False`，`--save-assets` 使用 `subtitle_strategy=native`。选择 ASR/OCR 时在当前命令的预算内执行，结果记录字幕来源与质量。媒体产物已校验成功而附件失败时，结果保留媒体路径，并在 `warnings` 中指出具体附件失败。[pipeline.py](../../../fetchers/pipeline.py)

附件告警需要补充共享核心的返回契约。当前管线会捕获封面、原生字幕、ASR/OCR 的部分异常并继续执行，实现时应收集结构化告警，包含 `code`、`message`、`stage` 和 `assetKind`，随后由 CLI 展示。这样能够保留已经成功交付的媒体，同时给出附件失败的实际原因。

通用 Cookie 导入复用已有平台范围校验，目前覆盖六个国内平台。YouTube、TikTok、X 的 Cookie 导入能力需要在能力输出中准确标注。Cookie 文件内容通过受控的子进程参数或进程内对象传递，输出仅显示授权配置状态。[auth_context.py](../../../fetchers/auth_context.py)

## 文件转换

### 常见操作

```bash
# 先输入文件，再从支持的格式中选择
sd ./report.csv

# 显式进入同一交互流程
sd convert ./report.csv

# 多文件共同选择目标格式
sd ./a.png ./b.jpg -o ./images

# 已知目标格式时直接处理，适合脚本
sd ./report.csv --to xlsx -o ./converted

# 多文件转换
sd convert a.png b.jpg --to webp -o ./images

# 提取本地视频的音频
sd convert recording.mp4 --to mp3 -o ./audio

# 递归转换目录内的图片
sd convert ./photos --recursive --to webp -o ./webp

# 将整个目录打包
sd convert ./project --to zip -o ./archives

# 查询转换计划
sd convert report.csv --to xlsx --dry-run

# 使用文件列表进行批量转换
sd convert --input-file files.txt --to pdf -o ./pdf
```

`-o` 始终表示目录。结果中的 `outputs` 可以包含单文件、帧目录或多个产物。GIF 转 PNG 等多帧转换会明确标记输出为目录。

### 先给文件，再选格式

用户输入 `sd ./report.csv` 后，交互流程如下。

```text
文件        report.csv
识别类型    CSV
输出目录    ./streamdock-output

可转换为
  1  XLSX    Excel 表格
  2  JSON    结构化数据
  3  TSV     制表符分隔文本
  4  TXT     文本

输入编号或格式名，q 取消 > 1

正在转换 CSV → XLSX ...
已保存 ./streamdock-output/report_converted.xlsx
```

格式清单来自 `targets_for_source`。展示前先规范化格式别名并去重，再结合输入内容校验和本地引擎状态判断可用性。默认顺序为可用的 `stable` 路径在前、可用的 `basic` 路径在后，同级按注册表顺序稳定展示。每项显示格式和简短说明，涉及帧目录、排版有损等行为时同时展示说明。

源格式先根据扩展名与 `--from` 参数确定，再通过 `validate_declared_format` 执行现有的尽力内容校验。文本格式可能兼容多种声明，部分格式的内容检查能力有限。扩展名无法识别或与内容冲突时提示具体原因和 `--from` 用法，用户修正后重新进入格式选择。[registry.py](../../../converters/registry.py) [sniff.py](../../../converters/sniff.py)

缺少依赖的路径显示所需引擎，`vendor` 路径显示外部工具建议，二者都不分配可执行的选择编号。若当前没有可执行路径，输出原因并返回退出码 `1`。依赖检查仅用于判断本地可执行性，运行时仍需执行实际校验。

用户可以输入编号或格式名，大小写和格式别名统一规范化。无效输入会提示后重新选择。选择有效目标后立即执行，输出目录与重名规则在菜单中预先展示。输入 `q`、Ctrl+C 或选择输入到达 EOF 时取消并返回退出码 `130`。

批量交互使用所有有效输入共有且本机可执行的目标格式交集。例如 PNG 与 JPG 一起输入时共同选择 WEBP。所有输入先完成路径和内容预检，输入无效时显示错误并结束该次选择。目标交集为空时展示每种源格式可转换的目标，并提示拆分批次或显式指定 `--to`，返回退出码 `2`。显式 `--to` 模式继续沿用逐项验证、部分失败仍处理其余项目的约定。

目录作为单个输入时列出 `folder` 的打包目标。设置 `--recursive` 时先展开文件清单，再根据清单计算共同目标，用户可在菜单中看到输入数量。

菜单与提示写入标准错误。交互要求标准错误连接终端且能够读取用户输入终端。`--input-file -` 占用标准输入时，通过独立控制终端读取选择，macOS/Linux 使用 `/dev/tty`，Windows 使用控制台输入。无法取得用户输入终端时按非交互方式处理。

`--json` 或非交互环境中，省略 `--to` 时返回退出码 `2`，输出可用目标及补充参数的示例。`--json` 结果使用 `target_required` 错误代码，并提供 `candidates` 数组，包含目标格式、适用源格式、能力等级、依赖状态和不可用原因。各输入标为 `not_started`。显式 `--to` 时使用已定义的执行结果契约。

### 参数约定

| 参数 | 约定 |
| --- | --- |
| `INPUT...` | 一个或多个本地路径，按提供顺序处理 |
| `--input-file PATH` | 每行一个路径，内部空格保留，`-` 表示从标准输入读取路径列表 |
| `--to FORMAT` | 可选，指定后直接执行，省略时按上述终端条件显示格式选择菜单 |
| `--from FORMAT` | 可选，指定源格式，随后执行内容匹配校验 |
| `-o, --output DIR` | 输出目录，默认 `./streamdock-output` |
| `--recursive` | 将目录展开为文件清单，保留相对目录结构 |
| `--naming STRATEGY` | `append`、`keep`、`skip`、`overwrite`、`timestamp`，默认沿用核心的 `append` |
| `--timeout SECONDS` | 每项转换预算，默认 120 秒 |
| `--image-quality N` | 图片质量参数，合法范围为 1～100 |
| `--audio-bitrate N` | 音频码率，单位为 kbit/s |
| `--audio-sample-rate N` | 音频采样率，单位为 Hz |
| `--video-max-width N` | 输出视频宽度上限，单位为像素 |
| `--video-fps N` | 输出视频帧率 |
| `--video-crf N` | 视频质量参数，范围为 0～51 |
| `--password-file PATH` | 从文件读取压缩包密码，并映射到核心 `archive_options` |
| `--dry-run` | 生成输入类型、转换路径、引擎依赖和输出计划 |
| `--fail-fast` | 单项失败后停止继续处理其余输入 |

参数解析层校验合法范围，格式别名复用 `normalize_format`。实现时把 CLI 的连字符参数映射到现有 `media_options` 的 camelCase 键。非法参数值在命令执行前返回退出码 `2`，某项路由无法使用给定选项时记为该项失败。交互菜单计算候选时排除选项不适用的路由，帮助中展示参数的适用范围。[registry.py](../../../converters/registry.py) [executor.py](../../../converters/executor.py)

默认命名沿用 `append`，例如 `report.csv` 转换后生成 `report_converted.xlsx`，重名时增加序号。`skip` 对已存在的输出记录为跳过。`overwrite` 只针对目标结果，输入路径与目标路径相同时返回错误。

目录作为单个输入时，按 `folder` 路由进行 ZIP、TAR.GZ 等转换。`--recursive` 将目录展开为逐文件转换，对打包目标同时设置 `--recursive` 时要求用户选择明确的输入模式。展开过程排除本次输出目录，防止重复处理新生成的文件。

批量转换默认串行、逐项验证，支持同一目标下的多种源格式，例如 PNG 与 JPG 一起转 WEBP。显式 `--to` 时，某项没有对应路由会记录失败原因，其余合法项目继续处理。分卷 RAR 先按实际父目录和分卷组标识分组，再使用既有归并逻辑形成一个输入，普通文件单独处理。[batch.py](../../../converters/batch.py)

输入清单中的相对路径按清单所在目录解析，标准输入和命令行参数中的相对路径按当前工作目录解析。保留命令行输入顺序，递归展开的文件按相对路径稳定排序。同一实际路径重复出现时按首次出现处理。递归展开未取得任何文件时提示原因并返回退出码 `2`。

每项调用 `validate_declared_format` 校验声明格式与文件内容，再使用 `convert_file_with_timeout` 执行转换。`folder` 输入走目录处理。现有核心提供输入安全扫描、引擎并发限制、资源预算、输出校验和成功后的原子提交。[sniff.py](../../../converters/sniff.py) [executor.py](../../../converters/executor.py) [pipeline.py](../../../converters/pipeline.py)

CLI 的父进程负责记录每项工作目录和最终目标路径。工作进程在专用目录生成结果，父进程确认成功后再发布到用户输出目录，并执行命名、跳过和覆盖规则。遇到取消或超时，父进程结束工作进程树并清理已知工作目录。现有执行器对 KeyboardInterrupt 的回收和 Windows 后代进程终止需要补齐，转换工作进程被硬终止后的临时文件清理也需要由父进程完成。

`vendor` 转换路径在 `formats` 和执行计划中标记为外部工具建议。执行此类路径时返回明确失败及已有推荐工具，结果统计据此更新。[models.py](../../../converters/models.py)

## 能力查询与环境检查

```bash
sd formats --from png
sd formats --from docx --to pdf
sd formats --media
sd doctor
sd doctor --for media
sd doctor --for convert --from docx --to pdf
```

`formats` 的默认结果来自转换注册表。每条路径输出源格式、目标格式、`stable/basic/vendor` 等级、引擎和说明。`--media` 显示媒体导出格式。能力数量按当前代码动态统计。

`doctor` 按当前命令所需能力检查 Python、FFmpeg/FFprobe、图片与表格库，以及可选的浏览器、LibreOffice、libarchive、ASR/OCR。指定 `--for` 时，缺少必需依赖返回非零退出码，缺少可选能力输出警告。浏览器主动启动测试通过单独的 `--check-browser` 开关触发。

CLI 环境检查应调用独立的依赖检查方法。现有 `environment_health` 同时检查 Web 部署配置和发布门禁，直接作为 CLI 的必需依赖判定会引入无关状态。[runtime_checks.py](../../../runtime_checks.py)

## 终端输出与脚本契约

终端进度和诊断日志写入标准错误，最终结果写入标准输出。重定向或使用 `--json` 时关闭动态进度动画。`--quiet` 关闭日常进度，错误诊断仍可见。

人类可读输出展示每项结果、实际保存路径、警告和批量汇总。批量处理默认继续执行并给出完整结果。

`--json` 为一次命令输出一个 JSON 对象，使用固定的 `schemaVersion`。下面是批量转换结果的结构示例。

```json
{
  "schemaVersion": 1,
  "command": "convert",
  "success": false,
  "summary": {
    "total": 2,
    "succeeded": 1,
    "skipped": 0,
    "failed": 1,
    "cancelled": 0,
    "notStarted": 0
  },
  "results": [
    {
      "input": "report.csv",
      "status": "success",
      "sourceFormat": "csv",
      "targetFormat": "xlsx",
      "outputs": [{"path": "/work/out/report_converted.xlsx", "kind": "file"}],
      "validation": {"valid": true},
      "warnings": [],
      "error": null
    },
    {
      "input": "broken.csv",
      "status": "failed",
      "sourceFormat": "csv",
      "targetFormat": "xlsx",
      "outputs": [],
      "validation": null,
      "warnings": [],
      "error": {
        "code": "invalid_input",
        "message": "输入文件内容与声明格式不匹配",
        "stage": "validate",
        "retryable": false
      }
    }
  ]
}
```

该示例中的字段和 `invalid_input` 是拟定的 CLI 契约。错误适配层优先使用已有 `MediaProbeError` 与 `classify_probe_exception`，并为参数与文件验证错误定义稳定代码。每项状态为 `success/skipped/failed/cancelled/not_started` 之一，`--fail-fast` 后剩余输入记录为 `not_started`。汇总按递归展开及分卷归并后的逻辑输入计数，与 `results` 长度一致。递归项记录原始目录与相对路径，分卷项通过 `members` 记录实际成员，便于定位原始输入。

媒体结果在每项中增加平台、标题、媒体类型、选中流和附件信息。`outputs` 记录实际产物，包含图集目录、ZIP 和字幕等。探测结果序列化选择已知公开字段，保留流标识和验证来源。日志脱敏和错误分类沿用核心机制。[error_catalog.py](../../../error_catalog.py)

退出码约定如下。

| 退出码 | 含义 |
| --- | --- |
| `0` | 所有输入成功，或按用户选择跳过已存在的目标 |
| `1` | 至少一项执行失败，包括批量部分失败和超时 |
| `2` | 命令参数无效、非交互模式缺少目标格式、共同目标为空，或输入清单无法读取等整条命令的输入错误 |
| `130` | 用户通过 Ctrl+C 取消 |

单项文件缺失、无转换路由、平台拒绝访问等操作错误进入该项结果。非法目标名称、互斥参数冲突、非交互模式缺少目标格式等命令错误在执行前返回退出码 `2`。交互预检遇到无效输入时返回退出码 `1`，其余输入保留 `not_started` 状态。整条命令的输入错误使用顶层 `error` 字段，格式选择所需信息通过顶层 `candidates` 返回。

取消时保留已经完成的产物，结束当前工作进程及其后代，清理本次未提交的临时文件。`--json` 模式也输出一次最终结果，包含已完成、取消和未开始的输入。

## 核心复用与需要补齐的适配

| 业务 | 当前可复用接口 | CLI 适配内容 |
| --- | --- | --- |
| 媒体探测 | `probe_with_budget`、`MediaFetchResult`、`stream_id` | 终端表格与公开 JSON 字段，秒到毫秒的预算映射 |
| 媒体下载 | `run_pipeline`、`ExportRequest`、进度回调 | 每项可取消的工作进程、总预算、`auto` 格式和媒体类型校验 |
| 授权 | `parse_cookie_file`、`AuthProfile`、`use_auth` | 文件读取、平台匹配、将授权传入对应工作进程 |
| 文件转换 | `targets_for_source`、`find_capability`、`validate_declared_format`、`convert_file_with_timeout` | 路径入口、目标格式菜单、批量交集、参数映射、逐项工作目录、父进程发布与跳过状态 |
| 批量与分卷 | `make_batch_inputs`、`collapse_split_archive_inputs` | 混合源格式逐项验证与确定的执行顺序 |
| 输出与错误 | `ConversionResult`、核心校验信息、错误分类 | 版本化 CLI 结果和退出码 |

媒体 `probe_with_budget` 已经提供可终止的子进程预算，默认 90 秒、上限 180 秒。CLI 对超过上限的探测参数直接提示合法范围。`run_pipeline` 的各阶段有自己的限制，CLI 的下载总预算需要新增外层工作进程边界。[probe_worker.py](../../../fetchers/probe_worker.py)

进程管理适配应同时覆盖媒体与转换的 Ctrl+C、总预算和 Windows 后代进程清理。父进程持有本次工作进程及临时目录的归属，按创建时间等稳定身份终止进程，结束后回收未提交产物。平台原有的阶段超时继续作为底层保护。

实现 `auto` 和图文类型校验时，建议将当前管线的“已识别资源到下载导出”部分抽成共享函数，使 CLI 在同一授权上下文中完成识别、选择输出和导出。现有 `run_pipeline` 委托该共享函数，保留当前调用者依赖的返回字段与选项行为。输入不经第二次抓取就能完成类型判定与选流。

当前 `douyin_fetch.py` 使用 `[douyin-fetch]` 行协议与 Web 主进程通信。新 CLI 使用自己的命令输出适配层，内部继续复用同一套核心能力。[douyin_fetch.py](../../../douyin_fetch.py)

## 代码与安装形式

建议使用项目已有的 `argparse`，在 `streamdock` Python 包中组织参数解析、转换交互、媒体适配、转换适配和输出格式化。快捷路径入口和 `convert` 子命令进入相同的输入预检与执行流程。`__main__.py` 负责模块启动，`main()` 返回退出码，进程入口保留 `__main__` 保护，兼容 Windows 的 spawn 工作进程。

通过 `pyproject.toml` 同时注册 `sd = streamdock.cli:main` 和 `streamdock = streamdock.cli:main`。依赖声明从已有 `requirements.txt` 统一读取。包发现需显式包含 CLI 使用的现有业务包，以及 `runtime_checks`、`error_catalog` 等根级共享模块。

`converters/contracts.py` 当前从仓库的 `scripts/conversion_release_contract.json` 读取能力契约，实现打包时应将该文件作为包内资源发布，并调整加载方式，使源代码运行和 wheel 安装使用同一份契约。安装验证应包含 wheel 安装后在仓库目录之外实际执行 `formats` 和一次真实转换。[contracts.py](../../../converters/contracts.py) [conversion_release_contract.json](../../../scripts/conversion_release_contract.json)

## 验收标准

1. 从任意工作目录执行已安装的 `sd --help`、`streamdock --help`、`python -m streamdock --help`、`sd formats --from png` 和真实文件转换均可使用。
2. 媒体探测展示流标识，下载指定流后核对实际流与 FFprobe 校验结果。
3. 用受控媒体样本验证视频、音频、图集和附件输出，第三方平台实网样本的验证结果单独记录。
4. 真实 CSV → XLSX、PNG/JPG → WEBP、MP4 → MP3、文件夹 → ZIP 转换通过内容校验。
5. 混合输入批量处理逐项返回结果，一个输入失败后，其余合法输入仍能完成。
6. `--json` 的标准输出可直接由 JSON 解析器读取，进度、引擎日志和子进程输出统一转发到标准错误。附件失败时核对结构化告警及已交付媒体路径。
7. 覆盖空格路径、中文路径、重名输出、跳过、覆盖、分卷归并、目录展开与输出目录排除。
8. 超时和 Ctrl+C 结束本次工作进程树，已完成结果保留，未提交的临时产物被清理。
9. CLI 命令执行与帮助查询按需加载依赖，任务存储和 Web 队列的状态不因 CLI 管理操作发生变化。
10. 在 Linux、macOS 和 Windows 分别验证安装、文件路径、批量输入和进程退出行为。
11. 用真实终端输入 `sd ./report.csv`，核对菜单仅列出真实支持的目标，输入编号后完成转换。覆盖无效编号、格式别名、缺少依赖、取消和输入 EOF。
12. 核对多文件交互的目标交集、交集为空的提示，以及显式 `--to` 下的逐项执行行为。
13. 在标准输入被管道占用、`--json` 或无终端环境中验证目标参数处理，确保结果可解析且等待行为有明确边界。
