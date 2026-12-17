# 交接提示词：给 dsh-pet-indesktop 桌宠接入「轻量化·超低延迟」实时语音聊天

> 你是接手会话。下面是用户全部需求、**软件架构师视角定稿的轻量化架构**、已核实事实、环境约束与工作纪律。
> 据此继续，不要重复已完成的调研。全程中文回复（代码/命令/路径/日志/API 字段保持原样）。
> **基线**：dsh-pet-voice main（v4.4.0 内容快照，根提交 `8198a20`），2026-12-16。
> **当前状态**：见文末 §十一「当前进度与接管指引」——唯一状态入口，每次改动后回写那里。

## 文档地图（分类）

| 类别 | 文档 | 用途 |
|---|---|---|
| 接管入口/需求/状态 | `HANDOFF-PROMPT.md`（本文件） | 全部需求、环境、纪律、当前进度（§十一） |
| 方向/行为定稿 | `ARCHITECTURE-DIRECTION.md` | 流水线 M1–M6、六大难题与解决方向、§6 行为定稿 |
| 文件级蓝图 | `IMPLEMENTATION-BLUEPRINT.md` | 新增文件/配置键/改动点 C1–C13/打包/9 阶段 |
| 工单/并行分工 | `WORK-PACKAGES.md` | WP1–WP8 + 接口契约 + 批次建议 |
| 外部组件安装 | `GPT-SOVITS-安装指引.md` | 用户自装 GPT-SoVITS v5 nvidia50 |
| 仓库工程纪律 | `AGENTS.md` + `docs/INDEX.md` | 变更纪律/三道门/三份证据/文档入场规则 |
| 设置变更门禁 | `docs/SETTINGS-CHANGE-GATES.md` | 新增配置键前必读 |

---

## 〇、架构总纲（用户以架构师视角定稿，最高优先级）

**核心命题：低延迟 ≠ 臃肿。** 参考项目 Amadeus 延迟低靠的是「抢跑编排」（轻量代码），不是它庞大的本体；
它体积大、启动慢、无法当打包应用——**只取它的延迟编排思路，绝不捆绑它的重本体**。

**桌宠必须保持轻量**：像正常软件一样轻量安装使用（安装包≈现桌宠大小），**重模型（ASR/TTS）不进桌宠进程/安装包**。
重推理做成**可插拔的云服务或外部本地组件**：

```
桌宠（轻量 PySide6 应用）
├─ 壳/角色/气泡/设置/热键        （现有，轻改）
├─ 性能判定 hwprobe（前置）       检 GPU/显存 → 定默认后端 + 推荐安装
├─ 语音编排器（新增·纯逻辑轻量）  麦→能量/推测端点→ASR→推测LLM→分句流式TTS→播放+气泡+打断
├─ ASR provider（本地优先·双本地引擎可切·云兜底）
│   ├─ 本地 Qwen3-ASR / faster-whisper（外部服务·优先·设置可切）
│   └─ 豆包云 ASR（流式 WS·兜底·零本地模型）
├─ TTS provider（删桌宠旧 TTS 换我们的·显卡充足优先本地）
│   ├─ 本地 GPT-SoVITS v5 nvidia50（外部服务·显卡充足优先·桌宠 HTTP 流式连它）
│   └─ 豆包云 TTS（流式·显卡不足默认/兜底·零本地模型）
└─ LLM：复用桌宠 ChatService（DeepSeek 云，已轻量）
```

- **优先级（用户定稿，勿写反）**：总原则**本地优先、云端兜底，两者都必须具备**。
  ASR 本地优先（Qwen3-ASR/faster-whisper 可切）+豆包云兜底；TTS **先性能判定**——显卡充足→本地 GPT-SoVITS v5 优先，不足→豆包云。
- **性能判定前置**：`hwprobe` 检 GPU/显存（nvidia-smi/WMI），NVIDIA 且显存≥6GB→推荐本地 GPT-SoVITS（50 系选 nvidia50 包），
  给安装链接+指引 `GPT-SOVITS-安装指引.md`；不足→默认豆包云。用户可手动覆盖。本机 RTX 5060 8GB→推荐 v5 nvidia50（10.6GB）。
- **GPT-SoVITS 版本（用户选定）**：**v5 nvidia50 专版** `GPT-SoVITS-v5-20261005nvidia50x0.7z`（50 系必须 nvidia50 包，普通包不支持 sm_120）；
  下载 HF `lj1995/GPT-SoVITS-windows-package` + 国内语雀网盘镜像；启动 `api_v2.py`（流式，默认 9880）。安装方式＝**给链接+文档指引用户自装**，不自动装。
- **进程边界**：桌宠进程只做采集/编排/播放/UI；ASR/TTS 推理在云端 API 或外部本地服务进程。
- **低延迟来源**（取 Amadeus 思路、写成桌宠里的轻量代码）：推测端点+推测转写+推测 LLM 抢跑、分句流式播放、
  能量端点、AEC/打断。云 ASR/TTS 本身流式低延迟；本地 GPT-SoVITS 外部服务用 CUDA Graphs。
- **GPT-SoVITS 是外部组件**：独立服务进程（参考 Amadeus `tts/gpt_sovits_sidecar.py` / `api_v2.py:9880`），
  桌宠只是 HTTP 流式客户端；模型/参考音频/参考文本/语言在设置页配，换模型不动桌宠。
- **删旧 TTS**：用我们的 TTS provider 抽象（豆包云/外部 GPT-SoVITS）取代桌宠旧 provider 系统；
  报时(voice_chime)/自言自语(self_talk)若依赖旧 TTS，一并路由到新抽象或按需停用，别删了报错。

## 一、用户的全部需求（逐条都要满足）

1. **目标桌宠**：`MerZlin/dsh-pet-indesktop` **v4.4.0**（蓝色大肥鱼，PySide6，MIT）。**已克隆**到
   `D:\Users\21903\Documents\dsh-pet-indesktop`，工作分支 `main`（基线 = v4.4.0 内容快照，根提交 `8198a20`，标签 `v4.4.0`）；
   线上仓库 **`void-HaoNan/dsh-pet-voice`**（公开，`origin`），上游 MerZlin 挂 `upstream`（快照基线，不带上游历史）。
   桌宠本身就是壳和角色——**不要新建「桌宠壳」、不要另选角色形态**（用户明确纠正过此误解）。桌宠组件清晰轻量，可大幅修改。
2. **实时语音聊天回复 + 超低交互延迟**：麦→ASR→LLM→TTS 实时对话，取 Amadeus 抢跑结构（思路，非代码）。
3. **气泡显示 AI 回复**（`pet/speech_bubble.py`）。
4. **支持中文**：Amadeus 设置只日/英是设置层限制，GPT-SoVITS 引擎本身支持中文等多语言；豆包云天然中文。
5. **设置面板直接替换**：语音模型、参考音频/参考文本、语言；以及 ASR/TTS 后端选择（豆包云/本地外部）。
6. **设置面板可扩展**：已核实能（见第四节）。
7. **轻量化**（架构师追加）：桌宠不捆重模型，正常轻量安装；TTS 可选豆包云或本地外部 GPT-SoVITS，达到同样低延迟效果。
8. **直播间弹幕是本期必做核心输入**（定稿，不是未来扩展）：**复制**参考项目 **`D:\大肥鱼直播控制台`** 的采集方案
   （bili/douyin 抓取）进桌宠，平台/房间号/cookie 在桌宠设置里配，桌宠自带采集、**不依赖运行中的中台**。
   输入仲裁按方向文档 §6 定稿：**麦克风绝对优先、麦打断弹幕、混合回复、相关性筛选+限流**。
   中台接口（hub 8897 WS `/ws`、`GET /context/live`、`data/events.jsonl`）与 `speech_arbiter` **只作参考**
   （事件形态/去重/相关性/租约模式），其「观众弹幕>麦克风」优先级**不采用**。弹幕文本跳过 ASR 直入 LLM。详见蓝图 §13。

## 二、两个项目（都已克隆，别重下）

| 项目 | 位置 | 版本/许可 | 角色 |
|---|---|---|---|
| **目标桌宠** dsh-pet-indesktop | `D:\Users\21903\Documents\dsh-pet-indesktop` | v4.4.0 / **MIT** | 改造对象，保持轻量 |
| **参考** Amadeus | `D:\Users\21903\Documents\Amadeus` | 0.18.0a1 / **AGPL-3.0** | 只取延迟编排思路，不捆本体 |

- **线上仓库**：`https://github.com/void-HaoNan/dsh-pet-voice`（公开，默认分支 `main`，v4.4.0 快照基线；推送目标为 `origin`）。
- **中台已有 GPT-SoVITS 推理便携版**（2026-12-16 核实）：`D:\大肥鱼直播控制台\third_party\gpt-sovits\` = **V4 整合版_250515**
  （圈圈AI吧 ooai8 重打包，宣称支持 50 系），只留推理的裁剪版（~9.9GB，env 含 torch CUDA），`api_v2.py`:9880；
  代码支持 v1/v2/v2Pro/v2ProPlus/v3/v4（**无 v5**）。当前配置 v2 鸣潮训练音色，但 `tts_infer.yaml` custom 权重路径指向已删除的旧目录
  （原样启动会回退 v2 官方基础权重）；9880 当前未运行。桌宠本地 TTS 计划仍是 v5 nvidia50（见安装指引）；是否复用此 v4 包属阶段 8 决策项。
- Amadeus 已装依赖（.venv，torch 2.7.0+cu128）+ 资产（Qwen3-ASR、GPT-SoVITS v3 权重等在 `Amadeus/assets/`）；
  大件备份 `D:\Users\21903\Documents\_amadeus_keep`。**做本地外部 GPT-SoVITS/ASR 服务时这些模型可复用，别重下。**
- **许可证红线**：桌宠 MIT、Amadeus AGPL。**参考机制思路重写进桌宠，不照搬 AGPL 代码**，桌宠保持 MIT。
- 豆包协议现成参照：用户 `D:\PYMSS-RVC\douyin-live\asr_doubao_stream.py`/`asr_stream.py`（豆包流式 ASR 实测可用，
  `wss://openspeech.bytedance.com/api/v3/sauc/bigmodel`，`X-Api-Key`+`X-Api-Resource-Id: volc.seedasr.sauc.duration`，
  音频 16k/16bit/mono 100ms 一包，`utterances[].definite` 断句，按时长计费没人说话要关会话）。桌宠已有 `pet/tts/doubao.py`。

## 三、目标桌宠的集成缝（已核实，优先走这些缝）

- **LLM**：`pet/chat/service.py` `ChatService`（QObject 信号 `started/delta/finished/error/stopped/activity`，
  QThread worker，`cancel_response()` 可取消，`OpenAICompatibleProvider.stream()` SSE）。转写文本直接喂它。
- **TTS provider**：`pet/tts/base.py` 声明式 provider（`id/label/fields`+`plan()/synth()`，`pet/tts/__init__.py` import 注册，
  设置页/缓存键/降级链自动跟上；现有 edge/doubao/mimo/sapi）。**架构守卫测试**
  `tests/test_architecture.py::test_tts_providers_keep_top_level_imports_light`：顶层禁 import Qt/重依赖（惰性到 synth）；
  密钥 `kind="secret"`+`secret_ref` 进钥匙串绝不进 config.json；不可用抛 `TtsUnavailable(code)`。
  **`synth()` 是整句合成到文件非流式——实时低延迟要另加流式播放路径。**
- **功能模块开关**：`pet/features.py`+`feature_activation.py`（可勾选，未启用不显示不运行）。语音做成可关断模块。
- **气泡/热键/右键**：`speech_bubble.py`、`hotkeys.py`、`context_menu.py`。
- **缺口**：全仓无麦克风/ASR/实时语音（仅 `voice/self_talk.py` 注释提过 ASR）。

## 四、设置面板可扩展（已核实，回答需求 6）

- `pet/modern_settings_dialog.py:1802` `_add_page(label, icon_name, page)`：侧边栏+QStackedWidget，
  现有页都这么加。**新增「语音对话」设置页**放：ASR/TTS 后端选择（豆包云/本地外部）、GPT-SoVITS 模型/参考音频/参考文本/语言、
  云 API 密钥、麦克风/打断开关。
- TTS provider `fields` 自动生成控件；新配置键在 `pet/config.py` 登记（defaults+normalize+reload 白名单）。
- 结论：**能加新设置项**（新设置页 / provider fields 两条路都通）。

## 五、要取走的低延迟编排（Amadeus 思路，已核实源码+实测；写成桌宠轻量代码）

核心：**把转写/LLM/TTS 从串行改成「与静音窗口重叠」的抢跑结构**——省掉就退回几百毫秒。

1. **两段式推测端点+推测转写（皇冠明珠）**：`Amadeus/asr/manager.py` `_SpeculativeTranscription`——
   短静音（`ASR_SPECULATIVE_END_MS`）就 `submit()` 后台转写已捕获音频；说话恢复 `invalidate()`；确定端点 `consume(timeout=8)` 复用。
   防御：最终音频比投机短则放弃；上次投机在跑不排队。命中日志 `[ASR-SPEC] hit … post-endpoint wait …ms`。
2. **推测 LLM 抢跑**：`set_speculative_text_callback`，投机文本有效时提前起 LLM。
3. **能量端点**：`ASR_ENERGY_END_MS`/`ASR_ENERGY_END_RMS` 毫秒级判停。
4. **分句流式 TTS+首句缓存+连续播放**：`tts/utterance_scheduler.py`、`first_sentence_audio_cache.py`、`speech_onset.py`、`playback.py`。
5. **AEC+全阶段打断**：`tts/aec_realtime.py`、`asr/barge_in_detector.py`、`asr/echo_guard.py`。
6. **预热+闲置卸载**（本地外部服务才需要）：`ASR_IDLE_UNLOAD_SECONDS`/`ASR_RAM_UNLOAD_SECONDS`。
7. **CUDA Graphs**（本地外部 GPT-SoVITS/Qwen3 服务侧）：热态推理极快。

**实测账**：ASR 热态 190-280ms、TTS 首包 ~1.5s、投机命中端点后等待 ≈0ms。
**云路径**：豆包流式 ASR/TTS 本身低延迟，抢跑编排照样适用；桌宠零本地模型即达低延迟。

## 六、中文 + 可替换模型/参考/语言（需求 4、5）

- 豆包云：天然中文，设置选音色即可。
- 本地外部 GPT-SoVITS：v2Pro/v2/v3 支持中/日/英；中文=换中文参考音频+参考文本+输出语言设中文（引擎支持，改参数不改引擎）。
  Amadeus 自带日语 Kurisu 参考；**用户已确认自备中文模型与中文参考音频**（2026-12-16，中文属配置项不是难题）。
  旧路径 `D:\Users\21903\Documents\GPT SoVITS-RCV 语音模型` 经 2026-12-16 核实已不存在；**同款中文训练权重在中台包内幸存**：
  `D:\大肥鱼直播控制台\third_party\gpt-sovits\voices\默认-鸣潮V2\`（v2 架构：鸣潮-e10.ckpt + 鸣潮_e10_s5220.pth + 参考音频.wav，
  参考文本「嘿嘿，俺可非常喜欢这个结局」，zh）。是否用这套音色进桌宠由用户定。
- 设置页可换：GPT/SoVITS 权重路径、参考音频、参考文本、语言、ASR/TTS 后端、云密钥。

## 七、环境约束（已核实）

- **GPU**：RTX 5060 **Laptop** 8GB（8151MiB，驱动 591.86），Blackwell **sm_120** → 本地外部服务必须 **cu128/torch≥2.7**。
  云路径无此约束。
- **Python**：系统 `python` 是 Store stub；用 `py -3.12`（3.12.10）或项目 .venv。
- **安装配方（代理卡死 torch cu128 R2 源）**：`uv sync --locked` 必重下 3.1G 且卡。可行：
  `uv export --extra <profile> --no-hashes --no-emit-project --format requirements-txt -o req.txt`
  → `uv pip install -r req.txt --extra-index-url https://download.pytorch.org/whl/cu128 --index-strategy unsafe-best-match`
  （torch 预装本地 wheel 则跳过）。跨盘 `UV_LINK_MODE=copy`。**桌宠本体依赖轻（PySide6 等），不需要 torch；torch 只在本地外部服务侧。**
- **代理**：FlClashX `HTTPS_PROXY=http://127.0.0.1:7890`；HF 走代理或 hf-mirror.com；
  npm `npm_config_registry=https://registry.npmmirror.com`+`ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/`。
- **模型缓存复用**：faster-whisper large-v3-turbo 在 `%LOCALAPPDATA%\AIVideoStudio\cache\models`（用 whisper 别重下）。
- **shell 坑**：默认 PowerShell——裸 curl 是别名用 `curl.exe`；Python 中文先设 `PYTHONUTF8=1`/`PYTHONIOENCODING=utf-8`；
  `python -c` 多语句写临时脚本；cmd 同行 `set K=` 后 `%K%` 不展开用完整路径。

## 八、用户工作纪律（必须遵守）

1. 全程中文回复与文档正文。
2. 先方案后动手：大改先列方案等确认再改文件；不在旧仓库渐进修补。
3. 逐项验证表+用户确认门禁：长链路拆表（方法/标准/状态），一次一项，**用户本人实测确认后才进下一项**（听/说/看只能用户判定）。
4. 验证后才报完成：逐项给证据（文件/版本/时间戳/真实运行），区分仓库态/构建产物/已安装实例；没验明说。
5. 版本号不带后缀（`v4.4.0` 不写 `v4.4.0（某版）`）。
6. 技术细节自主决定（给单一推荐+实测依据，别连发选择题）；产品层目标/不可逆删除范围要确认。
7. 长下载/构建实时报进度。
8. **文档先行、与改动同步**（2026-12-16 用户硬纪律）：做任何实际改动之前，先更新并分类好所有相关文档；改动后立即回写实测结果与状态（§十一）。
   文档与代码永远同步，目的是让其他 agent 无缝接管；新文档按 `docs/INDEX.md` 入场规则登记并互链。

## 九、分阶段计划（逐项用户验收，与蓝图 §11 同步，2026-12-16）

1. 桌宠轻量基线：.venv 装轻量依赖（PySide6 等，**不装 torch**）+ ruff/全量 pytest + `python -m pet` 跑起来当基线（**进行中**）。
2. 语音编排器骨架 + 麦克风采集 + 能量/推测端点 + **豆包云 ASR provider**（流式），headless 验低延迟转写（本地 provider 留缝）。
3. 接 ChatService（LLM 抢跑）+ **豆包云 TTS provider**（分句流式）+ waveOut 播放，实测对话延迟（云路径，零本地模型）。
4. 打断 barge-in：播放中插话→立即停转听。
5. 气泡显示回复 + 麦克风 UI/热键/菜单 + 干净状态机（**指示灯真实、一键即停**，避开 Amade「灯关还在听」坑）+ 功能模块门控。
6. 「语音对话」设置页 + hwprobe 性能判定：ASR/TTS 后端切换、中文、云密钥、模型/参考/语言可换。
7. **弹幕核心输入**（本期必做）：复制中台采集方案进桌宠 + InputArbiter（麦绝对优先/麦打断弹幕/混合回复/相关性筛选+限流）+ 气泡网关/出声仲裁。
8. **外部本地服务**（可选本地路径）：GPT-SoVITS v5 nvidia50 独立服务 + 桌宠 HTTP 流式客户端；本地 ASR（Qwen3/whisper）可切；设置页换模型/参考/语言生效。
9. 轻量打包 + 端到端用户亲测：说中文→低延迟回复→气泡显示→可打断→弹幕混合回复→设置切换生效；验证安装包轻量。

## 十、已知坑/教训

- Amadeus 麦克风 UX 差（两套入口混淆、指示灯与后端不同步、持续会话）——桌宠版重做干净交互，别照搬。
- Amadeus 首启慢（import~30s+模型~21s+预热~7s≈60s；ASR 首次冷加载~13s）——云路径无此问题；本地外部服务可做预热+提示。
- 桌宠 TTS provider 有架构守卫测试，新增 provider 守红线。
- **别把 Amadeus 本体/torch/模型捆进桌宠**——违背轻量化核心命题。

---

## 十一、当前进度与接管指引（唯一状态入口，每次改动后回写）

**2026-12-17 状态**：

- **仓库已建**：线上 `void-HaoNan/dsh-pet-voice`（公开）；本地 `main` = v4.4.0 快照根提交 `8198a20`（标签 `v4.4.0`）+ 交接文档 + 基线修复，当前 `c96c402`；
  `origin` = 新仓库，`upstream` = MerZlin。`.gitignore` 已补 `.venv/`。
- **阶段 1 完成（门禁全绿）**：`.venv`（Python 3.12.10）+ 61 包（清华镜像，**无 torch**，关键导入全过）；ruff 全绿；
  修复后全量 pytest **9061 passed / 18 skipped / 0 failed（27:33）**；桌宠目视验收通过（用户 2026-12-17 确认「没问题」）。
- **基线修复已合并**（`fix/baseline-repair` → main，证据见 `docs/PR-REPORT-BASELINE-REPAIR-2026-12-17.md`）：
  ① lunar-python==1.4.8（1.5.0 内嵌 2027 节假日数据，test_balance 2 例前提漂移）；
  ② PySide6 全平台 <6.12.1（6.12.1 元包重打包不再持有顶层模块，守卫映射失配；6.12.0 实测绿）；
  ③ `ChatMemory.load()` 时钟同源（墙钟 → 注入时钟，时间炸弹型缺陷，test_memory_recall 2 例）+ tick 测试时钟契约同步。
  基线 5 失败（5F/9056P/18S，30:39）全部归因并修复；族 ×4 满载复跑含 1 例 5ms 预算负载抖动已归因记录。
- **文档已同步**：弹幕本期必做 + 麦绝对优先已回写本文件与蓝图 §13；蓝图 §8 建立 C1–C13 冲突清单；阶段表统一为 9 阶段；
  文档先行纪律写入 §八与 AGENTS.md；5 份交接文档 + PR 报告已登记 docs/INDEX.md。
- **GPT-SoVITS 迁移升级 ✅ 闭环（2026-12-17）**：官方 v5-20261005nvidia50x0 在 `D:\GPT-SoVITS-v5`（字节数/文件数核对一致）；
  鸣潮 V2 音色 + 默认参数已迁入，custom 段 v2+CUDA+半精度（原配置备份 `tts_infer.yaml.orig`）；api_v2 运行于 9880，
  合成实测冷 73.3s（首次预热）/ 热 1.76s / 2.10s（整句非流式），**用户听感验收通过**；服务启动脚本 `start_api.bat`；
  **旧包 `D:\GPT-SoVITS-v4` 与 C 盘安装包已删（用户逐项确认，删除核实）**；
  **中台不动**（其 path.tts_dir 已失效需用户自行重指；官方包 Python 在 runtime\ 非 env\）。详见 GPT-SOVITS-安装指引.md §四。
- **桌宠产品代码改动**：基线修复批（memory.py 一行 + 测试时钟契约 + requirements 钉版）+ 阶段 2 新增包 `pet/voice_chat/`
  （mic/endpoint/asr，既有代码零改动）；详见各 PR 报告。

**接管顺序**：本文件（§八纪律 + 本节状态）→ `ARCHITECTURE-DIRECTION.md`（方向/行为定稿）→ `IMPLEMENTATION-BLUEPRINT.md`（文件级）→ `WORK-PACKAGES.md`（工单）。

**阶段 2 已合并 main（`cfefb42`）并推送**（证据见 `docs/PR-REPORT-VOICE-PHASE2-MIC-ASR-2026-12-17.md`）：
`pet/voice_chat/` 三模块（mic/endpoint/asr）测试先行 29 例红→绿；headless 真机验收 3 句终句 0 错误，
**端点后等待 78/91ms**、建连 220–270ms、60 帧/6s；全量 **9092P/0F/18S（29:01）**、ruff 全绿。
修复 waveIn 回调消息常量（本机实测 0x3C0，原 0x3C2 静默丢帧）+ WAVEFORMATEX _pack_=1。
key 在 keyring（ref `voice_chat/doubao_key`，明文不落盘）；aiohttp 显式声明 + collect-all（slim 三表无需改）。
用户以「继续」确认质量门，已快进合并（12 文件 +1197）；推送一度阻于网络（代理未运行 + 直连超时），Clash 开启后已补推。
本机默认麦 = NVIDIA Broadcast 虚拟麦（不交付音频），物理麦 = 设备 1 Newmine，设置页设备选择属阶段 6。
本地 TTS 外置服务已就绪（9880），阶段 8 直接接线。

**阶段 3 全链路已通 + 极致延迟优化完成**（分支 `feat/voice-phase3-outbound`；用户 2026-12-17 指令「先做极致的延迟优化」）：
首轮全链路 TTFA 1523–2586ms（3 轮鸣潮音色出声、人格一致）。瓶颈实测：本地 GPT-SoVITS 首块≈1.7s 占总时长 85%
（api_v2 整句缓冲非真增量）。切分粒度矩阵：长句 cut3 首块 1208ms / **cut5 标点级 669ms（−45%）** / cut4 半句 844ms /
短句 542ms / 首子句喂法 658ms。优化批：TTS cut5 + 子句级喂入（≥12字或句末发射）+ 预开 waveOut + 首句短提示；
云豆包 TTS 3.0 已接通（用户开通 3.0 + 给音色 ID `multi_female_sajiaoxuemei_v3_uranus_bigtts`）：
**3.0 是全新接口**——主机 `voice.cn-beijing.volces.com`、`POST /api/v3/text-to-speech/{voice_id}/streaming`、
仅需 X-Api-Key（无 Resource-Id）、扁平请求体（model_id=doubao-seed-tts-3.0 / output_format / voice_settings）、
响应 JSONL 事件 ready/audio(base64)/final/error。**实测首包 476–559ms**（本地 1.7s 的 1/3），总 ~730ms。
2.0 的 unidirectional SSE 对 3.0 音色返回 data=null（协议不通用）。云 provider 已切 3.0。

**本地极致优化（用户 2026-12-17「把本地的延迟优化到极致」）**：v5 包自带 CUDA Graphs+flash-attn（默认开）。
流式档位矩阵实测（v2 鸣潮权重）：**mode1(分段返回)首块 595ms 最优；mode2/3(块级因果流式)反而更慢**
（mode3/min16 首块 1500ms、min8 1116ms——非因果 v2 模型做 overlap 重算得不偿失）。故本地保持 streaming_mode=1+cut5。
方差（595/1208/2557ms）来自按桶首次 CUDA graph 捕获。优化批：启动预热（预捕获 graph 消冷_outlier）+ 首块更短（≥6字）。
本地 TTS 首块 ~500–670ms 已近 v2 权重合成地板；剩余 TTFA 大头在 LLM 首子句（远程首 token ~0.5–0.8s）。

**完全参考 Amadeus 处理方法（用户 2026-12-17 指令，Explore 调研落档）**：Amadeus 哲学＝不加速单个慢组件，
把每段用户还在说话/等待的窗口塞进下一组件的工作。按收益排序的可迁移杠杆：
① **onset 掐起音静音**（GPT-SoVITS 固定生成 ~0.79–1.01s 前奏静音，speech_onset.py -45dBFS/10ms帧+50ms preroll 剪掉）→ 感知提前 ~1s，零风险，最大杠杆；
② **端点参数 160ms 推测/450ms 确认**（我们现 300/700）→ 省 0.25–0.45s 尾等；
③ **投机 LLM pending 轮**（短静音投机转写完成即发 LLM、扣住不出声、端点全等放行/不等取消重发，speculative_turn.py）→ 把 LLM 首 token 1.2s 挪进说话尾巴，唯一动 LLM 主项的招；
④ **首句 11 字早切 + 逐字符流式分句**（FIRST_SENTENCE_EARLY_CUT_CHARS=11，弱标点<5字不算边界）；
⑤ **首句音频内容寻址缓存**（键含文本+音色+参数+修订号，≤1.5s，first_sentence_audio_cache.py）→ 高频开场 0ms；
⑥ **口语化 prompt 包 + 承接式开头**（先说话后标签、数句为限、无收尾追问、语言锁放末端）；
⑦ 打断编排（先断 LLM 再断 TTS、每步独立容错）+ 检索硬预算（记忆150ms/角色500ms 超时即空）。
Amadeus 本机 deepseek-flash 档实际生效的是①②④⑤⑥（投机 LLM 抢跑被 provider_not_hybrid 门拦掉，hybrid 档才开）。
搬不动：CUDA Graph sidecar/Work 执行域/turn_admission 重壳（与我们无关）。

**阶段 3 凭据状态**：
- **LLM ✅**：用户 2026-12-17 补新 DeepSeek key，实测 /v1/models 通过（models: deepseek-flash / deepseek-v4-pro），
  已存 keyring `voice_chat/llm_key`（persisted=True）；端点 https://api.deepseek.com/v1，**选 deepseek-flash**（首 token 快）。
  此前三把存量 key 全 401 失效（keyring openai-main / AstrBot cmd_config / SiliconFlow）。
- **TTS**：用户确认 key 通用（TTS+STT，STT 流式+文件）。资源号×音色 6 组合矩阵实测**全部 45000030 not granted**
  （seed-tts-2.0 / volc.seedtts.default / volc.service.tts.default × uranus/moon 音色）——key 通用但**资源按账号单独开通**，
  该账号服务端未开通任何语音合成资源。**需用户在火山控制台开通语音合成（或告知控制台里已开通的确切资源名）**；
  开通后用现有 ASR key 重试即可（协议已核：pet/tts/doubao.py SSE unidirectional，PCM 可直供 waveOut）。
  **替代出声路径已就绪**：本地 GPT-SoVITS v5（9880，鸣潮音色，听感已验收）可作阶段 3 验证出声，云 TTS 待授权后接。

**当前：阶段 3 收口完成（2026-12-17 08:30，门禁全绿 → 合并 main → 推送）**：
- 验证链 `VERIFICATION-CHAIN-VOICE.md` 项 1–9 全部实测过 + 用户逐项确认；项 10 打断如实标「未实现（阶段 4）」。
- 三道本地门全绿（HEAD `cfffda8` + 本次文档回写）：ruff All checks passed；
  全量 **9129P/16S/0F（17:39，offscreen + 干净 APPDATA）**；时序族 `test_voice_chat_*` 6 文件三路并行满载 ×3 **60P×3 全绿**。
- 干净门禁须隔离用户数据目录：当日 06:53 实机验收安装的角色包 `active.json` 会使 2 个读真实状态的基线测试
  （animation_prewarm_phase2 / click_talk_dialog）前提失效——归因与处置见 PR 报告 §六，非语音回归。
  门禁进程用 `Start-Process` 脱离会话进程树启动（会话迁移会杀后台子进程，已两次中断门禁）。
- 合并方式：main 快进到 feature 尖端（含文档回写提交），推送 main + feature 两分支。
- **下一步待用户拍板**：阶段 4 打断（barge-in，方案已列：播放中开麦 + 能量/VAD 监测 + 打断编排
  ①断 LLM 流 ②generation++ 作废排队句 ③TTS 取消 ④player.reset 截断 waveOut ⑤立即重臂 ASR；
  防自激：播放期阈值抬高 + 尾 guard + 迟滞；目标「插话→静音」<300ms）或阶段 5 桌宠 UI 接入（气泡/热键/菜单/设置页）。

**当前：阶段 4 打断 barge-in 进行中（2026-12-17 用户「开始」确认；分支 `feat/voice-phase4-barge-in`）**：
- 设计定稿已回写 BLUEPRINT §3.8（能量阈一期：barge_in.py 检测器 + service 打断编排 + 播放期端点门控 +
  端点 reset(speaking) + 僵尸回调 gen 守卫）；WP8 分期注记（真 AEC/VAP 属二期）；验证表项 10 转「进行中」。
- 纪律：测试先行（检测器状态机/编排/pump 门控红→绿）→ 实机验证（插话→静音 <300ms + 转听 + 附和不触发 + 防自激）
  → 三道门 → PR 报告 → 合并推送。参数注入（factor=3.0/trigger=200ms/guard=300ms），config 键属阶段 6。
- 实机已收口（用户两轮确认「正常」「没问题」）：4 次打断 onset→静音 94–111ms（泵口径）/编排 3.8–11ms，
  12 回合零自激（回声 RMS 94–542 < 阈 900），异步重臂修正吞字首缺陷；验证链 10/10。
  PR 报告 `docs/PR-REPORT-VOICE-PHASE4-BARGE-IN-2026-12-17.md` 已登记 INDEX。
- **三道门全绿收口**：ruff All checks passed；全量 **9149P/16S/0F（19:18，offscreen+干净 APPDATA）**；
  时序族 7 文件 ×3 并行满载 **80P×3**。合并 main + 推送完成。

**门禁批量制（用户 2026-12-17 指令，已回写 AGENTS.md CI 纪律）**：门禁按合并批跑，不按小功能跑。
阶段 4 这轮全量已在跑（跑完合并阶段 4）；**其后阶段 5（UI 接入）/阶段 6（设置页）等连续开发为一批**，
批内每功能只做聚焦红→绿 + 相关族复跑，批末跑一次总门禁再合并推送。

**当前：阶段 5+6 批次（集群并行，用户 2026-12-17「大量子代理并行」指令；分支 `feat/voice-phase5-6-ui-settings`）**：
设计以 BLUEPRINT §4.5/§5/§6/§7/§8 定稿为准。四个互斥文件集工作包并行 + 主代理集成：
- **WP-A hwprobe**：新增 `pet/voice_chat/hwprobe.py` + `tests/test_voice_chat_hwprobe.py`（§4.5：nvidia-smi→WMI 兜底，
  local_recommended/nvidia50 判据；纯逻辑+subprocess 边界 mock）。
- **WP-B 配置键**：`pet/config.py` 三处登记+归一（§5.1 键表）+ `tests/test_config_schema.py` 双快照同步 +
  `docs/SETTINGS-CHANGE-GATES.md` 12 字段准入表（先读该文档）。
- **WP-C 设置页模块**：新增 `pet/voice_chat/settings_page.py` + 聚焦测试（§5.2：仿 voice/chime_settings.py，
  settings_widgets 控件；**不碰 modern_settings_dialog.py**——接线归集成）。
- **WP-D 门控/热键/菜单**：`pet/features.py`（voice_chat FeatureSpec，不动 MIGRATION_BASELINE）+ `pet/hotkeys.py` +
  `pet/context_menus/registry.py` + `pet/menu_templates/modern-default-v1.json` + `pet/sprite_menu_facade.py` +
  `tests/test_feature_modules_gating.py` voice_chat 三例（§7）。
- **集成（主代理）**：`pet/app.py` AppShell 构建/同步/退出/外部配置挂钩（防死开关）+ 气泡网关（§3.7）+
  `modern_settings_dialog.py` 接线（行数预算校准 test_architecture.py:310）+ service 气泡缝 + 端到端。
- 并行纪律：文件集互斥（越界即停并报告）；**子代理不 git commit/切分支**（主代理集中提交）；
  只跑聚焦测试（QT_QPA_PLATFORM=offscreen）+ 本文件 ruff；测试先行红→绿；中文注释/文档随代码。
- 批末：一次总门禁（offscreen+干净 APPDATA+脱离会话树）→ 用户实机验收（气泡/热键/菜单/设置改配）→ PR 报告 → 合并推送。
- **进展（09:30）**：A–G 七子代理全部交付 + 主代理 factory/气泡缝/三处守卫同步完成；聚焦大复跑 525+44 例绿、
  ruff 全绿；截图证据 3 张 + 两态探针 PROBE OK；验收报告 `docs/ACCEPTANCE-VOICE-PHASE5-6-2026-12-17.md`
  （我验收→用户复验对照表）+ PR 报告已登记 INDEX。批末总门禁 09:26 启动（.scratch/stage56/pytest-full.log）。
  用户授权完全自动化（09:00 指令）：我先行验收贴证据，用户回来逐项复验（实机 GUI 出声/气泡/热键留用户）。
- **批收口（10:06）**：首轮全量 9237P/2F（新密钥行 label「豆包云密钥」抢「密钥→api_key」首命中）→
  label 改「豆包 API Key」+ 别名「豆包密钥」专指，守卫契约未改；族复跑另抓出 QCoreApplication/QApplication
  夹具崩溃（族隔离运行才暴露）已修。**终轮全量 9241P/16S/0F（18:23）**+ 族 ×3=159P×3 两轮 + ruff 全绿
  → 合并 main + 推送。剩余：用户本人实机复验（验收报告 §二）；阶段 7 弹幕采集源+真实直播间；阶段 9 打包。

**当前：侧边栏独立域批次 + 瘦身规划（2026-12-17 10:35 用户指令）**：
- 用户痛点：功能页开一次 + 语音域翻找一次太繁琐 → **语音对话独立侧边栏域**（一步直达，未来新模块范式），
  设计定稿 BLUEPRINT §5.2 改版；实现代理施工中（settings_voice_chat_domain.py 独立模块 + NAV + 装配迁移 + 门控测试同步）。
- 其后：**全宠瘦身**（只保留核心功能）——调研已出（功能模块 65,118 行/45.6%；三路径对比），
  三决定待用户拍板（聊天面板留否/岛+音乐删否/删除路径），未动刀。
- **插入批次：TTS 服务生命周期+状态显示**（用户 10:50 指令「GPT服务随桌宠启停，状态清晰显示」）：
  设计 BLUEPRINT §3.85；集群 H 服务管理器 / I 配置键 / J 设置状态行，主代理 AppShell 接线。
  契约：状态文件 voice-tts-service.json（主进程唯一写者）；用户自启服务绝不接管绝不杀。
- 气泡同步修复（fix/voice-bubble-sync `01812f3`）门禁跑中，绿后先合并。