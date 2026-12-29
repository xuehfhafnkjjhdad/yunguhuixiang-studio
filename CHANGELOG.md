# 变更日志

版本号规则：`主版本.次版本.修订号`。主版本 = 架构切换，次版本 = 新增能力，修订号 = 修复与整理。

## 0.4.1 — 2026-12-29

- 音色替换（方案 B，用户拍板）：「阿澈（主播）」与「旁白」由 Windows SAPI 占位音切换为天华本人 15 秒真人样本 `voice_sample_15s.wav`；「小谷」保留 `voice_06.wav` 占位音，便于双人对谈暂时分声，后续用 Qwen3-TTS 造新音色后只需改 manifest 对应角色的 `file`，台本不动。
  - 同步四层，避免只改清单不生效：`voices/manifest.json`（阿澈/旁白 `status=ready`、来源与授权改本人）、`longform/characters.json`（两条 `ref → e:voice_sample_15s.wav`）、`outputs/presets/{阿澈,旁白}/prompt.wav`（覆盖为真人样本）、`examples/` 参考音频目录。
  - 备份不删除：`voice_01.wav` 从 `voices/` 与 `examples/` 移入各自 `_placeholder_archive/`；改前的 manifest、characters.json、两份 preset prompt.wav 存于 `voices/_placeholder_archive/backup_before_swap/`（附回滚说明 README.txt）。
  - 真实验证：`setup_voices --check` 4 条通过；契约解析无错误；3 句短台本真实渲染成功（14.81s / 22050Hz / 3 句 SRT 对齐 / missing=0），longform 分组绑定为阿澈 `e:voice_sample_15s.wav`、小谷 `e:voice_06.wav`、旁白 `e:voice_sample_15s.wav`，确认 48kHz 样本可被 IndexTTS2 正常加载且两角色分声。产物 `输出成品/experiments/音色替换_方案B验证/`，不污染正式期。
  - 回归基线仍是占位音版 `v1_indextts2_mp3`；正式音色全部就位后跑 `--regression --label v2_天华 --set-baseline` 重建。

## 0.4.0 — 2026-12-29

- [改造 8/8] Qwen3-TTS 作为音色设计/预听第二引擎接入统一适配接口（ADR D1/D2/D5/D6）：
  - 新增 `pipeline/tts_adapter.py`：统一引擎接口 —— `list_engines / get_engine / all_status / preview_line / render_episode`。注册两个引擎：`indextts2`（能力 `render_longform` + `preview_line`，长篇渲染原样透传 `run.run`，单句预听走同一套 JSON 契约薄适配 → 单句台本 → 渲染 → 导出 wav）；`qwen3`（能力 `voice_design` + `preview_line`，第一版不参与长篇渲染，调用 `render_episode` 抛 `UnsupportedCapability`）。统一异常：`TTSError` / `UnsupportedCapability` / `EngineUnavailable` / `InvalidRequest`；统一预听结果结构 `voice-preview/v1`（`preview.wav` + `meta.json` 落 `输出成品/experiments/voice_previews/<时间>_<引擎>_<标签>/`，含时长/采样率/耗时/seed/峰值显存/sha256）。
  - 第二引擎运行环境 `D:\ai-tts\qwen3tts\`：独立 venv（Python 3.11 + qwen-tts 0.0.2 + transformers 4.57.3 + accelerate 1.12.0；torch/torchaudio/librosa/soundfile/onnxruntime 经 `.pth` 复用主 venv，不重复装 CUDA 轮子，主 venv transformers 4.52.1 不动）；模型 `Qwen3-TTS-12Hz-1.7B-VoiceDesign`（ModelScope，约 4.5GB）；`qwen3_worker.py` 一次性子进程：显存预检（可用 <4.5GB 直接报错）→ 加载 → `generate_voice_design` → 写 wav → 打印 `@@QWEN3_RESULT@@` JSON → 退出释放显存。
  - 显存错峰：qwen3 预听前先 POST IndexTTS2 `/api/v1/model/unload`；IndexTTS2 渲染/预听结束沿用「用完即关」；实测 Qwen3 峰值显存约 4.0GB，退出后显存回落基线，IndexTTS2 下次调用自动懒加载。
  - 音色固化 `--save-as 音色名`（`promote_voice`）：wav 复制进 `voices/<名>.wav` 与 `examples/<名>.wav`（longform `e:` 引用），`voices/manifest.json` 追加 `status=candidate` 条目（记录原始 `design` 描述 / `sample_text` / `voice_design_model` / `preview_meta` / Apache-2.0 授权 / 授权与溯源），重名/非法名/文件冲突直接拒绝；之后 `python -m pipeline.setup_voices` 同步为 TTS 预设与人物库；`--voice <已固化名>` 可读回 `design` 复用描述。
  - `config.json` / `config.py` 新增 `preview_dir` 与 `qwen3tts`（python / worker / model_dir / device / dtype / attn / timeout_sec）。
  - MCP 仍为 4 个工具：`engine_status` 增列 `engines`（两引擎就绪状态与能力）与 `preview_dir`；`synthesize_podcast` 新增预听模式参数 `preview_text / engine / voice / voice_design`（后台任务 `kind=preview`，结果在 `result.preview`，失败分类新增 `engine_unavailable / invalid_request / preview_failed`，`action=retry` 按原引擎/音色/描述重试）。
  - 修复 `pipeline/tasks.py` 孤儿任务收敛误伤：新进程首次查任务时会把「本进程刚提交、仍在后台跑」的 running 任务误判为 `process_interrupted`；现任务记录带进程 `owner` 标识，只收敛非本进程创建的 running 记录。
  - 文档 `docs/tts_adapter.md`（接口、CLI、落盘、显存编排、独立环境、音色固化流程与不在本期范围）。
  - 验收：离线 43 项断言全过（含假 worker 的预听/失败/重试/固化/重名拒绝/MCP 集成）；真实 Qwen3 预听两次成功（女声设计 6.06s@24kHz，总耗时 29.8s，加载 3.54s / 合成 15.98s / 峰值显存 4.02GB；MCP 提交的男声设计 3.04s@24kHz，总耗时 27.0s，峰值 3.96GB）；真实 IndexTTS2 预听同一句成功（6.5s@22050Hz，38.3s 含懒加载，结束后自动下卡显存回落）；`run --script-json --dry-run` 主线提交正常。

## 0.3.0 — 2026-12-29

- [改造 7/8] 回归基线与客观质检扩展（ADR F1~F4）：
  - 新增 `pipeline/qa.py`（`qa-report/v1`）：三项核心客观指标 + 导出完整性 —— ①漏读率（faster-whisper 回听逐行比对，0 行正常 / ≤15% 警告 / >15% 不合格）；②时长偏差（有基线对比基线 ±10% 正常、±25% 警告；无基线用「可读字数÷4.0 + 0.45s×行数」估算，±25%/±45%）；③静音异常（20ms 帧 RMS < -45 dBFS 为静音，片头≥2s、片尾≥3s、内部单段≥2.5s、占比>40% 警告，内部≥5s 或占比>60% 不合格）；④导出完整性（音频可解码/非空/声道采样率、SRT 条数与台本对齐）。
  - `run.py --verify` 改走 `qa.evaluate()`：生成完整客观报告并随 `result["verify"]` 与产物 `report.json` 落盘；保留旧字段 `ok/duration/lines_total/lines_ok/lines_weak/missing` 兼容；ASR 离线时仅跳过漏读率（标记 `skipped` 并附原因）不阻断出片，总评最多 warn。
  - 固定回归样例 `experiments/baseline/regression_script.json`（10 句 / 2 角色阿澈+小谷 / 默认语速与情绪），新增 `--regression [--label 批次名] [--set-baseline]` 一键回归：真实渲染 → 客观质检 → 落盘 `<输出成品>/experiments/baseline/<批次>/`（mp3+srt+report.json+regression_report.json/.md），不写正式期 `episodes/`。
  - 基线存档 `experiments/baseline/baseline.json`（`baseline/v1`）：台本 sha256、参数、TTS 引擎状态快照、角色→音色/参考音频来源、参考时长、指标摘要、`human_score` 人工盲听待填；首次运行自动建档，之后默认只对比不改基线，`--set-baseline` 手动更新（旧基线备份 `baseline_prev.json`，摘要进 `history`）；台本哈希变化时忽略旧基线防误比。
  - `workspace.save_artifacts(..., workspace_dir=None)` 支持 regress 场景临时覆盖落盘目录；`run.run()` 新增 `workspace_dir` / `verify_baseline` 参数；`docs/qa_objective.md` 与 `experiments/baseline/README.md` 补充指标定义、阈值与换引擎流程。
  - 实测基线 `v1_indextts2_mp3`（阿澈/小谷占位音，mp3）：漏读率 0.0%（0/10）、实测时长 70.61s（对估算 +6.6%）、最长内部静音 0.66s、静音占比 11.3%、导出完整，总评 OK。

## 0.2.0 — 2026-12-29

- [改造 6/8] JSON 台本契约 v1 + 薄适配层 + `--review` 审阅开关（ADR A5/A6/A7/A8）：
  - 新增 `pipeline/schema.py`：台本 JSON 契约（title / topic / characters / lines[emotion,speed]）校验前置，台词 ≤110 字、角色 1~12 字、speed 0.7~1.5；角色音色按 `voices/manifest.json` 解析并映射成 longform 可解析的 `e:xxx.wav` / `p:xxx.wav` 引用；错误一次列全，告警不阻断。
  - 薄适配层 `to_longform_groups()`：按 `(角色, 生效情绪)` 分组，直接产出 `/lf/import/commit` 的 `groups`（组 `params.ref` 绑音色、`emo_mode=3 + emo_text` 走情感文本模式、段级 `i` 保序）；`speed` 用句间停顿近似 `pause = 200ms ÷ speed`（80~600ms），结果 `contract.notes` 明确注明非引擎级变速；不改 longform 内部导入逻辑。
  - `pipeline/run.py`：新增 `script_json` / `review` 参数与 CLI `--script-json` / `--review`；`--review` 生成 Markdown 审阅稿到 `pipeline/data/reviews/` 并用系统默认程序打开，回车确认才提交出片、输入 n 取消、非交互 stdin 视为未通过；结果附带 `contract`（角色映射/notes/warnings）与 `review`（路径/是否通过）；旧 `--script-file` 与主题方向路径保持不变。
  - `pipeline/mcp_server.py`：`synthesize_podcast` 新增 `script_json`（JSON 字符串或对象，校验不过即时返回 `rejected` 不建任务）；任务 `params` 落盘规范化台本，`get_synthesis_task(action="retry")` 重试仍走 JSON 路径；工具总数保持 4 个。
  - 新增契约文档 `docs/script_contract.md` 与示例台本 `examples/script_contract_sample.json`（10 句 / 3 角色 / 2 条例外情绪 / 2 条例外语速）。

## 0.1.0 — 2026-12-29

架构基线：WorkBuddy 当大脑、本地纯语音层；六轮 `grilling` 决策收口，详见 `D:\ai-tts\空谷回响\架构决策记录.md`。

- [改造 1/8] 产物目录分治：`输出成品/` 下只保留 `episodes/`（正式期，按 `EP001_标题` 编号）与 `experiments/`（回归/盲听/调试）；归档 2 期正式成片与 30 个调试残留；`config.workspace_dir` 指向 `episodes/`；`pipeline/workspace.py` 改为自动递增 `EPxxx` 编号并在 `report.json` 记录 `episode` 字段。
- [改造 2/8] 音色清单化：新增 `voices/manifest.json`（音色名/参考音频/角色映射/情绪标签/来源与授权）与 `voices/` 音频目录；`pipeline/setup_voices.py` 改为读清单的幂等同步脚本，支持 `--check` 离线校验；清单含 4 条音色，其中「天华」为本人 15 秒真人样本，其余 3 条为 SAPI 占位音。
- [改造 3/8] 配置层收敛：`pipeline/config.py` 与 `config.json` 移除 `llm_channel`、`cloud_*`、`local_model_*`、`search_*`、`auto_route` 等文本模型与检索密钥字段，只留工作目录、音色清单、TTS/ASR 地址、默认角色；主链路不依赖任何 API Key。
- [改造 4/8] MCP 瘦身：默认只暴露 4 个语音工具（`engine_status` / `synthesize_podcast` / `get_synthesis_task` / `list_artifacts`）；原 3 个大脑工具移至 `pipeline/mcp_offline_tools.py`，仅 `PODCAST_MCP_OFFLINE=1` 时加载；`engine_status` 改为报告版本、TTS/ASR 在线状态与音色清单。
- [改造 5/8] 任务记录落盘：新增 `pipeline/tasks.py`（`data/tasks.jsonl` 快照式记录，支持 `PODCAST_TASKS_PATH` 覆盖）；进程重启后遗留 running 自动收敛为 `failed(process_interrupted)`；失败原因分类（tts_offline / vram_overflow / invalid_script / render_timeout_or_unknown）；`get_synthesis_task` 支持 `action=list/retry/cancel`，仍保持 4 个工具。
