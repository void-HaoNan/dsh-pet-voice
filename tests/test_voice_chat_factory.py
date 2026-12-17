# -*- coding: utf-8 -*-
"""factory 组装契约 + service 气泡缝（offscreen，密钥/设备边界 mock）。"""
import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from pet.voice_chat import factory
from pet.voice_chat.service import VoiceChatService
from pet.voice_chat.tts import DoubaoCloudTts, GptSovitsLocalTts


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


class StubConfig:
    def __init__(self, data=None):
        self.data = data or {}

    def get(self, key, default=None):
        return self.data.get(key, default)


@pytest.fixture
def keys(monkeypatch):
    store = {"voice_chat/doubao_key": "asr-key", "voice_chat/llm_key": "llm-key"}
    monkeypatch.setattr(factory.tts_secrets, "get", lambda ref: store.get(ref))
    return store


@pytest.fixture
def fake_player(monkeypatch):
    class P:
        sample_rate = 0

        def open(self, *a, **k):
            pass

        def write(self, pcm):
            pass

        def reset(self):
            pass

    monkeypatch.setattr(factory, "StreamPlayer", P)
    return P


def test_missing_asr_key_raises(qapp, monkeypatch, fake_player):
    monkeypatch.setattr(factory.tts_secrets, "get", lambda ref: None)
    with pytest.raises(factory.VoiceChatUnavailable, match="豆包云密钥"):
        factory.build_voice_chat_service(StubConfig())


def test_missing_llm_key_raises(qapp, monkeypatch, fake_player):
    monkeypatch.setattr(factory.tts_secrets, "get",
                        lambda ref: "k" if ref == "voice_chat/doubao_key" else None)
    with pytest.raises(factory.VoiceChatUnavailable, match="LLM"):
        factory.build_voice_chat_service(StubConfig())


def test_build_cloud_default(qapp, keys, fake_player):
    svc = factory.build_voice_chat_service(StubConfig())
    assert isinstance(svc, VoiceChatService)
    assert isinstance(svc._tts, DoubaoCloudTts)
    assert svc._mic_device is None  # -1/缺省 → 系统默认
    assert svc._asr_key == "asr-key"


def test_local_sovits_without_ref_audio_fails_fast(qapp, keys, fake_player):
    """本地后端缺参考音频：构建即可见原因，不等到每句 HTTP 400 静默失败。"""
    cfg = StubConfig({"voice_chat_tts_backend": "gpt_sovits"})
    with pytest.raises(factory.VoiceChatUnavailable, match="参考音频"):
        factory.build_voice_chat_service(cfg)


def test_build_local_sovits_and_device(qapp, keys, fake_player):
    cfg = StubConfig({
        "voice_chat_tts_backend": "gpt_sovits",
        "voice_chat_tts_url": "http://127.0.0.1:9880",
        "voice_chat_tts_ref_audio": r"D:\ref.wav",
        "voice_chat_tts_ref_text": "参考文本",
        "voice_chat_input_device": 1,
        "voice_chat_endpoint_short_ms": 200,
        "voice_chat_endpoint_long_ms": 500,
        "voice_chat_endpoint_rms": 400,
        "voice_chat_interrupt_enabled": False,
    })
    svc = factory.build_voice_chat_service(cfg)
    assert isinstance(svc._tts, GptSovitsLocalTts)
    assert svc._mic_device == 1
    assert svc._det._short_ms == 200 and svc._det._long_ms == 500
    assert svc._barge_enabled is False


def test_barge_disabled_keeps_endpoint_live_during_playback(qapp, keys, fake_player):
    svc = factory.build_voice_chat_service(StubConfig({"voice_chat_interrupt_enabled": False}))
    svc._playing.set()
    from tests.test_voice_chat_barge_in import VOICE
    svc._mic._queue.put(VOICE)
    svc._mic._queue.put(VOICE)
    svc._pump()
    assert svc._det._speaking is True  # 关闭打断→播放期端点照常（无门控）


class FakeTts:
    def open_stream(self, text, plan=None):
        from pet.voice_chat.tts import StreamFormat, TtsStream
        return TtsStream(StreamFormat(32000), [b"\x00\x01" * 1600])


class FakeChat(QObject):
    delta = Signal(str, str)
    finished = Signal(str, str)
    error = Signal(str, str)

    def __init__(self):
        super().__init__()
        self._n = 0
        self.stops = 0

    def send(self, messages, config, request_id=None):
        self._n += 1
        return f"rid{self._n}"

    def stop(self):
        self.stops += 1


def _run_play(svc, qapp, predicate, timeout=3.0):
    import threading
    import time
    svc._play_stop.clear()
    t = threading.Thread(target=svc._play_loop, daemon=True)
    t.start()
    t0 = time.perf_counter()
    while not predicate() and time.perf_counter() - t0 < timeout:
        svc._pump()
        qapp.processEvents()
        time.sleep(0.005)
    svc._play_stop.set()
    svc._sentences.put(None)
    t.join(3.0)


def test_bubble_announced_at_playback_in_accumulated_order(qapp, keys, fake_player):
    """气泡=实际播出的累计文本（逐句追加），不是入队即显、也不是只显最后一句。"""
    svc = factory.build_voice_chat_service(StubConfig())
    svc._tts = FakeTts()
    seen = []
    svc.on_sentence = seen.append
    gen = svc.generation
    svc._sentences.put((gen, "第一句。"))
    svc._sentences.put((gen, "第二句。"))
    _run_play(svc, qapp, lambda: len(seen) >= 2)
    assert seen == ["第一句。", "第一句。第二句。"]


def test_bubble_not_announced_at_enqueue(qapp, keys, fake_player):
    svc = factory.build_voice_chat_service(StubConfig())
    seen = []
    svc.on_sentence = seen.append
    svc._enqueue_sentence("你好。")
    svc._pump()
    assert seen == []  # 入队不显：投机句可能被作废，播出才显


def test_speculative_bubble_held_until_confirm(qapp, keys, fake_player):
    import threading
    import time
    svc = factory.build_voice_chat_service(StubConfig())
    svc._tts = FakeTts()
    svc._chat = FakeChat()
    seen = []
    svc.on_sentence = seen.append
    svc._latest_partial = "你好"
    svc._on_endpoint("probable_end")
    rid = svc._llm_rid
    svc._on_delta(rid, "你好呀。")
    svc._play_stop.clear()
    t = threading.Thread(target=svc._play_loop, daemon=True)
    t.start()
    t0 = time.perf_counter()
    while time.perf_counter() - t0 < 0.3:
        svc._pump()
        qapp.processEvents()
        time.sleep(0.005)
    assert seen == []  # 投机未确认：扣住不显
    svc._on_final("你好")  # 全等放行
    t0 = time.perf_counter()
    while not seen and time.perf_counter() - t0 < 3.0:
        svc._pump()
        qapp.processEvents()
        time.sleep(0.005)
    assert seen == ["你好呀。"]
    svc._play_stop.set()
    svc._sentences.put(None)
    t.join(3.0)


def test_bubble_resets_on_new_turn(qapp, keys, fake_player):
    svc = factory.build_voice_chat_service(StubConfig())
    svc._chat = FakeChat()  # 真 ChatService.send 会起 QThread worker，GC 时炸进程
    svc._bubble_text = "旧回合。"
    svc._on_final("新问题")
    assert svc._bubble_text == ""


def test_on_sentence_exception_does_not_break(qapp, keys, fake_player):
    svc = factory.build_voice_chat_service(StubConfig())

    def boom(text):
        raise RuntimeError("气泡炸了")

    svc._tts = FakeTts()
    svc.on_sentence = boom
    gen = svc.generation
    svc._sentences.put((gen, "你好。"))
    _run_play(svc, qapp, lambda: svc._sentences.empty(), timeout=1.0)
    # 气泡回调炸了不影响出声链路：句已被播放线程消费
    assert svc._sentences.empty()


def test_on_interrupt_seam_called(qapp, keys, fake_player):
    svc = factory.build_voice_chat_service(StubConfig())
    svc._rearm_asr_async = lambda: None  # 不打真 ASR 网络
    hits = []
    svc.on_interrupt = lambda: hits.append(1)
    svc._interrupt_playback()
    assert hits == [1]
