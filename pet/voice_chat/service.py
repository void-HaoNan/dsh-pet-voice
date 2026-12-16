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
import re
import threading

from pet.chat_reply_voice import clean_for_speech

from .asr import DoubaoCloudAsr
from .endpoint import (
    DEFINITE_END,
    PROBABLE_END,
    SPEECH_RESUME,
    SPEECH_START,
    EndpointDetector,
)
from .mic import MicSource

DEFAULT_SYSTEM_PROMPT = (
    "你是大肥鱼，一只蓝色胖鱼桌宠，住在用户桌面上。说话简短、口语化、友好，"
    "每次回复控制在两三句以内，适合语音朗读。用中文回复。"
    "第一句尽量短（10字以内），先开口再展开。"
)

#: 子句级喂入 TTS（蓝图 M4：子句级而非整句，首块延迟实测 cut5 1208→669ms）
_CLAUSE_SPLIT = re.compile(r"([，。！？；、])")
#: 攒够这个字数或遇句末标点就发射一个 TTS 片段（避免过碎的小调用）
_MIN_FRAGMENT_CHARS = 12


def _split_clauses(buffer: str) -> tuple[list[str], str]:
    """按标点拆子句，返回 (完整子句含标点, 未闭合剩余)。"""
    parts = _CLAUSE_SPLIT.split(buffer)
    fragments = []
    i = 0
    while i + 1 < len(parts):
        text, delim = parts[i], parts[i + 1]
        if text:
            fragments.append(text + delim)
        i += 2
    remainder = parts[-1] if len(parts) % 2 == 1 else ""
    return fragments, remainder


class VoiceChatService:
    def __init__(self, *, chat_service, provider_config, tts, player,
                 asr_key: str = "", mic_device: int | None = None,
                 rms_threshold: float = 300.0, short_ms: int = 300, long_ms: int = 700,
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
        self._generation = 0
        self._state = "idle"
        self._inbox: queue.Queue = queue.Queue()
        self._sentences: queue.Queue = queue.Queue()
        self._llm_rid: str | None = None
        self._buffer = ""
        self._pending = ""
        self._frag_count = 0
        self._latest_partial = ""
        self._spec_text: str | None = None
        self._play_thread: threading.Thread | None = None
        self._play_stop = threading.Event()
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
        self._mic.stop()
        self._player.reset()
        self._play_stop.set()
        self._sentences.put(None)
        self._drain_queue(self._sentences)
        self._drain_queue(self._inbox)
        self._buffer = ""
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
            for event in self._det.feed(frame):
                self._on_endpoint(event)
            if self._asr is not None and not self._asr.is_closed():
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

    def _on_endpoint(self, event: str):
        if event == SPEECH_START:
            self._latest_partial = ""
            self._spec_text = None
            self._open_asr()
            if self._asr is not None:
                self._asr.feed(self._mic.preroll())
        elif event == PROBABLE_END:
            if self._latest_partial and self._spec_text is None:
                self._spec_text = self._latest_partial
                self._send_llm(self._spec_text)
        elif event == DEFINITE_END:
            if self._asr is not None:
                self._asr.stop()
        elif event == SPEECH_RESUME:
            pass  # 推测作废由 _on_final 的差异重发处理

    def _open_asr(self):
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
    def _send_llm(self, text: str):
        self._generation += 1
        self._buffer = ""
        self._pending = ""
        self._frag_count = 0
        self._state = "thinking"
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
            self._send_llm(text)
        elif self._spec_text is None:
            self._send_llm(text)
        # 推测文本与终句一致：沿用已在跑的请求

    def _on_delta(self, rid: str, text: str):
        if rid != self._llm_rid:
            return
        self._state = "speaking"
        self._buffer += text
        fragments, self._buffer = _split_clauses(self._buffer)
        for fragment in fragments:
            self._pending += fragment
            # 首块更短（≥6字）抢首音频，后续块 ≥12 字保韵律
            threshold = 6 if self._frag_count == 0 else _MIN_FRAGMENT_CHARS
            if len(self._pending) >= threshold or self._pending.endswith(("。", "！", "？")):
                self._enqueue_sentence(self._pending)
                self._pending = ""
                self._frag_count += 1

    def _on_finished(self, rid: str, text: str):
        if rid != self._llm_rid:
            return
        tail = self._pending + self._buffer
        if tail.strip():
            self._enqueue_sentence(tail)
        self._pending = ""
        self._buffer = ""

    def _on_error(self, rid: str, msg: str):
        if rid != self._llm_rid:
            return
        self._log(f"[voice] LLM 错误：{msg}")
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
                continue
            if item is None:
                return
            gen, sentence = item
            if gen != self._generation:
                continue
            try:
                stream = self._tts.open_stream(sentence)
                if self._player.sample_rate != stream.format.sample_rate:
                    self._player.open(stream.format.sample_rate,
                                      stream.format.channels, stream.format.bits)
                for pcm in stream:
                    if gen != self._generation or self._play_stop.is_set():
                        break
                    if self.first_audio_at is None:
                        import time
                        self.first_audio_at = time.perf_counter()
                    self._player.write(pcm)
            except Exception as exc:
                self._log(f"[voice] TTS/播放失败：{exc}")