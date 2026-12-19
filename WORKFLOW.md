# 安装与运行手册

> 本文介绍安装、运行模式、检查点恢复和结果验证。模块结构与技术路线见 [项目说明](PROJECT_BRIEF.md)。

### 本版更新（2026-12-19）

本版改进了中断恢复、分阶段进度和大批量字幕处理，修复了 MKV 分段因时间取整而误报失败的问题。翻译设置支持编辑提示词和保存个人预设。详见[本次更新](README.md#本次更新--20261219)。

<details>
<summary>2026.11.05 版功能与验证记录</summary>

2026.11.05 版新增独立超分入口，把辅助识别做成简单开关，并让识别、翻译、画面处理各自显示实际进度。完整介绍和界面见[当时的更新说明](README.md#本次更新--20261105)，本机 RTX 4080 Laptop 的用时见 [处理时间记录](docs/performance.md)。

- **单独超分**：Lite 与 NomosUni OTF Medium 可选，提供 720p / 1080p 上限和 15 秒左右画面对照，保留原声音与已有字幕。Lite 还可与翻译组合。
- **辅助识别开关**：默认开启；关闭后只做主识别，省去 C 组件和第二遍识别。两种模式都只清理明确的重复幻觉，拿不准的保留。
- **分阶段进度**：对白识别显示音频段数，翻译保留累计字幕数，画面显示段数，超分显示帧数。全部分段处理后进入拼接与检查。
- **时间对齐与播放修复**：修正部分 WMV/ASF 分段识别音频的时间偏移，以及美颜共享工具目录和 10-bit HEVC 播放兼容问题。
- **安装入口**：新增根目录 `安装轻量超分.cmd`，补齐模型与运行组件下载说明；视频翻译按是否开启辅助识别准备对应组件。

该版发布前已跑完单独 NomosUni 超分、Codex 关闭辅助识别、DeepSeek API 开启辅助识别三条实际任务。公开版的 Lite / NomosUni 下载与文件校验、C 依赖解析及主要下载入口已核对。

</details>

## 0. 阅读导航

| 现在想知道什么 | 直接看哪里 |
|---|---|
| 项目由哪些模块组成、为什么这样拆 | `PROJECT_BRIEF.md` 第 2–3 节 |
| 正常投片应该选哪个模式 | 本文第 1–3 节 |
| 中途失败后如何恢复 | 本文第 4 节 |
| “机器通过”和“最终通过”差在哪里 | 本文第 5 节 |
| 如何记录耗时、资源与验证边界 | 本文第 6 节 |
| 命令行入口与处理范围 | 本文第 7 节 |
| 并行、模型选择和开头校时如何运行 | 本文第 8–9 节 |

桌面首页为“去马、翻译、单独超分、美颜”。去马、翻译先选择视频，再在准备页独立或双选；已有字幕视频换格式位于右上角设置。只选去马时不检查翻译服务；SRT 仍可通过翻译入口导入，不能用于去马。一个功能也没选时提示至少选择一项。

## 新机器安装

源码位于 `src/`，安装脚本位于 `scripts/`。桌面仍从根目录 `启动翻译流.cmd` 打开；命令行可用 `.\scripts\python.cmd -m <模块名>`，它自动加载本项目源码并优先使用 `.venv`，也可通过当前进程的 `TRANSLATION_FLOW_PYTHON` 指定 Python。使用下文的原生 `python` 或 `$Python` 命令前，在仓库根目录的同一 PowerShell 窗口设置 `$env:PYTHONPATH = (Resolve-Path .\src).Path`。

先按 README 建立 Python 3.12 x64 的 `.venv` 并运行 `-ValidateOnly`。主程序只用标准库；C 识别在单独的虚拟环境中安装。配置样例 `config/local.example.psd1` 可复制成被忽略的 `config/local.psd1`，只接受静态字符串，不写 Key、`$env` 或 PowerShell 表达式。

桌面 Python 顺序为显式参数/本地配置、项目 `.venv`、兼容已有用户的 Codex 内置 Python、PATH。没有 Codex 内置运行时不影响显式 Python 或 `.venv` 使用。桌面的工具根可由参数/本地配置指定；CLI 不读取 `local.psd1`，用 `--tool-root` 或当前进程的 `TRANSLATION_FLOW_TOOL_ROOT`。Jasna 的进程环境设置优先于本地配置；窗口内可再修改。配置路径须指向当前机器实际安装的位置。

### 工具和模型的目录

以下 `<工具根>` 默认为源码下 `workflow/tools`，也可选短英文绝对路径并在桌面配置中填写 `ToolRoot`。先手工取得组件，源码不会自动提供它们：

| 用途 | 固定组件/来源 | 在工具根下的实际路径 |
|---|---|---|
| 视频探测、封装 | [Gyan FFmpeg 8.1.1 essentials ZIP](https://github.com/GyanD/codexffmpeg/releases/download/8.1.1/ffmpeg-8.1.1-essentials_build.zip) 的完整 Windows x64 包 | `ffmpeg/ffmpeg-8.1.1-essentials_build/bin/ffmpeg.exe` 和 `ffprobe.exe` |
| A 识别 | [whisper.cpp v1.9.0](https://github.com/ggml-org/whisper.cpp/releases/tag/v1.9.0) CUDA 12.4 x64 包，保留依赖 DLL | `whisper-cublas-12.4.0-bin-x64/Release/whisper-cli.exe` |
| A 默认模型 | [whisper.cpp GGML 模型库](https://huggingface.co/ggerganov/whisper.cpp/tree/main)，非量化 `ggml-large-v3-turbo.bin`，约 1.51 GiB | `LLPlayer-v0.3.0/whispermodels/ggml-large-v3-turbo.bin` |
| A 可选模型/旧任务 | 同一模型库，非量化 `ggml-large-v3.bin`，约 2.88 GiB | `LLPlayer-v0.3.0/whispermodels/ggml-large-v3.bin` |
| 开头局部校时（可选） | 同版 Whisper 的 `whisper-vad-speech-segments.exe` 与 [Silero v6.2.0 GGML](https://huggingface.co/ggml-org/whisper-vad/tree/main) | 前者放 `whisper-cublas-12.4.0-bin-x64/Release/`，后者放 `whisper-vad/ggml-silero-v6.2.0.bin` |
| C 识别环境（辅助识别开启时需要） | faster-whisper 1.2.1 / CTranslate2 4.6.0，完整锁定列表见 `scripts/asr_fusion/requirements-faster-whisper.lock.txt` | `asr-lab/venvs/faster-whisper-1.2.1/Scripts/python.exe` |
| C 模型（辅助识别开启时需要） | [Systran large-v3 固定快照](https://huggingface.co/Systran/faster-whisper-large-v3/tree/edaa852ec7e145841d8ffdb056a99866b5f0a478)，由下面脚本下载并核对 | `asr-lab/models/faster-whisper-large-v3/`，含 model.bin、tokenizer/config/vocabulary 等文件 |
| 画面处理 | [Jasna v0.10.0 Windows NVIDIA 包](https://github.com/Kruk2/jasna/releases/tag/v0.10.0)，完整解压到英文路径 | 默认 `jasna/jasna.exe`，或配置 `JasnaPath` |
| 轻量超分（可选） | 固定 Upscayl Lite 与 NomosUni OTF Medium；下方安装入口 | `super-resolution/`，NomosUni 位于其 `nomosuni-otf-medium/` 子目录 |
| 美颜播放（可选） | MediaPipe Tasks Vision 0.10.21 + FaceLandmarker float16 v1；下方安装命令 | `beauty-player/` |

`LLPlayer-v0.3.0` 只是沿用的模型目录名，不要求下载 LLPlayer。也不要因下载站出现新版本就替换上述版本或改名假装一致。下载后核对上游校验值并保留对应许可；上游分发内容和链接可能变化，下载时仍需核对。第三方分发限制见 `THIRD_PARTY_NOTICES.txt`。

NVIDIA 驱动须满足所选 CUDA 和 Jasna 包要求。超分推理使用 Vulkan，视频由 FFmpeg/libx264 编码，不依赖 CUDA；当前只验证了 NVIDIA，未验证 AMD/Intel 或纯 CPU 的完整交付。模型文件、CUDA wheel 和视频检查点合计需要数 GiB 到数十 GiB，具体取决于输入。A 的临时路径必须是纯 ASCII；若自动选择的位置不可写，可仅在启动进程中设置 `TRANSLATION_FLOW_ASCII_WORK_ROOT` 到同盘可写英文目录。同盘可用硬链接避免反复复制模型。

### 安装超分组件

单独超分只需 Python、FFmpeg 和这些组件。双击根目录 `安装轻量超分.cmd`，或从根目录运行：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\src\desktop\Install-SuperResolution.ps1
# 只安装所需模型；默认 all 准备两款，不改变界面的 Lite 默认值：
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\src\desktop\Install-SuperResolution.ps1 -Model nomosuni-otf-medium
```

脚本使用 `config/local.psd1` 的 PythonPath / ToolRoot，也可用 `-PythonPath` / `-ToolRoot` 指定；未配置时优先用项目 `.venv`。`TRANSLATION_FLOW_SR_ROOT` 可单独覆盖超分目录。安装后 Lite 约 9.36 MB，NomosUni 另约 9.70 MB；下载 NCNN 的原始 ZIP 会比最终安装内容更大。安装不运行 GPU，不修改系统环境，任务也不会自动下载。已存在且版本不符的组件会保留并提示。

网络无法直连时，可从[Upscayl 固定版本](https://github.com/upscayl/upscayl/tree/4f39acfc6f88260d105920a64deff8431d5e1544)手工取得 `resources/win/bin/` 中的程序与 DLL、`resources/models/upscayl-lite-4x.*` 和 LICENSE，按 `src/video_enhancement/setup.py` 的 FILES 表存放，重跑安装会核对并跳过已有文件。NomosUni 可从[模型原始发布](https://github.com/Phhofm/models/releases/tag/2xNomosUni_compact_otf_medium)和[兼容 NCNN 发布](https://github.com/TNTwise/SPAN-ncnn-vulkan/releases/tag/20240831-055257)下载，再显式复用本地文件：

```powershell
.\scripts\python.cmd -m video_enhancement.setup --model nomosuni-otf-medium --runtime-archive C:\Downloads\span-ncnn-vulkan-20240831-055257-windows.zip --model-directory C:\Downloads\NomosUni --destination C:\TranslationFlow\workflow\tools\super-resolution
```

模型目录放原版 `2xNomosUni_compact_otf_medium_fp16.bin` / `.param`。程序按项目固定摘要核对，未转换或重写权重。第三方许可分别保留，见 `src/video_enhancement/THIRD_PARTY.txt`。这里只增加超分，不提供运动插帧；当前支持 SDR，需重编码的 VFR 按平均帧率归一化。可先做 15 秒对照再决定是否跑整片，效果和速度随素材及显卡变化。

### 安装 C 和美颜组件

C 仅在开启「辅助识别」时需要。以下命令需要联网，会下载依赖/模型；只在决定安装时执行。从源码根目录运行，`$Tools` 替换成与桌面 `ToolRoot` 相同的路径：

```powershell
$Python = (Resolve-Path .\.venv\Scripts\python.exe).Path
$Tools = Join-Path (Get-Location) 'workflow\tools'
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\asr_fusion\setup-dependencies.ps1 -BootstrapPython $Python -LabRoot (Join-Path $Tools 'asr-lab')
```

脚本固定 C 模型 revision 和 7 个文件的大小/SHA256，使用仓库里的完整 pip 锁定列表，并保留安装清单；不修改系统 PATH。`-SkipModel` 只跳过模型，仍会下载/安装 CUDA 等依赖。C 环境使用 Python 3.12；2026-11-05 已在全新 Python 3.12 环境联网完成这 28 个包的解析和下载检查；没有据此声明新 GPU 上的 C 推理通过。

美颜可单独显式安装（约 22 MiB），不运行媒体或人脸推理：

```powershell
& $Python -m beauty_player.setup --destination (Join-Path $Tools 'beauty-player')
```

### 只读检查

```powershell
& $Python -m translation_flow.diagnostics --mode video --provider codex --tool-root $Tools
& $Python -m translation_flow.diagnostics --mode video --provider deepseek --tool-root $Tools --asr-a-model large-v3
& $Python -m translation_flow.diagnostics --mode picture --tool-root $Tools --jasna 'C:\Tools\Jasna\jasna.exe'
```

API 服务替换成实际所选的 provider。`missing_paths` 列出必须补齐的文件；`optional_checks` 单列开头校时组件，缺失时警告但不升级为运行 Gate。`paths_available` 不代表文件内容正确、C 依赖可导入、登录有效、GPU 就绪。这里不启动任何媒体工具/模型，也不发送服务请求。

### 首次画面短样验证

普通去马及双选任务不需要历史 `acceptance_report`。硬条件是当前工具、模型、TensorRT 引擎及输入输出路径可用；正式后端仍检查 Jasna 版本、引擎非空、实际解码方式、轨道、时长和接缝。技术通过不代表人工观看通过。

先按 Jasna 0.10.0 的安装说明完成本机引擎编译。当前配置为 BasicVSR++ / lada-yolo-v4 / batch 4 / fp16 / clip 90 / overlap 8 / HEVC CQ28；七个引擎路径可用 `workflow-plan` 查看。引擎须来自当前 GPU/工具组合，源码不携带它们。

单张 RTX 4080 SUPER 且未设置 `CUDA_DEVICE_MAX_CONNECTIONS` 时，画面处理仅向 Jasna 子进程传入 `CUDA_DEVICE_MAX_CONNECTIONS=1`。在上述显卡条件下，若 CPU 为 9950X3D、Windows 报告两组各 16 个逻辑处理器且原亲和性未受限，还会让该子进程使用 96 MiB 三级缓存所在组。按缓存拓扑选组，保留其他应用的处理器分配。检测失败或硬件不匹配时沿用原设置。设置 `TRANSLATION_FLOW_JASNA_TUNING=0` 可禁用该调度优化。

**桌面入口：** 设置 → 视频工具 → “首次画面验证：选择短视频”。选择有权使用的 30–60 秒本地短视频，确认只选去马、保存到新目录，点击开始。它复用普通去马队列和技术检查，保留原声音与已有字幕。先观看成片，再决定是否处理长片；程序不会将这次点击或技术完成写成“已人工验收”。

**从较长视频抽取 60 秒：** 复用已有 CLI，`--short-start` 默认 `00:00:00`，可换成实际有内容的起点，各步骤须沿用同一个起点和新目录。源视频需要覆盖所选窗口，不再要求 95 分钟素材。以下操作由用户显式运行，会使用本地媒体工具；只有 `process-short` 使用 GPU。

```powershell
$Source = 'C:\Media\sample-input.mp4'
$Short = 'C:\TFWork\short-check'  # 新目录，保留旧结果
$Jasna = 'C:\Tools\Jasna\jasna.exe'
$env:TRANSLATION_FLOW_TOOL_ROOT = $Tools
& $Python -m jasna_picture.cli plan --source $Source --work-dir $Short --jasna $Jasna --short-start '00:00:00'
& $Python -m jasna_picture.cli run --source $Source --work-dir $Short --jasna $Jasna --short-start '00:00:00' --step prepare-short
# 确认 Whisper A/C 等 GPU 工作已退出、引擎编译已完成后才执行：
& $Python -m jasna_picture.cli run --source $Source --work-dir $Short --jasna $Jasna --short-start '00:00:00' --step process-short --confirm-gpu-ready --confirm-engines-ready
& $Python -m jasna_picture.cli run --source $Source --work-dir $Short --jasna $Jasna --short-start '00:00:00' --step verify-short
```

观看 `outputs/short_restored.mkv`，技术记录为 `logs/verify-short.json`。CLI 短样只交付视频轨；声音、字幕与最终封装通过桌面短视频另验。它不证明长片质量或持续运行稳定性，不必复制报告到固定工具目录。

### 可选的 30 分钟工程回归

需要验证长时稳定性和分段接缝时，再使用覆盖完整 30 分钟窗口的素材。它是显式工程回归，不是普通新用户开始任务的前置要求。短样技术通过并由用户观看认可后：

```powershell
& $Python -m jasna_picture.cli workflow-plan --scope acceptance --source $Source --start '00:00:00' --work-dir 'C:\TFWork\acceptance' --output 'C:\TFWork\acceptance.video-only.mkv' --gate-report (Join-Path $Short 'logs\verify-short.json') --jasna $Jasna
# workflow-preflight 使用同一组参数，检查版本、引擎和媒体，不运行模型。
# 决定运行时改用 workflow-run，增加 --confirm-gpu-ready --confirm-gate-viewed。
```

`acceptance/reports/workflow-report.json` 保留技术证据，观看结论单独记录。无需填写 `AcceptanceGateReport` 才能处理普通任务。旧配置、请求与 manifest 中的 Gate 字段仅为旧任务恢复保留，不读取为普通准入条件，也不自动证明当前素材获人工认可。

本项目没有一键安装全部组件或自动验收新 GPU 的功能。下载、驱动、引擎编译和本机观看需分别完成；路径检查及离线测试不能代替它们。

## 1. 桌面入口与运行模式

根目录 `启动翻译流.cmd` 是唯一用户入口；`scripts/预览新版界面.cmd` 只转发到同一入口。其他命令行入口也集中在 `scripts/`。

1. 点首页去马、翻译或单独超分的“选择视频”，可多选；翻译入口兼容 SRT。美颜卡直接打开播放窗。
2. 独立勾选所需功能，选择保存位置与 MKV/MP4。
3. 点“开始处理”。需要字幕外发时沿用本次授权与所选服务检查；仅去马只检查本地去马与封装工具。
4. 自动运行，完成后点“打开结果”。中途停止会保留已完成检查点，从“任务”页按原请求继续。

### 字幕导入检查

- 导入视频后异步检查：先读取同名或 `片名.语言` 的 SRT/ASS/SSA/VTT 和内嵌字幕轨；中文标签明确的轨道直接视为已有字幕，未标语言的文本轨抽取短窗口判断中文对白。
- 没有找到时，最多在全片 12 个分散时间点抽取画面下部，用本机 Windows 中文 OCR 每批检查 4 帧；找到一句明确的中文对白就返回证据，不再检查后续批次，不检查整片覆盖率。字幕组标记、广告、仅含汉字的标题与明确日文文本不会单凭“有文字”认定为中文字幕。
- 检测到的文件自动跳过翻译；全部已有字幕时取消翻译勾选。可重新勾选翻译，或选“已有中文字幕也重新翻译”覆盖判断。批量分别分流，双选任务中已有字幕的文件只去马；全部无需处理时不创建任务、不检查翻译服务。
- 去马由用户勾选决定。仅去马时复制匹配的外挂字幕到成品旁，并沿用成品文件名，使播放器仍能找到；不覆盖不同内容的已有外挂字幕。
- “抽样未检测到”不能证明没有；工具缺失、中文 OCR 未安装、探测失败会显示“检查未完成”，保留原选择。字幕只出现在画面上部、对白稀少或 OCR 误识别时可能漏检，用户可以直接取消翻译。
- 原任务恢复沿用原请求和检查点，不按新的导入结果改变任务。检查结果只在当前窗口内复用，源文件、关联字幕或工具路径改变后重新检查。输入与抽帧/OCR 始终留在本机。

| 选择 | 正式执行路径 | 用户成品 |
|---|---|---|
| 仅精修字幕，视频输入 | `translation_flow.cli`：A 或 A+C/fusion → 轻量重复清理 → 所选服务翻译润色 | 中文字幕、原画/原声音 MKV 或 MP4 |
| 仅精修字幕，SRT 输入 | `translation_flow.srt_desktop` | 中文字幕及检查报告 |
| 仅去马，视频输入 | `full_workflow.picture_cli` → Jasna → final_mux | 去马后 MKV/MP4，保留原声音及已有字幕 |
| 双选，视频输入 | `full_workflow.cli`：所选识别完成后字幕与去马并行 → final_mux | 去马后视频、原声音、精修中文字幕 |
| 单独超分 | `video_enhancement.cli`：Lite 或 NomosUni → final_mux | 超分 MKV/MP4，保留原声音与已有字幕 |
| 翻译＋超分 | `full_workflow.cli`：识别完成后翻译与 Lite 并行 → final_mux | 超分视频、原声音、中文字幕 |

字幕与双选可使用九种翻译入口。双选不自动切换 Codex/模型。MKV 是字幕主线的正式检查点；选择 MP4 时自动追加 MP4，已完成 MKV 保留。仅去马不构造 provider 或字幕授权，也不要求输入 Key。MP4 不支持源片图形软字幕时提示改用 MKV；不能丢轨冒充成功。仅去马按当前段完成后停止，封装开始后完成验证和发布；双选用户停止同时通知两支，普通单支故障仍让另一支保留成果。

独立诊断入口：

- `scripts/run-jasna-picture.cmd`：画面计划、预检和正式处理。
- `scripts/run-final-mux.cmd`：只做最终薄封装。

这些 CLI 用于短样、排错和模块验收；普通生产由桌面入口调用。

### 1.1 后端工具配置与环境清单

后端默认从当前项目的 `workflow/tools` 定位既有固定工具布局。换机器或在另一份源码目录复用现有工具时，使用 `--tool-root <工具根目录>`，或在本次终端设置 `TRANSLATION_FLOW_TOOL_ROOT`。多份源码可以共享同一工具目录，无需复制大型模型。

桌面启动时读取 Git 已忽略的 `config/local.psd1` 中的 `PythonPath`、`ToolRoot`、`JasnaPath`。Python/工具根的显式启动参数优先；Jasna 的既有进程环境优先。设置 → 模型与本地工具可修改 Python、工具根和 Jasna；每个新任务保存本次解析出的路径，常驻后台启动新任务时使用这些值，已入队的任务保持原配置。旧 `AcceptanceGateReport` 只为恢复旧 manifest 保留。配置不放 Key，不进入 Git；CLI 使用自己的参数/环境配置。

完整流程支持 `--jasna <jasna.exe>` 或 `TRANSLATION_FLOW_JASNA`，默认工具根下的 `jasna/jasna.exe`。普通模式不检查历史验收报告。旧 `--acceptance-gate-report` / `TRANSLATION_FLOW_ACCEPTANCE_REPORT` 仅保留原任务元数据身份，不能作为当前人工验收证据。

从 `启动翻译流.cmd` 打开设置，在“模型与本地工具 → 本地工具”里点击“检测本机并复制脱敏摘要”。它按当前功能检查组件，尝试启动所需的 FFmpeg 和 ffprobe 读取版本，对保存位置做临时写入测试，显示剩余空间。摘要不含完整路径、密钥和字幕。它不会登录、外发或运行模型。修正 Python、工具根目录或 Jasna 后可以再次检测。仅选择画面或换格式时无需翻译账号。文件选择页的输入大小和磁盘余量仅供参考，编码结果和分段还要占用空间。

需要从命令行得到同一份摘要时，可运行 `python -m translation_flow.desktop_access --support --mode full --provider codex --tool-root "工具根目录" --output-dir "保存目录"`。成功的本机检测只说明所列检查通过。翻译服务响应要在授权后验证，Jasna 版本和 GPU 要在正式画面预检及处理时确认。

以下命令仅列出本地路径，不启动工具或翻译服务。清单含本机路径，分享前请改用上述脱敏摘要。

```powershell
python -m translation_flow.diagnostics --mode srt --provider codex
python -m translation_flow.diagnostics --mode video --provider qwen --tool-root "已有工具根目录"
python -m translation_flow.diagnostics --mode full --provider codex --tool-root "已有工具根目录" --jasna "已有jasna.exe"
```

`paths_available` 只证明列出的路径存在；`missing_paths` 会列出缺失项并退出 1。不会验证登录、API 连通、GPU 或模型完整性，不读取 Key 值、不下载或安装依赖。独立 SRT 的 API 模式只需要项目 Python；Codex 模式还需要官方 CLI 及用户另行完成的本机登录。

新任务默认保存到 Windows“视频”目录中的 `TranslationFlow`，不再随源码目录加深。启动脚本支持 `-OutputDirectory <输出目录>` 覆盖该默认值。开始前先检查保存目录可写，以及当前模式的字幕批次缓存路径是否超过 Windows 限制，再检查登录和服务；后端使用同一缓存路径规则。该参数不改写已排队任务的请求或检查点；更换保存位置需要新建任务。

### 1.2 字幕翻译小样

1. 在源码目录双击 `启动翻译流.cmd`，默认选择“精修中文字幕”。先使用 `tests/fixtures/api-acceptance.ja.srt` 的普通人工小样，拖入后确认提示“已识别字幕文件”，选一个独立输出目录；改放视频时自动改为识别对白，无需选择另一种任务类型。
2. 选择翻译服务。Codex 使用本机已有 ChatGPT 登录，其余方式填写本次 API Key。除 Codex 和 DeepSeek 外，需填写服务提供的准确模型 ID。Qwen 和 Kimi 的地域须与 Key 一致。输出 token 上限须受所选模型支持。切换服务或地域会清空旧 Key。
3. 在准备页选翻译风格。需要自定义时点“编辑提示词”。服务设置提供模型、地域与输出上限选项。可在“本地工具”中指定 Python 和工具根目录。独立 SRT 不需要 FFmpeg、Whisper 或 GPU。
4. 点“开始处理”，核对弹窗中的服务、模型、地域和字幕范围后确认。成功页核对真实 SRT 和报告；报告有疑点不代表已经人工确认译文。请求/事件/缓存保存在输出目录的 `.srt-translation/<job-id>`，不会保存 Key。
5. 用“停止并保留进度”检查停止边界；HTTP 当前请求允许返回并缓存，Codex 只停止自己创建的 CLI。任务中心选中该任务后“按原请求继续”，核对恢复的模型/地域/上限，再确认本次授权。已完成且校验匹配的 SRT 可无 Key、无新调用复用；未完成 API 任务可复用同一后台仍保留的本次 Key，后台重启后需要再次填写。
6. SRT 小样由用户确认后，再独立测试原画字幕的 MKV/可选 MP4。界面的正式视频模式仍走原后端和检查点，不以 SRT 小样代替视频处理验收。旧任务按其正式请求恢复。

**修改提示词**

在“编辑提示词”中选择预设。通用风格必填，语境分析、初译、精修可分别补充要求。点“应用”即可使用。名称留空只在当前窗口使用，填写新名称可另存为个人预设。点“恢复官方预设”后再点“应用”可恢复默认值。编号、时间码、返回格式和完整性仍由程序检查。

个人预设保存在当前源码目录对应的本地队列目录中，文件名为 `translation-prompts.json`。任务使用的非 v1 文本会保存在 `request.json` 中并随相应阶段发给所选服务。不要填写密钥。修改提示词后请新建任务，原任务继续使用原文案。

发布者更新桌面默认值时，将 `src/translation_flow/translation/prompts.v1.json` 复制为同目录的 `prompts.json`，只编辑副本，保留两种风格和四个字段。重启窗口后新任务使用新版预设。缺少新版文件时默认使用 v1，格式错误时提示已回退。没有提示词快照的历史任务和原 CLI 风格始终读冻结的 v1。

### 1.3 通用队列与后台接口

桌面可多选或拖入多个文件，确认本批授权后顺序处理。已有任务运行时，可点“新建”继续选文件、编辑并加入队列；后台刷新和旧任务的完成/失败/停止不替换正在编辑的草稿。提交被拒时保留文件与设置供重试。在进度页停止只影响当前文件；“任务”页可以暂停后续项或停止并保留全部进度。任务交给后台并确认后可关闭窗口，重新打开同一源码目录的入口会接回队列；没有设置开机自启。恢复使用原请求和设置，同一后台仍保留本次 Key 时可以直接继续，后台重启后再填写；若要更换设置，应新建任务。

字幕初译与精修分阶段显示已完成条数。画面显示通过检查的段数，Jasna 开始处理后另显示当前段已处理的帧数。首帧后每隔至少 10 秒、且帧数有所增加时才更新。段内帧数只用于显示，恢复仍按已验证的整段进行。服务临时限流时会显示下一次重试的倒计时，画面可继续运行。字幕和画面分别保留计数、等待状态、失败原因和最后进度时间。某条线超过两分钟没有进展时，即使另一条线仍在更新，也会提示并暂停剩余时间估算。某条线失败会立即显示原因，另一条线继续保存成果。关闭后重开同一入口可接回后台进度。队列的总耗时从首次启动算起，包含暂停和重试间隔。计时报告的 `elapsed_seconds` 从首个可用的正式启动事件算起，另列各次运行耗时。

更新桌面脚本后，关闭旧窗口并从正式入口重开以加载新代码；已交给后台的任务继续运行。仅重开窗口不会热加载后台 Python，更新后台应等任务安全结束后使用正式 shutdown 接口，不为升级打断任务。不要直接改 queue.json 或请求文件。历史列表的“按原请求继续”还原设置并显示本次确认页；只有请求记录、尚未入队的任务也走这条路径。

长任务建议从 Windows 桌面双击入口启动。从受进程作业对象约束的终端启动时，子进程可能继承 `KILL_ON_JOB_CLOSE`，随外层应用退出而被结束。需要更换启动方式时，先通过界面安全停止并保留检查点，退出空闲队列，再重新打开入口并按原请求恢复。

队列默认位于 `%LocalAppData%\TranslationFlow\<项目路径摘要>`，不同源码目录分别保存。测试可通过桌面参数 `-QueueStateDirectory` 指定隔离目录。同步 RPC 和事件读取在独立 PowerShell runspace 执行；UI 每两秒查询一次，不占用绘制线程。Windows 环境同时包含 Path/PATH 时，QueueBridge 合并大小写重复的环境键，避免 .NET Framework 无法启动客户端。

正式 `.cmd` 使用 UTF-8 控制台；队列客户端同时接受有 BOM 和无 BOM 的 JSON。只有 request、没有事件/manifest/result 时，历史列表显示“请求已保存 / 无运行记录”，不将请求保存冒充为处理阶段已完成；后台错误在界面详情中保留。

进度页显示当前步骤、已用时间与“当前阶段预计还需”，详情中的总耗时与当前阶段耗时每秒更新。Whisper A 显示已识别的音频段数，Whisper C 显示最近识别到的对白时间位置。尚未收到这些数据时，页面显示“识别中 / 暂无可靠估算”，隐藏阶段权重百分比。估算仅在语境、初译和润色有足够的完成数量和时间观测后给出范围。阶段变化会重新估算，其余缺少数据时显示“正在估算”，超过两分钟无新观测显示上次更新时间。不承诺 ASR、封装或整个任务的倒计时。

新入口 `python -m translation_flow.queue_cli --state-dir <固定本机队列目录>` 从 stdin 读取一个 UTF-8 JSON 对象，stdout 返回单个 `{ok, queue}` 或 `{ok:false, error}`。无 stdin 内容等价于查询状态。客户端按需启动独立后台进程；客户端退出不会停止已经接收的任务。目录应固定在用户可写的本机应用数据位置，窗口重开后复用；不要把其中的 `worker.json` 提交或分享。

桌面调用 `Invoke-TranslationFlowQueue -PythonPath ... -WorkingDirectory ... -StateDirectory ... -Payload <hashtable>`，位于 `src/desktop/TranslationFlowQueueBridge.ps1`。调用返回 queue 对象，失败抛出可显示的中文错误；同步 RPC 由 `TranslationFlowQueueUi.ps1` 在后台 runspace 调用。原 `TranslationFlowProcessBridge.ps1` 与直接请求入口不变。关闭窗口只释放 UI 客户端，不发 `stop` 或 `shutdown`。

| action | 输入 | 行为 |
|---|---|---|
| `status` | 无其他必需字段 | 返回队列、后台 PID、代码目录与 Python 路径；不启动媒体任务 |
| `enqueue` | `items:[{request_path, tool_root?, python_path?, jasna_path?, api_key?}]`；含字幕任务必须 `authorized:true` | 无法读取或解析的请求单独跳过，有效请求顺序入队并返回 `submission`；同一正式请求重复提交不重启；不会解除已暂停的队列，暂停期间新增项标记 `paused`。桌面开始按钮另用 `resume` 启动本次 `submission.added` |
| `stop` | 可选 `id` | 有 ID 只停所选项；无 ID 停当前项并暂停等待项；当前项显示 `stopping`，等待后端安全结束 |
| `pause` | 可选 `id` | 暂停等待项；不打断已经开始的任务 |
| `resume` | `ids:[...]`；字幕任务必须 `authorized:true`，API Key 通过可选 `credentials:{队列id:本次key}` | 核对原请求未变，重排选中的失败、停止、暂停或待处理项。后台可复用本次 Key，服务明确拒绝的 Key 需重新填写。未选中的暂停项不恢复，已完成项不重跑 |
| `shutdown` | 无 | 仅无运行中任务时退出后台，保留队列；不是关闭窗口操作 |

队列 ID 是稳定的请求路径标识，不代替正式 `job_id`。每项包含 `request_path`、`job_id`、`mode`、`source`、`provider`、`result_path`、`status`、`message`、`stage`、`progress` 及完成后的 `outputs`。状态为 `queued / starting / running / stopping / paused / stopped / blocked / failed / interrupted / completed`；`progress` 来自正式事件，不代表估计剩余时间。`has_session_key` 表示后台内存中是否还有该项的本次 Key，只返回布尔值。

任务页统计最近提交的一批，列出已完成、待处理、失败和仍在运行或排队的数量。已完成项可直接打开成品。待处理项包括等待修复的 `blocked`、人为暂停、停止和中断。队列同时只运行一项，跳过缺少必要条件的任务，按原顺序继续其他项。

- 登录失效或明确欠费时，同一 Codex 会话或同一服务且共用该 Key 的后续任务等待。账号匹配只在后台内存中完成。临时限流由原翻译流程有限重试，队列不额外重发。单次模型权限错误不冻结其他账号。
- Jasna 版本或配套引擎异常会影响使用同一安装的任务。目标盘满会影响写入该盘的任务。损坏的源片只影响本项。已启动的另一条主线仍可完成。未启动的双选任务会整项等待，已有正式翻译报告的双选任务可先走本地复核，单独补封装不需要翻译服务。
- 检查任务卡片提示，解决原因后点“核对后继续”。只恢复选中的任务，需重新确认的字幕外发由用户授权。若 API 服务明确拒绝了原 Key，请在本次会话重新填写。有关联的其他待处理项不会自行重启。

后台将正式终态事件中的失败详情带入 `detail`、`error_code`、`recovery_hint`；启动或完成报告异常也提供对应原因与恢复提示，完整记录仍在该项的 `events.jsonl` 和报告中。`warning_count`、`last_warning` 供界面展示提醒，提示本身不暂停队列或将通过的产物改成失败。若单项请求文件或进程退出后的记录被占用，先自动重试五次。仍无法读取时，保留该项并继续下一项。队列文件本身无法写入时，先恢复磁盘空间或目录权限，后台会再次尝试写入。

最近一次入队反馈位于 `submission`：`added` 为新加入的队列 ID，`existing` 为已存在的 ID，`skipped` 为 `{request_path,message}` 列表，`message` 为本次摘要。界面应在提交后展示被跳过的输入，避免误以为全部已加入；全部请求无效时返回错误。字幕授权缺失、Key/工具目录参数类型错误或同一任务的请求设置改变仍使整次提交报错，不会悄悄改变任务设置。

队列使用六个模块，包括 `translation_flow.cli`、`translation_flow.srt_desktop`、`full_workflow.cli`、`full_workflow.picture_cli`、`media_planning.cli` 和 `video_enhancement.cli`。UI 仍按原规则生成各任务 request，保持源文件、供应商、模型、地域、上限与恢复身份；新队列不替 UI 生成或修改请求。出于队列等待期间的配置一致性，原 request 若改变会拒绝启动/重试，应另建正式任务。仅去马请求位于 `.picture-workflow/<job-id>`，使用 `job.result.json`；双选继续使用 `.full-workflow/<job-id>` 的 `workflow.result.json`。

Key 通过 QueueBridge 的 UTF-8 stdin 与仅监听 `127.0.0.1` 的随机鉴权本地 RPC 进入后台内存，不放命令行、queue.json、request 或日志；RPC 明确绕过代理并禁止重定向。`worker.json` 中仅有本地控制连接信息及随机控制令牌。暂停、停止或失败保留同一后台进程内的 Key，继续时无需重复填写；成功完成后释放该项 Key。后台重启丢失内存中的 Key/本次授权，因此等待项暂停；已启动子进程可继续并由新后台按进程创建身份跟踪。继续任务仍需确认本次字幕外发范围。

停止按阶段采用不同边界：Whisper A/C 运行期间约每 0.2 秒检查取消，停止本任务拥有的转录进程树，目标是在几秒内退出并释放负载，不等待整个识别阶段；界面确认后台退出前仍显示“正在停止”。A 的成功分块保留，被打断分块的 `.incomplete` 标记阻止残缺 SRT/TXT 被当作成功，恢复时仅重算未完成分块。HTTP 翻译仍保留当前已发出批次的成功响应再停；重封装可以在媒体探测或短预检后停止，完整 mux 开始后完成验证和发布，再停后续任务。停止请求到达时若该项已经成功，显示完成并保留结果，不把它改成失败。不承诺断电后从任意帧继续，也没有增加开机自启、系统服务或自动登录功能。

## 2. 运行前检查

翻译或完整工作流每次必须明确：

1. 源片和输出目录；
2. 翻译风格；
3. 本次供应商和模型；
4. 本次只外发字幕文本的授权；
5. 画面工具与引擎是否已安装，并先用短视频确认本机可运行；
6. Whisper A/C 完成并退出后，画面才能使用 GPU。

Codex 不填 Key，使用官方 CLI 的本机 ChatGPT 登录与账户额度。新版提供“登录 ChatGPT”“重新检测”，找不到程序时提供官方安装说明；登录按钮启动官方浏览器授权，完成后自动重查，不索取、读取或保存账号密码。CLI 优先从 PATH 定位，Windows 桌面应用的标准版本目录作为后备，不固定版本哈希。在隔离工具沙箱中查不到登录，并不等于普通桌面身份未登录，应以正常本机身份检查。只读诊断仍为 `python -m translation_flow.cli --codex-status` 或 `codex login status`；“已登录”只证明认证状态，不代表已获得服务响应。

新任务在确认本次授权后、交给队列前先检查所需本地工具，并向所选服务发送固定公开测试词。测试不含影片或字幕内容，会消耗少量该服务额度。遇到临时故障最多自动重试一次，倒计时期间可点“取消检查”阻止重试和任务提交。检查通过才启动，失败在界面说明原因。恢复任务仍交由原后端判断可复用成果，不强制重复连接测试；仅换格式不检查翻译登录、不调用服务。检查不保证之后的网络、额度、媒体解码或译文质量永远正常。若没有显式代理环境变量，CLI 子进程沿用当前 Windows 用户已有系统代理，不修改系统代理、全局 PATH 或 Codex 配置。

八家 API 的 Key 只通过子进程环境传入，后端读取后立即移除。密钥不进入任务文件、日志、报告、缓存、Git 或聊天。

重新封装模式只需明确源媒体、输出目录和 MKV/MP4 目标。它不需要 Key 或字幕外发授权，也不得在请求中伪造 provider、profile 或 consent。

切换供应商或模型时新建任务，以免混用缓存。下载工具、调用服务和运行 GPU 任务前，确认所需磁盘空间、账户额度和设备资源。

## 3. 完整处理顺序

顶层调度不是等整条翻译结束后才开画面。正式顺序是：

```text
Whisper A → Whisper C → A+C 融合 → 融合 SRT 正式结构检查
                                      ├→ 外部翻译、字幕验证、原画封装
                                      └→ Jasna 画面处理
两支都成功 → 最终薄封装
正式 MKV 通过 → 按用户选择可选追加 MP4
```

其中任一分支失败，另一分支继续完成并保留检查点；本次运行不进入最终汇合。下次从同一正式入口恢复时，只补未完成分支。画面 runner 在桌面模式不向 stdout 镜像媒体日志，避免与并发 JSONL 事件流互相污染；完整日志仍写入画面工作目录。

查看画面工作目录中的 `reports/workflow-report.json`。其中 `run_timing` 记录本次 `wall_seconds`、`preflight_seconds`、`prepare_seconds`、`segments_seconds` 和 `concat_and_verify_seconds`。`processed_segments` 与 `reused_segments` 区分新处理和复用段数。`jasna_seconds` 只计本次运行，`jasna_first_progress_seconds` 汇总新段从启动到首次进度的时间，缺少观测值时为 `null`。子项已经包含在所属阶段内，不能重复相加。整片交付仍以点击开始到成片可用为准。

追加 MP4 只在正式 MKV 技术通过后运行。追加失败时 MKV 仍可使用。排除兼容或输出冲突后，点“只补 MP4”会将已通过的 MKV 作为输入，新建本地换格式任务。新结果单独记录，原任务的失败记录保留。这个操作无需翻译服务，不重做识别、精修或画面处理。

### 3.1 翻译

1. 本地工具、源媒体和请求预检；
2. 极短供应商连接检查；
3. Whisper A；
4. A 退出并记录 GPU released；
5. Whisper C（不把上一窗口的识别文字带入下一窗口，降低长片重复传播；解码设置记入 C 转录报告）；
6. C 退出并记录 GPU released；
7. A+C 保守融合，并对新任务执行有证据支持的开头局部校时（不改文字与后续时间）；
8. 在任何外部翻译前重新验证融合 SRT，并通知顶层启动画面分支；
9. 各段语境摘要沿用翻译并发设置，每段完成即保存。所有摘要依原片顺序合并为全片语境；
10. 按预计文字量把批次分成连续范围，各路按时间顺序初译，不互相领取批次；
11. 等待各路初译全部完成，按源 ID 合并并验证完整性；
12. 使用同样的固定范围润色，完成后再次按源 ID 合并；
13. 必要时一次假名残留修复；
14. 写入并重新解析正式中文 SRT；
15. 生成本地 Markdown 字幕检查表，按时间并列日文和最终中文；
16. 原画、全部原音轨和唯一默认 `zho` SubRip 封装；
17. FFprobe 和开头/中部/结尾短解码。

默认翻译批次不超过 60 条、5000 字符，并发固定为 2。初译使用全片语境和前后少量日文；润色必须等待完整初译，并可参考前后少量初译。相邻参考只帮助理解，不允许 API 返回参考 ID。可重试当前失败批次，不重复调用已经成功并落盘的批次；本地缓存写入失败直接停止，不能拆批制造重复 API 调用。无效 Key、明确余额/权限错误和用户取消直接失败。

Codex 在 ASR 前只做登录状态检查，不额外消耗一条连接测试字幕。A+C 后增加独立源文审查（详见 `PROJECT_BRIEF.md` 3.1.1），然后复用上面的全片语境、分路初译、逐条对照润色和结构验证。视频 Codex 满四批时初译和润色默认四路，语境仍最多两路。若需恢复两路，可在启动环境设置 `TRANSLATION_FLOW_CODEX_LANES=2`。改变路数不改变分批、提示、模型或缓存身份。翻译检查表附源文/译文疑点，MKV 字幕轨标题标记 Codex，任务中心显示原供应商。Codex 与其他既有服务均可在桌面双选；切换功能保留所选供应商与模型。

Codex 每次 CLI 最长 300 秒，翻译调用最多 4 次尝试，源文审查最多 2 次；登录、额度、取消或本地落盘失败不按网络故障重试。默认使用 CLI 模型策略 `cli-default`，不承诺具体模型名称。Windows 输出目录需保持较短，避免批次缓存路径达到 260 字符；后端在任何 Codex/ASR 调用前检测并提示，用户无需修改注册表或全局设置。

Codex CLI 更新后，同任务仍复用已接受的源文审查、语境、初译和润色缓存。任务在 `codex-calls/.cache-identity-codex-subtitles-v1` 固定缓存身份；旧任务由正式适配器根据最早成功调用的版本记录自动沿用原身份，不移动或手改缓存。新任务的缓存身份不含 CLI 版本，当前实际版本仍逐次写入调用报告。风格、源文摘要、适配器版本、模型策略和处理选项继续参与缓存隔离；无效身份记录保留现场并停止。

若桌面应用在 ASR 等待期间更新并移除旧 CLI，首次创建翻译子进程遇到文件不存在时，自动定位模式会重新查找已安装 CLI、核对本地 ChatGPT 登录，再尝试启动一次；显式指定的 CLI 路径不被替换。只有尚未成功创建进程时可做此恢复，进程启动后的通信、结果读取、临时目录清理或审计写入失败不因此重发模型请求。错误提示保留异常类型与系统错误码，不记录原始异常内容、字幕或凭据。

### 3.1.1 独立 SRT 使用八家 API 或 Codex

已有日文 SRT 时，使用项目 Python 执行 `-m translation_flow.translation.cli`。这条入口只产生中文 SRT、可选 JSON 报告和翻译缓存，不启动 Whisper、媒体处理或画面分支。

| `--provider` | 默认目的地 / 可选 `--endpoint-profile` | 模型 |
|---|---|---|
| `deepseek` | `api.deepseek.com` / `deepseek` | 保留既有 V4 默认与模型范围 |
| `qwen` | 北京 `qwen-cn`；新加坡 `qwen-intl` | 必须 `--model` |
| `kimi` | 中国 `kimi-cn`；国际 `kimi-intl` | 必须 `--model` |
| `openai` | `api.openai.com/v1/responses` / `openai` | 必须 `--model` |
| `anthropic` | `api.anthropic.com/v1/messages` / `anthropic` | 必须 `--model` |
| `gemini` | Google `v1beta/openai/chat/completions` / `gemini` | 必须 `--model` |
| `zhipu` | `open.bigmodel.cn/api/paas/v4/chat/completions` / `zhipu` | 必须 `--model` |
| `siliconflow` | `api.siliconflow.cn/v1/chat/completions` / `siliconflow` | 必须 `--model` |
| `codex` | 官方 Codex CLI + 本机 ChatGPT 登录；不填 API endpoint | 省略或 `cli-default` |

准备 `--input`、新的 `--output`、建议显式设置的 `--report` 和 `--cache-dir`，再选择 `--provider`、`--model`、`--profile normal` 或既有其他风格。八家 API 的 Key 只通过本次子进程的 `SUBTITLE_API_KEY` 传入，后端读取后移除；不提供命令行 Key 参数。必须带 `--consent-subtitle-text-to-provider`，值与所选 provider 一致；该授权包括语境、初译、润色和可能的假名修复。Qwen/Kimi 的 Key 与地域必须对应，程序不跨地域尝试。

Codex 不需要 Key，也不继承 `SUBTITLE_MODEL`；仅使用既有官方 CLI 适配器和本机 ChatGPT 登录。`--endpoint-profile`、`--max-output-tokens` 或非 `cli-default` 模型会在创建适配器前报错，不能拿 API 配置或 DeepSeek 授权放行 Codex。默认每次调用最长 300 秒，可用 `--timeout` 调整；API 原默认仍为 240 秒。独立 SRT 直接使用所提供的字幕文本，因没有 A/C 识别证据，不执行视频流程的 A+C 源文审查；译文疑点进入 JSON 报告的 `uncertainties`，不会混进中文 SRT。Codex 调用元数据在缓存目录下按输出路径隔离保存。

用户可在项目根目录，用已有项目 Python 执行以下小样命令（`python` 替换为本机 Python 路径即可）。执行时会把这 8 条人工编写的普通字幕发给 Codex，并使用当前账户额度：

```powershell
python -m translation_flow.translation.cli `
  --provider codex --consent-subtitle-text-to-provider codex `
  --input tests/fixtures/api-acceptance.ja.srt `
  --output .local/srt-codex/zh.srt --report .local/srt-codex/report.json `
  --cache-dir .local/srt-codex/cache --profile normal --batch-size 4
```

运行中按 Ctrl+C，会通知两路停止各自的 Codex 子进程，保留已完成批次并以退出码 2 结束；重新执行同一组参数补缺失批。已完成后验证缓存复用时，把输出和报告改成新的路径，保留输入和其他参数，正常情况下不新增翻译调用。已有结果即使带 `--force` 也不覆盖。登录、额度限制直接停止，不回退到付费 API。

旧 DeepSeek 命令及 `--consent-subtitle-text-to-deepseek` 保持兼容，但旧授权不能放行另一家。Qwen、Kimi、OpenAI、Anthropic、Gemini、智谱 GLM、硅基流动 默认使用 `--max-output-tokens 8192`；可按明确模型能力调整，不代表每个模型均有该上限。它们省略 temperature/thinking 参数，沿用模型默认值；`--temperature` 仍是旧 DeepSeek 的参数，不自动调整所选模型的参数。模型不支持当前参数时直接报错，不隐式删参数重调或改模型。

初译和润色仍是阶段内固定两路，润色等待全部初译成功。失败后重新执行同一组设置，复用成功缓存；输出上限、模型、服务商或端点改变会形成新缓存。已有最终 SRT/报告不覆盖；如需对照或演示缓存复用，选择新的输出/报告路径，沿用缓存目录。

短时限流、暂时性网络故障和可恢复的服务错误采用有限重试。桌面授权后的服务预检最多尝试两次。明确的认证、余额或模型权限错误会保留成功批次并提示处理。若等待 HTTP 响应超时，请先核对账户用量，程序不会自动重发这次可能已经计费的请求。写入缓存失败时先检查对应目录的可用空间和权限。程序不会擅自更换服务或模型。

Qwen 的 `insufficient_quota` 按临时吞吐限流处理。智谱根据错误码区分 429 中的短时限流和账户额度问题。遇到明确的输出截断，按模型能力调整 token 上限或减小批次。各家的实际连通、模型兼容性、计费与质量仍需授权小样确认。

协议参考 [OpenAI Docs](https://developers.openai.com/api/docs/guides/migrate-to-responses)、[Anthropic Messages](https://platform.claude.com/docs/en/api/messages/create)、[Gemini 兼容 API](https://ai.google.dev/gemini-api/docs/openai)、[Qwen 端点](https://help.aliyun.com/zh/model-studio/base-url)、[Kimi 参数](https://platform.kimi.ai/docs/guide/kimi-k2-6-quickstart)、[DeepSeek API](https://api-docs.deepseek.com/)、[智谱对话补全](https://docs.bigmodel.cn/api-reference/模型-api/对话补全)、[智谱错误码](https://docs.bigmodel.cn/cn/api/api-code) 和[硅基流动对话补全](https://docs.siliconflow.cn/docs/api/chat-completions-post)。

数字秒格式的 `Retry-After` 在 0–300 秒范围内由唯一共享重试层尊重，超过 300 秒则保留缓存并提示稍后继续，不额外叠加适配器重试。

### 3.1.2 视频 API 后端

使用项目 Python 执行 `-m translation_flow.cli --request <本次请求.json>`，视频在本地走 A → C → 融合，随后由所选 API 走既有语境/固定两路初译/润色，输出中文 SRT、日中检查表和原画 MKV。各服务共用这条流水线。`full_workflow.cli --request` 同样接收这一翻译配置；画面模块与既有调度保持一致。

请求保留 schema 1、job_id、input_video、output_dir、profile_id 等既有字段。Qwen 的 provider 配置示例：

```json
{
  "id": "qwen",
  "model": "qwen-plus",
  "endpoint_profile": "qwen-cn",
  "max_output_tokens": 8192
}
```

`host` 可省略，由命名端点确定；填写时须与所选地域一致。`consent` 保留 `current_run`、`subtitle_text_only`、`audio_video_local` 三个 true，并为 Qwen、Kimi、OpenAI、Anthropic、Gemini、智谱 GLM、硅基流动 带上匹配的 `provider`，例如 `"provider":"qwen"`。这些 true 必须来自本次明确同意，不能把保存过的授权当永久授权。Key 仍只由本次子进程环境 `SUBTITLE_API_KEY` 提供，不能放进 JSON。默认输出上限不代表模型通用上限，应以所选具体模型为准。

旧 DeepSeek 请求、模型/参数、三字段身份和恢复约束不变；不能为它注入新的通用 8192 上限。DeepSeek 原画任务支持 `delivery.additional_mp4`；正式 MKV 先保存，MP4 交付失败独立报告。Codex 的原画与完整流程均使用既有本机登录。现行桌面与 bridge 已接入九种 SRT/原画字幕选择，见 1.2；恢复时使用同一版本的入口。

API 任务的恢复继续使用同一 job_id、源片和公开配置：

- API 失败：保留 ASR 和成功批次；重新授权并提供 Key，只补缺失批，可能重新做一次连接小探测。
- 字幕已完成、封装失败：验证正式 ASR、翻译报告、字幕内容与配置后，无 Key 直接补封装，不重新识别/翻译。
- MKV 与报告已经完整：无 Key 验证后直接复用；原画请求可用既有 `delivery.additional_mp4` 追加本地 MP4。
- 完整工作流先复用已完成翻译结果；若只有完成字幕而封装失败，也可由翻译后端无 Key 补完再交回原编排。画面/最终交付仍按各自既有检查点恢复。
- 改服务商、模型、地域或输出上限时，另建任务和结果路径，不能混用已有终态。旧 DeepSeek/Codex 没有新字段的合法检查点继续兼容。

### 3.1.3 真实 API 小样验证方法

先选择已有账户的一家服务，明确模型、地域、外发字幕范围和调用预算。可使用 `tests/fixtures/api-acceptance.ja.srt` 的普通人工字幕；如果改用自己的字幕，先确认片段范围与使用权限。

保持正式语境、固定两路初译、全部初译完成后再润色的流程。用新的输出目录保存中文 SRT、报告和成功缓存，检查 ID、数量、时间码、空文本、阶段屏障及译文疑点。随后用同缓存、新输出路径重放，核对没有重复外部调用；失败时只补缺失批次，不手改缓存。

用户审阅译文后，再独立验证视频短样。单家服务或短样通过不能代表其他服务、所有模型或整片质量已通过。Key 只进入本次进程环境，不写进命令、文档或报告。

### 3.1.4 Codex 总流程、媒体输入与停止恢复

验证使用独立输出，不接管正在运行的任务。

**Codex 总流程。** 沿用第 3.1.2 节的视频请求，把 provider 设为 `{"id":"codex","host":"chatgpt.com","model":"cli-default"}`，`workflow_mode` 设为 `translation_picture_final`，并按本次真实授权填写 `consent`；新任务可省略 `gates`，不能填写未经用户确认的观看结论。运行命令为：

```powershell
python -m full_workflow.cli --request "本次请求.json" --tool-root "已有工具根目录" --jasna "已有jasna.exe"
```

Codex 不填 Key；A/C 退出、融合结构验证通过后，原有总流程开始另一分支，Codex 则进行源文审查/翻译。恢复验证 A/C/fusion、审查报告、独立日文参考及中文字幕的对应关系。只有封装未完成时不需要重新登录或识别；总流程的可选 MP4 只在最终 MKV 后追加，原画支线不再另做一次 MP4。

**媒体输入。** 新 ASR 任务先做本地实际轨道探测、首条音轨 1 秒解码和原画/全部音轨 1 秒 MKV 直封检查，报告写入 `asr/media-input.report.json`。文件扩展名不作为放行依据；MP4/MKV 优先，MOV/AVI/WMV 等同样由安装的 FFmpeg 验证。预检失败不进入 ASR 或翻译。它证明短样可处理，不代表全片或画面引擎支持所有编码；完整流程仍需通过画面工具和模型的预检。原画成片选择首条非封面视频轨并保留全部原音轨；额外视频轨和多音轨选择会有提示。

Whisper A 新任务优先一次解码首条音轨并按原分块边界切 WAV。分段数量或长度不符时回到逐段提取。每次只使用本次提取的 WAV，已完成的字幕分块保持原样。Windows 单卡 RTX 30/40/50 系列使用 large-v3-turbo 时，满足 CPU、空闲显存、物理内存和系统提交余量条件才会并行识别，最多三段。每段仍启动独立进程，按原顺序合并。识别进程明确报告分配失败时先等待同组任务退出，再逐段重试未完成部分一次。单路重试仍无法分配内存或显存时保留已完成分块，并提示释放资源后继续，后台不会再次启动并行识别。其他模型、无法判断资源或旧选轨模式使用单路。可在启动环境设置 `TRANSLATION_FLOW_ASR_A_WORKERS=1` 或 `2` 限制并发。

Windows 上使用首条音轨的全新 A+C 任务，片长在 30 分钟至 4 小时之间且内存充足时，可在 A 识别期间用 CPU 预先解码并按 C 原有的 VAD 参数提取语音。只有本次准备成功且参数一致才会使用临时数据，完成或取消后清理。准备失败、尚未完成或恢复任务时沿用 C 的原处理方式。GPU 仍按 A、C、画面顺序使用。可设置 `TRANSLATION_FLOW_PREFETCH_C=0` 关闭预处理。

`A.transcription.json` 的 `current_attempt_wall_seconds` 是整次 A 转录墙钟，`chunk_wall_seconds` 是分块处理墙钟。`transcribe_seconds` 累加各识别进程耗时，并行时会超过墙钟。另有 `single_pass_chunks`、`workers` 和 `memory_retry_serial` 用于核对实际分段、路数和内存重试。

新任务的 `asr.input.json` 记录首条音轨策略，A、C 都识别音轨序号 0。旧部分任务没有此记录时保持原 A 自动选轨策略，不把新策略混进已有 A 分块；旧完整 ASR 检查点直接复用。中文字幕 SRT 和 MKV 始终保留，MP4 仍使用既有本地直封路线，遇到不兼容编码提示转码或使用 MKV，不自动转整片。

**停止与恢复。** 三个翻译 CLI 都可用 Ctrl+C 请求停止。视频/完整任务也识别 `.translation-flow/<job-id>/cancel.requested`；现行桌面通过队列使用原有取消机制。Codex 停止自己创建的 CLI 子进程，HTTP API 允许已发出的请求返回并保存成功批次，后续调用停止；限流退避期间也会响应停止。Whisper 等当前阶段安全退出。完整流程已启动的画面分支按原方式结束并保留成果，随后跳过最终汇合；不是立即杀死所有媒体进程。退出 2 和 `job_cancelled` 表示已停止；同一请求重新运行会清除旧停止标记并复用成功检查点。旧 DeepSeek 恢复仍需遵守原 Key 和终态约束。

**用户测试顺序。** 先执行 1.1 环境清单和 3.1.1 的普通 8 条 SRT 小样，确认译文/疑点并用新输出路径重放缓存；再选短视频验证原画 SRT/MKV/MP4、停止与恢复；最后再用已验收画面路线验证 Codex 总流程。八家 API 服务的实际可用性、额度、速度、翻译质量和各容器播放体验分别由对应真实小样确认。离线夹具只覆盖程序行为，不能替代上述真实验证。

### 3.2 画面

1. 收到已验证的 A+C 正式交接后，检查当前工具版本、七个非空 TensorRT 引擎和源片，不要求历史验收报告；
2. 读取源片首批视频 packet，跳过 discard 预卷，记录首个可呈现 PTS；
3. 将源视频 stream-copy 为约 15 分钟单视频段；
4. Jasna 顺序处理，每段直接输出最终 HEVC；
5. 每段检查单视频轨、编码、尺寸、帧率、时长、已知解码方式证据；
   - 切段、复用和拼接允许平均帧率的分数写法有舍入差。按比较区间折算的帧率差小于半帧时，仍核对编码、尺寸、像素格式和实际时长。处理前后平均帧率标签不同时，两段容器标注时长差还须小于一帧，再用 ffprobe 只检查该段。按播放顺序核对实际包数、时间基、每包时间戳和持续时间，拒收丢包、重复时间戳或真正的时间轴变化。报告在 `frame_rate_evidence` 中记录证据。分别对两个时长标签估算的帧数取整可能产生假差异，不能据此报错。
6. 完成段和段报告同时成立后才可成为检查点；
7. stream-copy 拼接完成段；
8. 检查总时长、统一流参数和开头/全部接缝/结尾解码；
9. 写入源起点、逐段映射和真实输出接缝。

命令格式：

```powershell
.\scripts\run-jasna-picture.cmd workflow-plan <参数>
.\scripts\run-jasna-picture.cmd workflow-preflight <同一组参数>
.\scripts\run-jasna-picture.cmd workflow-run <同一组参数> --confirm-gpu-ready
```

整片 `scope=full` 从源片开头处理，不要求 `--gate-report` 或观看确认开关。`scope=acceptance` 才要求短样技术报告与 `--confirm-gate-viewed`；历史报告不能替当前成片作观看决定。具体参数以 `--help` 为准。

### 3.3 最终汇合

输入：

- 画面报告指定的处理后纯视频轨；
- 同一只读源片的全部原音轨；
- 翻译主线正式中文 SRT；
- 画面报告中的真实源起点和接缝。

处理：

- 中文字幕只做窗口裁切、整体平移和连续编号，文本不修改；
- 视频与音频 stream-copy；
- 字幕封装为唯一默认 `zho` SubRip；
- 输出必须是新的 MKV，不覆盖任何输入或已有结果。

独立命令先 `plan`，确认后再 `run`：

```powershell
.\scripts\run-final-mux.cmd plan <参数>
.\scripts\run-final-mux.cmd run <同一组参数>
```

完整生产由顶层自动读取画面正式报告，不允许调用者手猜时间映射。

如果源画面已有硬字幕，任务又明确只做画面处理，独立薄汇合可以用 `--no-subtitle`：只将处理后视频和同一源片的全部原音轨 stream-copy 到新 MKV，技术报告必须确认输出没有额外软字幕轨。该模式不修改完整工作流必须使用正式中文 SRT 的契约。

### 3.4 已有中文字幕影片重新封装

从 `启动翻译流.cmd` 选择“重新封装已有中文字幕”，再选择输出容器。后端顺序是：

1. FFprobe 读取实际 format/streams，不用文件后缀作结论；
2. attached picture 不算主视频；可用视频不是恰好一条时停止；
3. 只认 FFprobe 语言标签明确标记的中文文本字幕；没有候选、候选多于一条或仅有图形字幕时停止；
4. 显式映射唯一视频、全部原音轨和唯一中文字幕；不需要选某条音轨，因为全部保留；
5. 静态规划已知需转码时，不调用 FFmpeg 封装；规划允许时，再用当前 FFmpeg 做不超过 1 秒的同参数候选预检；
6. 预检通过后才生成整片候选，其中视频/音频 `copy`，MKV 字幕为 SubRip，MP4 字幕为 mov_text；
7. 通过容器、轨道、codec、时长和开头/中部/结尾短解码后，才独占发布正式输出和技术报告。

MP4 静态规划或 FFmpeg 预检失败时，界面必须明确显示“需要转码或改用 MKV”，且不得发布正式输出。当前不提供烧录字幕、视频/音频转码、图形字幕 OCR 或多轨选择 UI。稳定任务记录位于输出目录的 `.media-repackage/<job-id>`；源媒体和已有结果始终不覆盖。

放大到真实长样前，先用合成短样验证默认 MKV，再用已知不兼容短样验证 MP4 早停。长样 MP4 验收应从当前安装版本的 `启动翻译流.cmd` 运行；机器检查通过后，仍由用户播放开头/中段/结尾、拖动、判断同步并开关字幕。合成结果不能写成人工验收已通过。

### 3.5 本地任务中心

任务中心读取当前保存目录（默认是 Windows“视频”目录中的 `TranslationFlow`）；已有项目 `deliverables` 中的任务可通过选择该目录查看。只读取所选目录下的：

- `.translation-flow/<job-id>/request.json`、`events.jsonl`、`job.result.json`；
- `.full-workflow/<job-id>/request.json`、`events.jsonl`、`workflow.json`、`workflow.result.json`；
- `.media-repackage/<job-id>/request.json`、`events.jsonl`、`technical-validation.report.json`。

它不建立新数据库，不读取大媒体内容，也不把没有终态证据的任务猜成“仍在运行”；没有成功 result 或明确失败终态时显示“未完成 / 可恢复”。刷新时保留当前选择；没有选择时自动选中最新可恢复任务，并在操作前再次收敛已经退出但界面尚未终结的后端状态，避免“任务可恢复但按钮仍为灰色”。“按原请求继续”还原原供应商/模型等正式设置：媒体任务直接本地运行；Codex 任务无 Key 并走当次字幕授权；DeepSeek 仅翻译没有当次 Key 时只载入、不启动；完整任务仍显示当次授权页，后端决定是复用已验证翻译还是在外部调用前停止。任何含 API Key 字段的异常 request 都拒绝载入。

## 4. 检查点与恢复

### 任务后台

- 窗口关闭时队列继续运行。重新打开时，队列按当前尝试的事件序号接回任务。突然断电留下的半行事件保留原样，下一次写入从新行开始。
- Windows 队列使用独立的进程组跟踪每个请求。请求异常退出且没有正式终态，或识别子程序明确异常退出时，仍持有本次授权的队列会先确认本次进程和辅助进程已退出，再按原请求核对检查点并自动重启一次。再次异常会显示退出码和继续办法。任务启动前失败、主动停止、磁盘已满、无法确认旧进程退出和未确认的外部计费请求均不自动重启。
- 失败详情带有错误编号。前八位对应队列任务，末尾数字对应首个分支错误的事件序号。没有分支错误时使用最后收到的序号，零表示没有可用事件。登录、磁盘或工具提示不会覆盖先发生的故障。完成报告无法解析、结构不符、产物缺失或为空时，当前项显示失败，队列可继续下一项。
- 队列服务本身重启后可重新接回仍在运行的原进程。新服务没有上次的临时凭据或授权，已经中断的任务需重新确认。所有重试继续核对原请求和来源，不能借此切换服务或模型。

### 翻译

- A/C、融合、翻译批次和完整翻译结果各自有独立检查点。
- 不同源身份、翻译风格、供应商或模型不能混用缓存。
- 并发数只改变调度，不改变 prompt 或缓存身份；同一批次可在串行/两路之间复用。
- 完整翻译报告、SRT、原画 MKV 和技术报告全部匹配时，后续恢复可无 Key 复用。
- 不完整翻译或需要新外部调用时，仍须重新取得当次字幕授权；Codex 需有效 ChatGPT 登录，DeepSeek 需 Key。
- 桌面的“停止并保留进度”写入该任务的 `cancel.requested`。Codex、八家 API 及完整流程均支持该标记和 Ctrl+C；具体安全停止边界见 3.1.4。CLI 发出 `job_cancelled` 并退出 2，同任务恢复清除旧信号并复用成功批次。Codex 登录失效或额度限制保留批次，绝不回退付费 API。
- Codex 根据明确的 HTTP 状态或具名拒绝原因判断登录、权限和限流。耗时、标识符等位置的孤立数字不足以判定拒绝。遇到重连倒计时后仍须收到成功回合、正常退出和有效结果。明确失败或额度耗尽时保留已完成的批次，不能从单个数字猜测失败原因。
- Codex CLI 的计划记录（todo_list）和 item 级可恢复错误提示只作为过程信息，不按工具执行拒收；仍必须有成功完成回合和有效最终文本。命令执行、文件改动、MCP、网页搜索及未知事件类型继续拒收，错误中只记录类型名称，不记录指令、字幕或原始回复。
- Codex 的 `source-review.pointer.json` 指向独立日文参考与源文审查，`translation.report.json` 包含译文摘要和逐批疑点。完成翻译恢复校验源身份、SRT 摘要、对应报告及 MKV 文件状态；仅追加 MP4 不改变核心任务身份。不要手工修改这些文件。
- 画面在 A+C 后已经完成、但翻译分支失败时，下一次恢复复用画面正式报告，不重跑已完成画面。
- 翻译已经完成、画面需要续跑时，完整流程校验并复用已保存的翻译结果。原文检查和翻译报告中仍需核对的提示会重新显示，并写入本次完整流程的结果。不重跑识别或翻译，也不沿用上次已经解除的临时故障。

### 画面

- 只有完成段与 `technical_checks_passed` 段报告成对存在时才复用。新报告记录输出字节数。原输入、输出路径与报告相符但文件变短时，保留被截短的文件和原报告，只重做受影响的一段。旧报告仍走原来的媒体核对。
- prepare 媒体已经成功但报告未落盘时，只有最近一次抽取日志返回 0、分段连续、参数一致且总时长通过，workflow 才能补建 checkpoint。
- 未完成的 prepare（缺段、截断或失败日志）会将该次输入段目录改名为 `.interrupted-*` 保留，再重新执行流复制切段；完成报告仍正常复用。如果已有下游画面产物而准备状态矛盾，则保留现场并停止，不重建其输入。
- 媒体已完成但报告未发布时，workflow 会重新核对成功日志、已知解码方式证据、轨道、编码、时长与抽点解码；成立的 `.working.mkv` 或无报告成品自动晋升并补建正式报告。
- 不能证明完整的 `.working.mkv` 不删除、不冒充完成；自动改名为 `.interrupted-*` 保留后，只重跑当前段或最终拼接。损坏容器和不连续分段仍拒绝复用。
- 旧任务如果仅因 Gate 与新源片不同源而在 picture/final 产物产生前失败，修正正式 Gate 政策后从同一入口恢复；必须重新验证已完成翻译谱系，不手改 manifest，不重跑 API/Whisper。
- 完整工作流恢复时，桌面入口可不填 API Key；后端只有在正式翻译结果通过谱系验证后才复用并继续画面/汇合，否则在 Whisper、画面和外部调用前明确停止。DeepSeek 仅翻译新任务仍必须提供当次 API Key。
- 旧完整工作流 request 没有 `delivery` 时按“只交付 MKV”处理；以后选择追加 MP4 不改变 stable job id 或核心 manifest，可复用已完成的翻译、画面和 FinalMux，只运行或复用交付阶段。

### 最终汇合

- 只有输入谱系、源起点、接缝、输出媒体和技术报告全部匹配时才复用完成结果。
- 最终候选只在所有技术检查通过后发布。原画封装、最终封装遇到封装进程异常退出时，保留字幕和画面，只重试本次封装一次。最终成片已经发布但技术报告未落盘时，通过验收的 manifest 还须能证明文件身份、来源、字幕选择、起点与接缝均匹配，才可补建报告。遇到其他同名文件会保留现场并提示。已有验收记录中的成片大小与实物不符时也会拒绝交付。

### 编码兼容解码

WMV8（wmv2）等编码可能无法使用 VALI / NVDEC。Jasna 可用 FFmpeg 在 CPU 解码，再把画面送到 CUDA；检测、修复和输出编码仍沿用原 GPU 路线。正式流程允许这一内置兼容路径，不因软件解码提示终止，也不额外转码整片输入。CPU 占用和处理速度可能改变。

段报告的 `decoder_backend` 如实记录 `vali-nvdec`、`pyav-cuda` 或 `ffmpeg-software-cuda`；完成段和报告可正常复用。进程失败、缺少解码证据或媒体检查不通过仍保留现场并停止。遇到旧版“软件解码已终止”报错，更新后从原任务继续，复用已完成字幕和分段，不重新投片。

### 修正本地工具后继续

Jasna 首次启动可能较慢。画面预检给 `jasna --version` 预留 90 秒，仅在超时后再等一次，第二次上限 30 秒。版本不匹配或程序明确报错时停止画面分支，FFmpeg 和 ffprobe 的版本检查仍分别限时 20 秒。只重试本地版本查询，不重复提交影片或翻译。若预检最终失败，已启动的字幕分支继续运行，等字幕结果保存后从原任务恢复。

切段、单段处理、拼接或封装的工具异常退出，或本地文件遇到 Windows 短暂占用时，只在当前步骤等待 2 秒后重试一次。明确的 CUDA 显存不足改为等 15 秒，共用这一次机会。等待时可停止。显存仍不足时，后续同卡的 Jasna 任务等用户释放显存。程序保留原画质、精修和模型选择。磁盘已满、普通权限拒绝、输入冲突及明确的验收失败不会触发盲目重试。

Jasna 报出首帧后，连续 60 秒无帧进展会先检查输出文件是否增长，再参考显卡活动。文件仍在增长时继续等待。连续无进度超过步骤上限时，先结束本次进程再按上述策略恢复。启动阶段不依赖首帧前的显卡读数断定失败。若画面主程序已经退出，仍有辅助程序占用输出管道，显示退出码并保留进度，待确认没有其他写入后再继续。

在“设置 → 模型与本地工具 → 本地工具”修正 Python、工具根或 Jasna 路径，再从队列选择原任务继续。恢复会把当前工具路径交给后台，沿用原请求及已完成检查点；源片、输出目录、供应商、模型和风格仍按原请求校验。重复点击入队不会重启或改写已有任务。

### 失败处理

```text
保留现场
→ 确认失败阶段与最近检查点
→ 定位通用根因
→ 修正式代码
→ 补相关离线/合成测试
→ 从正式入口恢复
→ 核对没有重复 API/GPU/媒体工作
```

禁止手工修改字幕、缓存、manifest、报告或中间媒体来冒充正式恢复。

用户已授权自动剔除 C 的重复型幻觉候选：同一不少于 5 字的文本至少出现 50 次、占比至少 18%，且同时间 A 文本支持不超过 20% 时，删除该模式及受这些模型片段污染的 C 候选；保留所有 A 条目和时间轴，原始 C 不删除。A 支持的真实重复和零星重复不按幻觉删除。过滤动作写入 `C.repetition-filter.json` 并发出摘要；剩余 C 与最终融合仍走质量检查。C 全被过滤时使用 A 骨架，报告必须解释空候选；不把文本判断称为听音确认。

原任务恢复时，A 沿用既有成功分块，已完整落盘的 C 模型结果直接重新过滤，不重复识别。正式流程把旧 C 目录另存为 `C.interrupted-NN`，保留原识别和失败报告；新目录保留识别原稿 `C.recognized.ja.srt` 和过滤后的 `C.ja.srt`。已完整通过的 ASR 检查点按原身份复用，不因规则更新重跑。

### 自动化优先的异常分级

目标是尽量稳定地产出可观看候选，而不是让轻微对齐和展示偏差把整条流卡死：

| 级别 | 处理 | 当前范围 |
|---|---|---|
| 硬停止 | 保留现场，不发布候选 | 源片/manifest 谱系冲突；工具真实失败；媒体或字幕不可解析；关键轨道缺失；覆盖源片或已有结果；外部调用没有当次授权/Key；翻译 ID、数量、时间码不一致；A 或最终融合严重重复坍塌；过滤后仍不合格的 C |
| 自动修复 | 写明动作后继续 | 清理空文本、零/负时长 cue；验证并晋升已完成工作文件；不能证明完整时改名保留并重跑当前媒体步骤；负的可呈现起点按输出零轴夹到 0 并保留原始证据 |
| 警告后继续 | 写入事件、阶段报告和顶层结果 | cue 轻微重叠、行数/行长/单条时长、少量超出源时长、可播放的容器时长偏差、报告数值的小舍入差 |

容器时长约从 0.5–0.75 秒差异开始报警，2 秒以内继续，超过 2 秒停止；画面报告的 origin、接缝和段映射允许 50 ms 内舍入差。翻译阶段逐条 ID 与时间码仍精确匹配，因为它们决定字幕归属，不能用“观感差不多”代替。

## 5. 验收层级

### 如何理解完成状态

`technical_checks_passed` 表示对应机器检查通过。成片此时仍为 `candidate_for_human_review`，需要观看判断翻译、画面、接缝和同步；人工结论单独记录在 `human-review.json`，不覆盖技术报告。

### 翻译机器检查

- A、C、融合和中文 SRT 的结构可解析；
- 正式 A 作为时间轴骨架，融合不删除 A；新任务的原始识别 A 另存，局部校时只改变明确异常的开头时间，融合/复核/中文保持同一正式时间轴；
- ID、数量和毫秒时间码符合阶段契约；
- 清理报告明确记录被自动剔除的空文本和非正时长 cue；进入正式 A、C、融合和中文交接的文本必须非空，且每条 `end_ms > start_ms`；
- 报告记录两路固定编号范围、批次开始/完成事件和阶段墙钟；润色开始前全部初译必须完成；
- 不同 profile/provider/model/cache 没有混用；
- 原主视频和全部原音轨保留，只新增唯一默认中文字幕；
- 失败不发布残缺 SRT/MKV。

### 画面机器检查

- 工具和引擎通过预检，处理日志记录已知解码方式；
- 每段有匹配的输入/输出时长和统一流参数；
- 最终视频恰好一条主视频轨；
- 段总量和整片时长无明显缺失；
- 开头、真实接缝附近和结尾可解码。

GPU 占用高、模型日志出现 fps、引擎存在或进程退出 0 都不能单独证明画面成功。

### 最终封装机器检查

- Matroska 可读；
- 恰好一条主要视频轨且编码/尺寸与画面输入一致；
- 原音轨数量和 codec 保留；
- 恰好一条默认 `zho` SubRip；
- 总时长无明显异常；
- 开头、全部真实接缝和结尾可解码。

### 重新封装机器检查

- 容器与所选 MKV/MP4 一致；
- 恰好一条视频，codec 和尺寸与所选源视频一致；
- 原音轨数量、顺序和 codec 一致，命令证据为 `-c:v copy -c:a copy`；
- 恰好一条默认 `zho` 软字幕：MKV 为 SubRip，MP4 为 mov_text；
- 总时长在允许的容器偏差内，源文件大小/修改时间未变；
- 开头、中部和结尾的视频与全部音轨可解码。

### 人工验收

用户观看代表性开头、中段、结尾和全部接缝，判断：

- 翻译是否自然、符合既定风格；
- 是否有明显幻觉、漏译或字幕时机问题；
- 去马是否有效，是否出现涂抹、伪影或接缝突变；
- 音画与字幕同步是否可接受；
- MP4/MKV 重新封装结果能否正常播放和拖动，中文软字幕能否开关；
- 播放器中的整体体验。

技术报告生成时只能写 `candidate_for_human_review / pending`。用户之后的通过/不通过应写入独立验收记录，不覆盖原技术结果。

## 6. 耗时、资源与证据记录

阶段耗时来自正式 events/result，区分本次执行、检查点复用与暂停等待。并行阶段的耗时不能相加当作总墙钟；整体用时应按正式起止事件计算，取消后已发生的工作与暂停等待分别说明。

GPU 利用率和显存只作诊断。整卡采样包含桌面及其他进程，有限采样不能证明全程峰值或某个模型的独占占用。模型日志的 fps 也不等于整条流程的速度。

反馈问题时，提供软件版本、处理模式、错误码和复现步骤。优先使用中性素材；分享日志或报告前，删除媒体文件名、本地路径、字幕文本和凭据。

## 7. 入口与路线边界

- 视频字幕使用 A+C 主线；独立 SRT 翻译不运行 ASR。
- 画面处理使用 `jasna_picture`；`video_pipeline` 中的实验模块不属于桌面处理路径。
- Jasna 直接输出 HEVC，分段完成后 stream-copy 拼接。
- 分段用于检查点、恢复和接缝验证，不天然减少模型算量。
- 更换工具或模型后，先检查短样和路线验收，再扩大处理范围。
- 同一媒体阶段只保留一个运行者；监控使用低频、只读检查，不重复发起任务。

## 8. 并行与交付机制

### A+C 后双分支并行

- 分叉点位于融合 SRT 的正式结构检查之后；
- 普通翻译失败后画面继续完成，画面失败后翻译继续完成；
- 两边均成功才进入最终薄封装；
- 已完成翻译的恢复任务可直接启动或复用画面；
- 旧串行 manifest 可兼容恢复；
- 桌面 JSONL 事件保持有序，Jasna/FFmpeg 原始输出只进入持久日志。

### 翻译 API 固定双路

- 全片语境只生成一次；
- 初译固定拆成连续前后两路，每路内部保持时间顺序；
- 全部初译合并并验证后才启动润色；
- 成功批次原子落盘，并发数不进入缓存身份；
- 一路失败会阻止继续领取新批次，已发出的请求可完成并保留有效缓存；
- 本地缓存写失败立即停止，不能当成模型格式错误拆批重调。

`concurrency=3` 不在当前支持范围。术语一致性、措辞和具体译文质量由人工审阅，不以结构检查通过代替。

### 任务中心与可选 MP4

任务中心从正式任务目录生成列表，不另建状态库。任务卡显示保存位置，以区分同名源片的不同任务；失败页直接保留具体错误，通用恢复提示不能遮掉失败原因。恢复不绕过供应商、源片谱系、授权或检查点规则。MP4 是最终 MKV 后的独立交付层，成功、复用与失败分别记录；MP4 失败不会把已通过的 MKV 改为失败。

## 9. 阶段计时、模型选择与开头校时

### 阶段计时与模型选择

桌面按正式阶段事件显示总耗时和已完成阶段耗时，标明检查点复用。主识别显示已完成段数，辅助识别显示最近识别到的对白在原片中的时间位置。模型加载时显示等待，静音期间位置可能不变。`C.progress.json` 仅用于显示，不能用于续跑或判定识别完成。`timing.summary.json` 为事件派生的汇总，不能代替原始事件或技术报告。

视频准备页提供 Turbo（默认）和 large-v3。选择保存为 `asr_a_model` 并参与 ASR 检查点身份；缺字段的旧请求仍按 large-v3 恢复。不同模型的速度和识别质量需要同源、同参数的独立对照，字幕条数或字符数差异本身不是质量结论。

### 开头局部校时

新视频字幕任务在 A/C 退出后、融合交接和外部翻译前应用 `leading_silence_v1`。它只检查明确处于开头非语音区域的连续字幕前缀；C 文本匹配、顺序、偏移和语音重叠证据均充分时才修正时间。证据不足保持原样，不猜测、不阻断生产。

该规则不启用全片 VAD 重新识别、不整体平移字幕、不修改文字。常规融合先按原时间选文本，再转移符合条件的开头修正时间。`A.recognized.ja.srt` 保留清理后的原识别，`A.ja.srt` 是后续 fusion、复核和中文使用的正式骨架；`opening-timing.report.json` 与 ASR 报告记录 applied/no_candidate/not_applicable/skipped 及实际修改。

校时使用与 whisper.cpp 配套的 Silero v6.2.0 CPU VAD，仅复用 A 首段 WAV 的前 60 秒。缺组件或检测失败时显示 `OPENING_TIMING_SKIPPED`，保留原时间继续；取消必须正常传递。新 ASR marker 保存 `opening_timing_policy=leading_silence_v1`；没有该字段的旧部分任务不改变时间，完成 ASR 直接复用，避免污染已有翻译缓存。SRT 输入不经过这一步。

独立入口 `python -m translation_flow.opening_timing` 可生成另存的试听候选，不修改既有正式任务。候选需要在相应素材上人工听看，不能把规则测试通过当作整片同步验收。

## 10. 产物保留与清理

### 实时美颜播放器

重新打开 `启动翻译流.cmd`，点击 **首页 → 美颜 → 打开视频** 选任意本地视频；或打开 **成品 → 选中版本 → 实时美颜**。播放器独立打开，不入生产队列、不要求 Key。点击播放窗右上角“美颜”打开独立小工具栏，可分别移动/缩放视频窗与工具窗。关闭工具栏不停止播放、不丢强度；重新点“美颜”继续调节，关闭视频窗会收起工具栏。若浏览器拦截弹窗，会明确提示允许本地播放页弹窗后重试，不静默改成侧栏。

磨皮、美白、瘦脸、大眼滑块立即影响观看；“自然”“全部归零”和“启用美颜”支持快速调整，暂停时也能调节。正常只显示“实时生效”，真实美颜错误仍提示并播放原画。底部 − / 百分比 / + 只缩放视频画面（50%–200%，百分比按钮还原 100%），字幕与控件不跟着放大；视频还可通过独立窗口边框缩放或全屏观看，全屏保留播放控制。没有美颜成片导出，不额外生成整片中间文件。工具窗不承诺系统置顶；原有音轨/字幕支持范围不变。

常见 H.264 MP4 直接播放，MKV 通过本地 FFmpeg 边读边直封。MKV 跳转会落在邻近关键帧，进度和字幕使用实际落点而不是虚构精确跳转。浏览器无法解码 HEVC 时，播放器会检测并切换为 CPU H.264 观看流（最高 1080p）；准备期间短暂提示，成功后不保留技术介绍，不改源视频/音频、不写整片副本。无法解码的其他组合会显示原因，不自动改正式工作流。

只显示首选内嵌中文文本字幕，播放第一条音轨。HDR、复杂运动人脸、遮挡、多人镜头的稳定性及实际观看效果需要分别试用；不提供专业美颜 SDK 的完整效果集合。关闭播放窗会断开视频流，播放器自己的本地服务在无访问约 3 分钟后退出，不停止既有翻译或画面任务。

新机器首次显式运行项目 Python `-m beauty_player.setup` 下载固定版本的公开运行库/模型；播放时不下载、不外发媒体。开发排错入口为 `-m beauty_player.server --media <本地视频> --no-browser`。`tests.beauty_browser_smoke --media <中性短片> --output <新的证据目录> --tool-root <现有工具根>` 是需显式运行的隔离 Edge 集成测试；多份源码可复用既有工具，不重新下载。窗口验证使用本机 Node 22+ 自带 WebSocket，可用 `--node <node.exe>` 指定路径，无额外 npm 依赖；这个驱动只连接本次全新 Edge 配置的随机调试端口。正式播放器不开放调试端口，也不提供测试上传接口。

### 成品中心与人工修订

打开桌面入口，点击顶部“成品”。默认读取当前保存目录，可切换目录；列表只收录有正式技术完成报告且实际产物存在的任务。完整工作流不重复列其翻译子任务，版本下拉框可打开已保留的 MP4、MKV 或原画版本。目录中的历史散落视频不自动猜测成品身份。

1. **清理：** 直接点击视频成品卡播放按钮下方的“清理中间文件” → 检查精确文件清单和逻辑大小 → 已看过成片后确认永久删除。不必先选中卡片；按钮始终针对所点击的成品，取消不会删除，执行期间暂停成品卡操作。只处理已完成任务内输入/输出分段、纯视频轨及 job-local WAV；不递归删除目录、不追踪链接、不清模型或外部 ASR 临时目录。保留所有完整成片版本、源片、字幕、缓存和报告。文件清单或成片发生变化会要求重查；文件占用或删除失败立即停止，独立 `retention-cleanup.json` 记录已删部分。已删检查点不可恢复，任务中心不再提供该任务原地继续，成片仍可播放。硬链接及并发磁盘活动可能使实际释放量不同于逻辑字节数。
2. **校对：** 选成品 → 字幕校对。时间和日文只读、中文可编辑；日文缺失或时间不匹配时明确显示无匹配参考。点击行定位画面，内置播放器不支持该编码时不影响文字编辑。修改另存到 `.subtitle-edits/<修订目录>`，不改变自动原稿或正式缓存；全片源字幕按最终汇合报告的实际窗口换算到成片时间。
3. **修订成片：** “导出修订成片（MKV）”先保存修订 SRT，再复制原成片视频和全部音轨、替换中文字幕，另存新的 MKV 与技术报告；无需登录、Key 或重新调用模型。第一版只导出 MKV；多字幕轨/非中文软字幕轨不自动替换，避免静默丢轨。导出技术通过仍需人工观看，不改原任务的验收状态。
4. **通知：** 队列在任务终态请求 Windows 通知，关闭主窗口不影响后台通知。内容不含影片名或路径；系统勿扰可能隐藏通知。可通过进程环境变量 `TRANSLATION_FLOW_NOTIFICATIONS=0` 关闭通知；通知失败不阻断处理。正在运行的旧队列进程不会热加载新代码，不为升级通知而打断它。

默认保留：

- 正式 SRT、原画字幕版、纯视频轨和最终成片；
- 翻译与画面阶段报告；
- 完成分段与恢复现场；
- 小型日志和验收记录。

人工验收后可以生成“可清理对象清单”，区分媒体检查点与长期证据。删除前检查清单中的完整路径、类型和数量，确认不含源片、成片、工具或符号链接，再确认执行。
