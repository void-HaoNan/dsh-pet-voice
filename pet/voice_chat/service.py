# -*- coding: utf-8 -*-
"""VoiceChatService：麦→端点→ASR→LLM 抢跑→分句→TTS→播放 的轻量编排器。

非 QObject（蓝图 §3.9）：AppShell/headless 持引用；Qt 只用于 QTimer 泵与
ChatService 的 QueuedConnection 信号（核心逻辑 Qt-free，可单测）。

- generation 令牌：每次新回合 +1，异步回调校验，过期丢弃（打断干净不串话）。
- C1 时序：ChatService.send 返回 rid 后立即记录，delta/finished 按 rid 过滤。
- 抢跑：probable_end 用最新 partial 先 send；definite 终句不同则 stop 重发。
- 分句：复用 chat_reply_voice.split_sentences（80 字上限），凑够一句切 TTS；
  finished 冲刷余句。播放在专用线程（TTS HTTP 阻塞不卡事件循环），write 非阻塞。
- 计费门控：definite_end 即关 ASR 会话。
"""
from __future__ import annotations

import queue
import threading

from pet.chat_reply_voice import clean_for_speech

from .asr import DoubaoCloudAsr
from .barge_in import BargeInDetector
from .endpoint import (
    DEFINITE_END,
    PROBABLE_END,
    SPEECH_RESUME,
    SPEECH_START,
    EndpointDetector,
)
from .mic import MicSource
from .player import trim_leading_silence

DEFAULT_SYSTEM_PROMPT = (
    "你是大肥鱼，一只蓝色胖鱼桌宠，住在用户桌面上。用中文口语回复，像朋友聊天。"
    "开头先用一句极短的自然口语承接（2-10字，如「嘿嘿」「让我想想」「哈喽」），"
    "紧接着直接说实质内容，不要再寒暄。每次回复两三句以内，简短适合朗读；"
    "不要反问收尾、不要重复用户的话、不用 markdown/列表/括号标签。"
)

#: 子句级喂入 TTS（蓝图 M4：子句级而非整句，首块延迟实测 cut5 1208→669ms）
#: 2026-12-17 参考 D:\AI-video 断句：补 ASCII 标点（中英混排此前到 finished 才发射）；
#: 点号单独守卫（小数/版本号/IP/缩写/URL 不断，句末点与省略号串才断）。
_CLAUSE_BREAK = set("，。！？；、,!?;")
#: 句末标点集合（发射判据与 _CLAUSE_BREAK 的句末子集统一，含 ASCII）
_SENTENCE_END = ("。", "！", "？", "；", "!", "?", ";")
#: 攒够这个字数或遇句末标点就发射一个 TTS 片段（避免过碎的小调用）
_MIN_FRAGMENT_CHARS = 12


def _dot_breaks(text: str, i: int) -> bool:
    """点号断句守卫：前后皆数字不断（3.5/V4.1/IP）；后非空白/结尾不断（e.g./URL）。"""
    prev = text[i - 1] if i > 0 else ""
    nxt = text[i + 1] if i + 1 < len(text) else ""
    if prev.isdigit() and nxt.isdigit():
        return False
    if nxt and not nxt.isspace():
        return False
    # 缩写首字母（e.g. / U.S.）：单字母后点号不断
    if prev.isascii() and prev.isalpha() and (i < 2 or text[i - 2] in ". "):
        return False
    return True


def _split_clauses(buffer: str) -> tuple[list[str], str]:
    """按标点拆子句，返回 (完整子句含标点, 未闭合剩余)。"""
    fragments = []
    start = 0
    for i, ch in enumerate(buffer):
        if ch in _CLAUSE_BREAK or (ch == "." and _dot_breaks(buffer, i)):
            fragments.append(buffer[start:i + 1])
            start = i + 1
    return fragments, buffer[start:]


class VoiceChatService:
    def __init__(self, *, chat_service, provider_config, tts, player,
                 asr_key: str = "", mic_device: int | None = None,
                 rms_threshold: float = 300.0, short_ms: int = 160, long_ms: int = 450,
                 barge_in_factor: float = 3.0, barge_in_trigger_ms: int = 200,
                 barge_in_tail_guard_ms: int = 300, barge_in_enabled: bool = True,
                 first_fragment_chars: int = 6, min_fragment_chars: int = _MIN_FRAGMENT_CHARS,
                 system_prompt: str = DEFAULT_SYSTEM_PROMPT, log=print):
        self._chat = chat_service
        self._config = provider_config
        self._tts = tts
        self._player = player
        self._asr_key = asr_key
        self._mic_device = mic_device
        self._system_prompt = system_prompt
        self._log = log
        self._mic = MicSource()
        self._det = EndpointDetector(rms_threshold=rms_threshold,
                                     short_ms=short_ms, long_ms=long_ms)
        self._asr: DoubaoCloudAsr | None = None
        self._asr_connecting = False
        self._asr_pending: list[bytes] = []
        self._generation = 0
        self._state = "idle"
        self._inbox: queue.Queue = queue.Queue()
        self._sentences: queue.Queue = queue.Queue()
        self._llm_rid: str | None = None
        self._buffer = ""
        self._pending = ""
        self._held = ""
        self._first_fragment_chars = int(first_fragment_chars)
        self._min_fragment_chars = int(min_fragment_chars)
        self._frag_count = 0
        self._latest_partial = ""
        self._spec_text: str | None = None
        self._speculative = False
        self._turn_gate = threading.Event()
        self._turn_gate.set()
        self._play_thread: threading.Thread | None = None
        self._play_stop = threading.Event()
        self._playing = threading.Event()
        self._llm_active = False
        self._llm_gen = 0
        self._barge = BargeInDetector(rms_threshold=rms_threshold,
                                      playback_factor=barge_in_factor,
                                      trigger_ms=barge_in_trigger_ms,
                                      tail_guard_ms=barge_in_tail_guard_ms)
        self._barge_enabled = bool(barge_in_enabled)
        #: 宿主注入的气泡缝（可选属性，蓝图 §3.7）：播出时逐句累计上屏 / 打断收气泡
        self.on_sentence = None
        self.on_interrupt = None
        self._bubble_text = ""
        self._timer = None
        self._turn_t0 = None
        self.first_audio_at = None
        self._connect_chat()

    # ---- 信号接线（QueuedConnection：回调只在主线程跑）----
    def _connect_chat(self):
        from PySide6.QtCore import Qt
        self._chat.delta.connect(self._on_delta, Qt.QueuedConnection)
        self._chat.finished.connect(self._on_finished, Qt.QueuedConnection)
        self._chat.error.connect(self._on_error, Qt.QueuedConnection)

    @property
    def state(self) -> str:
        return self._state

    @property
    def generation(self) -> int:
        return self._generation

    # ---- 生命周期 ----
    def start(self):
        """开麦 + 起泵 + 起播放线程（需要 Qt 事件循环在跑）。"""
        from PySide6.QtCore import QTimer
        self._begin()
        self._timer = QTimer()
        self._timer.timeout.connect(self._pump)
        self._timer.start(15)

    def _begin(self):
        self._mic.start(device_id=self._mic_device)
        try:
            self._player.open(32000)  # 预开设备，首音频不必等设备打开（率不符播放时重开）
        except Exception:
            pass
        warm = getattr(self._tts, "warmup", None)
        if callable(warm):
            threading.Thread(target=warm, name="voice-warmup", daemon=True).start()
        self._play_stop.clear()
        self._play_thread = threading.Thread(target=self._play_loop,
                                             name="voice-play", daemon=True)
        self._play_thread.start()
        self._state = "listening"

    def stop(self):
        self._generation += 1
        if self._timer is not None:
            self._timer.stop()
            self._timer = None
        try:
            self._chat.stop()
        except Exception:
            pass
        if self._asr is not None:
            self._asr.stop()
            self._asr = None
        self._asr_connecting = False
        self._asr_pending = []
        self._mic.stop()
        self._player.reset()
        self._playing.clear()
        self._llm_active = False
        self._play_stop.set()
        self._sentences.put(None)
        self._drain_queue(self._sentences)
        self._drain_queue(self._inbox)
        self._buffer = ""
        self._bubble_text = ""
        self._state = "idle"

    @staticmethod
    def _drain_queue(q):
        while True:
            try:
                q.get_nowait()
            except queue.Empty:
                return

    # ---- 主线程泵 ----
    def _pump(self):
        # 麦帧 → 端点 → ASR
        while True:
            try:
                frame = self._mic._queue.get_nowait()
            except queue.Empty:
                break
            if frame is None:
                continue
            # 播放期：barge-in 检测先行；guarding（播放中/尾 guard）屏蔽常规端点/ASR，
            # 防宠物自声开 ASR/触发投机 LLM（自激）
            if self._barge_enabled and self._barge.feed(
                    frame, playback_active=self._playing.is_set()):
                self._interrupt_playback()
            if not self._barge_enabled or not self._barge.guarding:
                for event in self._det.feed(frame):
                    self._on_endpoint(event)
                if self._asr_connecting:
                    if len(self._asr_pending) < 150:  # 建连期帧序缓存（≤15s），就绪后按序补喂
                        self._asr_pending.append(frame)
                elif self._asr is not None and not self._asr.is_closed():
                    self._asr.feed(frame)
        # 跨线程事件（ASR 回调投递）
        while True:
            try:
                kind, payload = self._inbox.get_nowait()
            except queue.Empty:
                break
            if kind == "partial":
                self._latest_partial = payload
            elif kind == "final":
                self._on_final(payload)
            elif kind == "asr_error":
                self._log(f"[voice] ASR 错误：{payload}")
            elif kind == "sentence":
                # 气泡在主线程上屏（播放线程投递，Qt 对象不跨线程）
                if self.on_sentence is not None:
                    try:
                        self.on_sentence(payload)
                    except Exception:
                        pass  # 气泡失败不破坏出声链路
            elif kind == "asr_ready":
                self._asr_connecting = False
                if (self._asr is not None and not self._asr.is_closed()
                        and self._det._speaking and self._state != "idle"):
                    for f in self._asr_pending:
                        self._asr.feed(f)
                elif self._asr is not None:
                    # 用户已静音/服务已停：丢弃重臂会话（计费门控；definite 可能已关，不重复 stop）
                    if not self._asr.is_closed():
                        self._asr.stop()
                    self._asr = None
                self._asr_pending = []

    def _on_endpoint(self, event: str):
        if event == SPEECH_START:
            self._latest_partial = ""
            self._spec_text = None
            self._open_asr()
            if self._asr is not None and not self._asr_connecting:
                self._asr.feed(self._mic.preroll())
        elif event == PROBABLE_END:
            if self._latest_partial and self._spec_text is None:
                self._spec_text = self._latest_partial
                self._send_llm(self._spec_text, speculative=True)
        elif event == DEFINITE_END:
            if self._asr is not None:
                self._asr.stop()
        elif event == SPEECH_RESUME:
            # 说话恢复：作废未确认的投机轮（Amadeus invalidate 同思路），重新武装
            if self._speculative and self._spec_text is not None:
                try:
                    self._chat.stop()
                except Exception:
                    pass
                self._generation += 1
                self._spec_text = None
                self._speculative = False
                self._turn_gate.set()
                self._buffer = ""
                self._pending = ""
                self._held = ""
                self._bubble_text = ""
                self._llm_active = False
                self._state = "listening"

    def _interrupt_playback(self):
        """打断编排（BLUEPRINT §3.8，每步独立容错）：gen++ 先于 reset 防截断后再写。"""
        self._generation += 1
        try:
            self._chat.stop()
        except Exception:
            pass
        self._playing.clear()
        try:
            self._player.reset()
        except Exception:
            pass
        self._drain_queue(self._sentences)
        self._buffer = ""
        self._pending = ""
        self._held = ""
        self._bubble_text = ""
        self._frag_count = 0
        self._latest_partial = ""
        self._spec_text = None
        self._speculative = False
        self._turn_gate.set()
        self._llm_active = False
        self._state = "listening"
        # 重臂：预置说话中（短插话仍走端点）+ 异步建连（同步建连 ~700ms 会吞新句字首）
        self._det.reset(speaking=True)
        self._barge.reset()
        self._rearm_asr_async()
        if self.on_interrupt is not None:
            try:
                self.on_interrupt()
            except Exception:
                pass
        self._log("[voice] barge-in：已打断播放，转听")

    def _rearm_asr_async(self):
        # 预录环快照去掉与麦队列重叠的尾帧（队列里未泵出的帧随后按序补入），无丢帧无重复
        pending = list(self._mic._ring._frames)
        k = self._mic._queue.qsize()
        if k > 0:
            pending = pending[:-k] if k < len(pending) else []
        self._asr_pending = pending
        self._asr_connecting = True

        def worker():
            self._open_asr(force=True)
            if self._state == "idle" and self._asr is not None:
                self._asr.stop()
                self._asr = None
            self._inbox.put(("asr_ready", None))

        threading.Thread(target=worker, name="voice-asr-rearm", daemon=True).start()

    def _open_asr(self, force: bool = False):
        if self._asr_connecting and not force:
            return  # 打断重臂建连中，不得重复建连
        if self._asr is not None and not self._asr.is_closed():
            return
        if not self._asr_key:
            self._log("[voice] 无 ASR key，跳过建连")
            return
        try:
            self._asr = DoubaoCloudAsr(
                api_key=self._asr_key,
                on_partial=lambda t: self._inbox.put(("partial", t)),
                on_final=lambda t: self._inbox.put(("final", t)),
                on_error=lambda e: self._inbox.put(("asr_error", str(e))),
                log=self._log,
            )
            self._asr.start(timeout=10.0)
        except Exception as exc:
            self._log(f"[voice] ASR 建连失败：{exc}")
            self._asr = None

    # ---- LLM ----
    def _send_llm(self, text: str, speculative: bool = False):
        self._generation += 1
        self._llm_gen = self._generation
        self._llm_active = True
        self._bubble_text = ""
        self._buffer = ""
        self._pending = ""
        self._held = ""
        self._frag_count = 0
        self._state = "thinking"
        # pending 轮门控：投机请求扣住播放，端点全等才放行（Amadeus speculative_turn 同思路）
        self._speculative = speculative
        if speculative:
            self._turn_gate.clear()
        else:
            self._turn_gate.set()
        messages = [
            {"role": "system", "content": self._system_prompt},
            {"role": "user", "content": text},
        ]
        rid = self._chat.send(messages, self._config)
        self._llm_rid = rid  # C1：send 返回即记录（started 同步 emit 在前）

    def _on_final(self, text: str):
        text = (text or "").strip()
        if not text:
            return
        if self._spec_text is not None and text != self._spec_text:
            try:
                self._chat.stop()
            except Exception:
                pass
            self._spec_text = None
            self._send_llm(text)  # 不等→取消重发（gen 前进丢弃已排队的投机句）
        elif self._spec_text is None:
            self._send_llm(text)
        else:
            # 推测文本与终句全等：放行门控，沿用已在跑的请求（首 token 已抢进说话尾巴）
            self._spec_text = None
            self._speculative = False
            self._turn_gate.set()

    def _on_delta(self, rid: str, text: str):
        if rid != self._llm_rid or self._llm_gen != self._generation:
            return  # 僵尸回调守卫：stop/打断后队列残留信号不得复活回合
        self._state = "speaking"
        self._buffer += text
        fragments, self._buffer = _split_clauses(self._buffer)
        for idx, fragment in enumerate(fragments):
            # 尾碎块持一拍（参考 AI-video 尾段合并）：非首块且非句末的最后一个子句
            # 扣到下一拍 delta/finished 合并，消灭「嗯。」式 2-4 字单独 TTS 往返
            if (idx == len(fragments) - 1 and self._frag_count >= 1
                    and not fragment.endswith(_SENTENCE_END)):
                self._held += fragment
                continue
            self._pending += self._held + fragment
            self._held = ""
            # 首块更短抢首音频，后续块保韵律（阈值可注入，按 TTS 提供方调）
            threshold = (self._first_fragment_chars if self._frag_count == 0
                         else self._min_fragment_chars)
            if len(self._pending) >= threshold or self._pending.endswith(_SENTENCE_END):
                self._enqueue_sentence(self._pending)
                self._pending = ""
                self._frag_count += 1

    def _on_finished(self, rid: str, text: str):
        if rid != self._llm_rid or self._llm_gen != self._generation:
            return
        tail = self._held + self._pending + self._buffer
        if tail.strip():
            self._enqueue_sentence(tail)
        self._held = ""
        self._pending = ""
        self._buffer = ""
        self._llm_active = False

    def _on_error(self, rid: str, msg: str):
        if rid != self._llm_rid or self._llm_gen != self._generation:
            return
        self._log(f"[voice] LLM 错误：{msg}")
        self._llm_active = False
        self._state = "listening"

    def _enqueue_sentence(self, sentence: str):
        cleaned = clean_for_speech(sentence)
        if cleaned:
            self._sentences.put((self._generation, cleaned))

    # ---- 播放线程 ----
    def _play_loop(self):
        while not self._play_stop.is_set():
            try:
                item = self._sentences.get(timeout=0.2)
            except queue.Empty:
                if self._playing.is_set() and self._sentences.empty() and not self._llm_active:
                    self._playing.clear()  # LLM 已结束且无排队句：播放期收尾
                continue
            if item is None:
                return
            gen, sentence = item
            if gen != self._generation:
                continue
            # pending 轮门控：投机句扣住等端点确认；gen 前进（作废）即丢弃
            while self._speculative and gen == self._generation and not self._play_stop.is_set():
                if self._turn_gate.wait(timeout=0.1):
                    break
            if gen != self._generation or self._play_stop.is_set():
                continue
            try:
                stream = self._tts.open_stream(sentence)
                if self._player.sample_rate != stream.format.sample_rate:
                    self._player.open(stream.format.sample_rate,
                                      stream.format.channels, stream.format.bits)
                # 气泡=实际播出的累计文本：播出才投递（投机作废句不显），主线程上屏
                self._bubble_text += sentence
                self._inbox.put(("sentence", self._bubble_text))
                # ≤100ms 分片写入、逐片 gen 校验：打断竞态窗口内最多漏一片
                step = max(2, stream.format.sample_rate * 2 // 10)
                for pcm in trim_leading_silence(stream, stream.format.sample_rate):
                    for off in range(0, len(pcm), step):
                        if gen != self._generation or self._play_stop.is_set():
                            break
                        if not self._playing.is_set():
                            self._playing.set()
                        if self.first_audio_at is None:
                            import time
                            self.first_audio_at = time.perf_counter()
                        self._player.write(pcm[off:off + step])
                    if gen != self._generation or self._play_stop.is_set():
                        break
            except Exception as exc:
                self._log(f"[voice] TTS/播放失败：{exc}")
            if self._sentences.empty() and not self._llm_active:
                self._playing.clear()