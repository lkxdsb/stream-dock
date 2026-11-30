# StreamDock CLI Implementation Plan

**Goal**

实现经确认的 `sd` 命令，支持路径优先的交互转换、媒体探测与下载、批量输入、JSON 结果及安装后使用。

**Architecture**

CLI 使用 argparse，入口与输出适配保持轻量，业务直接复用 converters 和 fetchers。媒体与转换在各自的工作边界内执行，共用错误与结果契约，退出时清理本次进程和临时目录。

**Tech Stack**

Python 3.11+、argparse、已有媒体及转换模块、multiprocessing、psutil、setuptools。

**Spec**

[已确认的设计](../specs/2026-11-27-streamdock-cli-design.md)

## Global Constraints

- 命令 `sd` 与 `streamdock` 调用同一 main，模块入口为 `python -m streamdock`。
- 默认同步执行，完成后退出。`sd PATH...` 与 `sd convert PATH...` 共用转换流程。
- 省略 `--to` 时有终端则显示真实可用目标菜单，JSON 或无终端则返回 target_required 与候选列表，退出码 2。
- 标准输出承载最终结果，进度与引擎日志写入标准错误，JSON 使用 schemaVersion 1。
- 每项状态为 success/skipped/failed/cancelled/not_started，退出码为 0/1/2/130。
- 不导入 app.py，保留 Web 与旧 douyin_fetch.py 的既有接口及返回行为。
- 已选定的云任务工作区保持现有 checkout，源文件内容和用户文件需要保留。

## Review Focus

- 无 TTY、JSON、管道读取路径时，格式选择应明确返回候选或读取独立控制终端。
- 混合输入、重复路径、分卷 RAR、空目录和递归输出目录排除应得到确定结果。
- 图文 auto、视频流选择、字幕附件告警及 Cookie 平台范围应与真实核心行为一致。
- Ctrl+C 和超时应回收子进程，保留已完成结果并清理本次暂存输出。
- wheel 安装后应在仓库外执行 formats 和真实转换，包含转换契约资源。

## 共享模块接口

- `streamdock.common.CommandError(code, message, *, exit_code=2, stage='arguments', results=None, candidates=None)` 表示整条命令错误。
- `streamdock.common.make_result(input_value, status, **fields) -> dict` 创建逐项结果，含 input/status/outputs/validation/warnings/error。
- `streamdock.common.make_envelope(command, results, **extra) -> dict` 汇总为 schemaVersion/command/success/summary/results。
- `streamdock.common.classify_exception(exc, stage='execute') -> dict` 生成 code/message/stage/retryable。
- `streamdock.common.collect_inputs(values, input_file, *, paths=False) -> list[str]` 合并参数和 UTF-8 清单，清单路径以清单目录为基准，stdin 以当前目录为基准。
- `streamdock.capabilities.capability_info(capability) -> dict` 返回 capability.to_dict 字段，并增加 available/missingDependencies。
- `streamdock.capabilities.dependency_status(name) -> dict` 返回 name/status/detail，status 为 ok/missing。
- `streamdock.processes.run_worker(function, args=(), *, timeout_seconds, on_progress=None)` 在 spawn 工作进程调用 `function(*args, progress=callback)`，回传结果、异常或进度并清理进程树。
- 业务处理器 `streamdock.conversion.run(args)` 与 `streamdock.media.run(args)` 返回 `(payload, exit_code)`，或抛出 CommandError。

## Tasks

### 1. CLI 入口、公共结果与能力查询

**Files**

新建 streamdock/__init__.py、__main__.py、cli.py、common.py、capabilities.py 和 tests/test_cli.py。

- [x] 先添加模块帮助、路径快捷分派、JSON 参数错误、清单相对路径与统计的失败测试。
- [x] 实现 argparse 参数、惰性分派和统一结果打印，通用参数可放在子命令之后。
- [x] 实现 formats 与按能力检查的 doctor，配置错误不依赖 Web 环境。
- [x] 验证帮助不初始化任务数据库，以及 JSON 输出不混入日志。

### 2. 转换与交互菜单

**Files**

新建 streamdock/conversion.py 与 tests/test_cli_conversion.py。

- [x] 先添加真实 CSV/图片转换、混合输入菜单、缺少目标候选、失败继续、skip 和递归的失败测试。
- [x] 根据共享接口实现 run(args)，处理源格式校验、规范化目标去重、终端菜单、批量交集与分卷分组。
- [x] 每项使用父进程管理的暂存目录，调用已有受限转换器，再发布验证成功的产物。
- [x] 验证目录打包、dry-run、覆盖保护、输入清单路径和 unsupported/vendor 结果。

Namespace 字段包括 inputs/input_file/to/source_format/output/recursive/naming/timeout/image_quality/audio_bitrate/audio_sample_rate/video_max_width/video_fps/video_crf/password_file/dry_run/fail_fast/json/quiet。

### 3. 工作进程与取消

**Files**

新建 streamdock/processes.py 与 tests/test_cli_processes.py，修改 converters/executor.py。

- [x] 先添加真实超时、子孙进程回收、工作进程异常和 KeyboardInterrupt 清理测试。
- [x] 实现共享 spawn 调用及结果/进度通道，工作进程中的标准输出统一重定向到标准错误。
- [x] 补齐转换执行器的 finally 回收、Windows 进程树清理和资源关闭，保持既有返回结构。
- [x] 验证已有转换执行器测试与新生命周期测试。

### 4. 媒体命令与核心适配

**Files**

新建 streamdock/media.py 与 tests/test_cli_media.py，修改 fetchers/pipeline.py。

- [x] 先添加受控样本的 probe、音视频下载、图文 auto、稳定选流、附件警告和批量失败测试。
- [x] 提取已识别媒体的下载导出函数供旧 run_pipeline 与 CLI 共用，扩展附件 warnings 字段。
- [x] 实现 media.run(args)，在共享工作进程内探测与下载，明确 auto/zip 类型映射与视频选流约束。
- [x] 验证 Cookie 文件平台范围、字幕策略同步执行、输入清单、fail-fast 与脱敏错误。

Namespace 字段包括 media_action/inputs/input_file/output/format/stream/quality/save_assets/subtitle_strategy/cookies_file/timeout/fail_fast/json/quiet。

### 5. 安装与完整验证

**Files**

新建 pyproject.toml，打包转换契约资源并调整 converters/contracts.py，更新 README.md。

- [x] 添加仓库外执行 formats 和转换的安装回归，明确 wheel 包发现和资源。
- [x] 安装 editable，验证 sd 与 streamdock 别名，构建 wheel 并在独立环境验证真实转换。
- [x] 以实际终端验证 sd PATH 菜单选择，以 JSON 模式验证结构、退出码和媒体受控样本。
- [x] 运行完整 pytest、必要的真实转换和浏览器兼容回归，记录原有失败与新增问题。
- [x] 进行独立代码审查，修复重要问题，更新计划完成状态后交付。


## 验证记录

- 已完成模块帮助、JSON、真实终端编号选择、editable 双别名、wheel 仓库外格式查询与 CSV 转换。
- 已完成混合图片转 WEBP、MP4 转 MP3 的实际内容校验，以及 Web M9 浏览器回归。
- 首轮全套为 618 passed、3 failed。两项为既有视频号 HTTP 403，一项为既有后台停止间歇失败。该后台用例有界回放 10 轮均通过，已补失败输出以便后续诊断。
- 最终审查的显式 timeout 浮点 CPU 预算及引擎临时目录归属问题已补回归修复，已完成最终全套重跑。

- 最终全套结果为 625 passed、2 failed，两项失败均为原有视频号测试访问受云代理 HTTP 403 拒绝。后台停止用例在最终全套中通过。
- 53/53 真实转换黄金样例通过，Web M9 浏览器回归通过，独立最终审查提出的问题均已修复并复核。
- Linux 上完成终端、进程清理和安装验证。macOS 与 Windows 分支尚未实机验证。
