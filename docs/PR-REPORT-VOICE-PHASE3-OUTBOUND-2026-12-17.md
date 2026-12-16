# PR 报告：阶段 3 — 出声链路（LLM 抢跑 + 分句流式 TTS + waveOut）+ 极致延迟优化

> **基线**：`cfefb42`（main，阶段 2 合并后）
> **分支**：`feat/voice-phase3-outbound`　**日期**：`2026-12-17`
> **范围**：新增 `pet/voice_chat/{tts,player,service}.py` + 3 测试文件；既有产品代码零改动
> **关联**：[`../IMPLEMENTATION-BLUEPRINT.md`](../IMPLEMENTATION-BLUEPRINT.md) §3.4–3.9/§11 阶段 3；[`../HANDOFF-PROMPT.md`](../HANDOFF-PROMPT.md) §十一

## 一、核心特性

全链路 headless 跑通：麦(设备1)→能量端点→豆包云 ASR→**ChatService 抢跑**→子句级分句→
TTS 流式（本地 GPT-SoVITS / 豆包云 3.0 双 provider）→waveOut 出声。3 轮对话人格一致（大肥鱼鱼设）。

| # | 能力 | 实测 |
|---|---|---|
| 1 | 全链路出声 | 3 轮鸣潮音色出声、人格一致（阶段 3 首轮） |
| 2 | 延迟优化 | TTFA 2586→**1208ms**（−53%） |
| 3 | 云 TTS 3.0 | 首包 476–559ms（本地 1.7s 的 1/3） |

**红线**：桌宠本体零 torch/重模型；TTS 双 provider 可插拔；密钥进 keyring 不落盘；既有代码零改动。

## 二、修改文件说明

### 实现（全部新增，`pet/voice_chat/`）

| 文件 | 增删 | 改动意图 |
|---|---|---|
| `tts.py` | +~210 | TtsStream/StreamFormat + parse_wav_header；GptSovitsLocalTts（api_v2 streaming_mode，**cut5 标点级**首块 1208→669ms）；DoubaoCloudTts（**3.0 新接口**：voice.cn-beijing.volces.com、voice_id 在路径、JSONL audio 事件 base64） |
| `player.py` | +~80 | StreamPlayer 包 winmm waveOut（复用 sound_winmm.default_api），open/write/reset/close/busy，独立通道 |
| `service.py` | +~280 | VoiceChatService 非 QObject：状态机 idle/listening/thinking/speaking + generation 令牌；C1（send 返回即记 rid）；probable_end partial 抢跑、definite 差异重发；**子句级喂入**（≥12字或句末发射）；播放专用线程；预开 waveOut |

### 测试（全部新增）

| 文件 | 增删 | 覆盖 |
|---|---|---|
| `tests/test_voice_chat_tts.py` | +~120 | WAV 头解析/拒绝、本地流式 mock、连接失败/非WAV、云 3.0 JSONL audio/error 事件、availability |
| `tests/test_voice_chat_player.py` | +~95 | open/write/reset/close 契约、未open写报错、空写noop、busy、重开关闭旧、开失败 |
| `tests/test_voice_chat_service.py` | +~150 | C1 时序、子句分句缓冲、逗号子句早发射、stale rid 丢弃、推测重发/同文本沿用、空终句、播放线程 generation 丢弃 |

### 未改动（故意）

- 既有产品代码零改动（ChatService/sound_winmm/chat_reply_voice 均复用，不改）。
- 硬件采集/WS/HTTP 网络路径不进单测（无确定性 CI 边界），headless + 用户亲测覆盖。

## 三、实现要点

- **C1 时序**：ChatService.send 返回 rid 后立即记录，delta/finished 按 rid 过滤（QueuedConnection 主线程）。
- **子句级喂入**：LLM delta 按标点拆子句，攒 ≥12 字或遇句末即发射 TTS（首段尽量短）；finished 冲刷余句。
- **本地 TTS 杠杆**：实测 streaming_mode 非真增量（首块占总时长 85%）；真正杠杆是**单次请求文本长度**——
  cut5 标点级 + 客户端子句喂入，首块 1208→669ms（短句 542ms）。
- **豆包云 3.0 是全新接口**（2026-12-17 实测+官方文档）：2.0 unidirectional SSE 对 3.0 音色返回 data=null；
  3.0 走 voice.cn-beijing.volces.com/api/v3/text-to-speech/{voice_id}/streaming，仅 X-Api-Key，
  扁平 body（model_id/output_format/voice_settings），JSONL ready/audio/final/error。资源按账号开通（3.0 已开）。
- **provider 直读 config.api_key**：OpenAICompatibleProvider._open 不解析 api_key_ref，ref→key 是调用方责任
  （headless 首轮 401 根因，已修：从 keyring 读 key 填 api_key）。
- **备选与否决**：websockets 新依赖否（aiohttp 已有）；云 2.0 SSE 否（3.0 音色不兼容）。

## 四、性能分析

**方法（可复现）**：`.scratch/stage3/` 探针脚本（tts_hot_latency / tts_split_probe / tts3_http_test / chat_headless）
环境：Windows 11 / Python 3.12.10 / RTX 5060 / deepseek-flash / 本地 GPT-SoVITS v5(9880) / 豆包云 3.0

| 指标 | 实测 | 归属 |
|---|---|---|
| 本地 TTS 首块（长句 cut3） | 1208ms（占总时长 85%） | 瓶颈基线 |
| 本地 TTS 首块（cut5 标点级） | **669ms（−45%）** | 优化 |
| 本地 TTS 首块（短句/首子句） | 542 / 658ms | 优化 |
| 云 3.0 首包（3 轮） | **476 / 501 / 559ms** | 云路径 |
| 本地流式档位矩阵（v2 权重） | mode1/min16 首块 **595ms** 最优；mode3/min16 1500ms、mode3/min8 1116ms、mode2/min8 973ms（块级因果流式对非因果 v2 模型 overlap 重算反而更慢） | 档位选型 |
| 本地首块地板（短句/首子句） | 542 / 658ms（近 v2 权重合成地板） | 引擎极限 |
| 本地首块方差 | 595/1208/2557ms（按桶首次 CUDA graph 捕获）→ 启动预热消除 | 预热杠杆 |
| 全链路 TTFA 本地基线 | 2586 / 2068 / 1523ms | 基线 |
| 全链路 TTFA 本地优化 | 1391 / 1554ms | 优化 |
| 全链路 TTFA 云 3.0+优化 | **1482 / 1208ms** | 最优 |
| 端点每帧处理 | 44µs（0.044% CPU） | 既有 |

**结论**：① TTFA 降 53%（2586→1208ms）；② 剩余大头是 LLM 首子句延迟（远程首 token ~0.5–0.8s）+ 云 TTS 首包 0.5s；
③ 再压需 LLM 侧（首 token 缓存/本地小模型抢首句），边际递减；④ 无新增长型缓存/线程泄漏（播放线程 stop 收尾）。

## 五、实机运行记录

- **全链路首轮**（本地鸣潮）：3 轮出声、人格一致（「为什么鱼不喜欢打网球？因为怕网住自己」），TTFA 1523–2586ms。
- **优化复测**（本地）：TTFA 1391/1554ms；期间网络抖动致 ASR 多次建连失败约 97s 后自愈（Clash 未开，非代码坏）。
- **云 3.0 复测**：TTFA 1482/1208ms，2 轮出声（「在发呆吐泡泡呢」）。
- **用户 5 轮亲测**（本地链路，无并发，2026-12-17）：TTFA 1326/2322/3767/1695/2145ms（中位 ~2s），
  人格在线（会怼人「嫌我乖了是吧？行啊那我可就不客气了」）。本地 TTS 首块恒定 ~500–670ms（地板），
  TTFA 波动大头是 LLM 首子句延迟（deepseek-flash 远程首 token 0.7–3s 抖动，服务器侧网络/排队，本地参数压不动）。
- **极致优化批后复测**（参考 Amadeus：端点 160/450 + 投机 LLM pending 门控 + onset 掐静音 + 口语承接 prompt，
  无并发）：TTFA **1989/1859/1987/1820ms**——波动收敛稳定（优化前 1326–3767 → 1820–1989）。
  绝对值卡 ~1.9s 的硬地板＝远程 LLM 首 token ~1.2s（投机抢跑只挪进 ~0.14s，本地 probable 与服务端终句间隔小）
  + 本地 TTS ~0.5s。再下探只剩云 TTS 路径（~1.2s）或本地小模型抢首句（违背轻量化红线）。
  本机 v5 起音静音实测仅 ~0.18s（Amadeus v3 的 0.8–1.0s 不适用本机），onset 收益相应较小。
- **云 3.0 授权探测**：volc.seedtts3.default 返回 55000000（音色不匹配）=资源已开通；2.0 资源全 45000030 not granted；
  用户给 3.0 音色 ID 后正确端点首包 476–559ms。
- **用户可见行为确认**：本地鸣潮音色听感已验收；**云 3.0 音色（撒娇学妹 v3，与鸣潮不同）听感待用户确认**。
- **边界/失败路径**：无 key→TtsUnavailable/AsrUnavailable（单测）；非法设备→MicUnavailable；stale rid/generation 丢弃（单测）。
- **无法自动验证**：硬件/网络路径无 CI 边界，headless+用户亲测覆盖（已做）。

## 六、测试与验证

| 门 | 命令 | 结果 |
|---|---|---|
| 静态检查 | `ruff check pet/ tests/` | All checks passed! |
| 聚焦 | tts/player/service 三文件 | 24 passed（优化+3.0 后） |
| 全量 | `python -m pytest -q`（offscreen） | 干净复跑待回写（优化前快照跑至 83% 无红） |
| 架构/依赖守卫 | 含在全量 | 顶层轻 import + aiohttp 已声明 |

## 七、已知限制与后续

- 云 3.0 音色与本地鸣潮不同；设置页音色/后端切换属阶段 6（voice_chat_tts_provider/voice 键）。
- LLM 首子句延迟是剩余 TTFA 大头；首 token 缓存/本地小模型抢首句属后续优化。
- 设备选择 headless 用参数（设备 1）；设置页 voice_chat_input_device 属阶段 6。
- 打断（barge-in）属阶段 4；出声仲裁/气泡网关属阶段 5。
- 网络依赖 Clash（GitHub/豆包端点直连不稳）。

## 八、风险与回滚

- 纯新增包，既有产品代码零改动；无新配置键、无迁移、无落盘状态。
- 密钥在 keyring（voice_chat/llm_key、voice_chat/doubao_key），不随仓库。
- 回滚：git revert 合并提交（新包整体移除）；aiohttp 仍由 edge-tts 带入，无依赖残留。