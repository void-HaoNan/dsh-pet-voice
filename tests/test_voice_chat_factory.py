# -*- coding: utf-8 -*-
"""factory 组装契约 + service 气泡缝（offscreen，密钥/设备边界 mock）。"""
import pytest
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


def test_on_sentence_seam_called_with_cleaned(qapp, keys, fake_player):
    svc = factory.build_voice_chat_service(StubConfig())
    seen = []
    svc.on_sentence = seen.append
    svc._enqueue_sentence("你好。")
    assert seen == ["你好。"]


def test_on_sentence_exception_does_not_break(qapp, keys, fake_player):
    svc = factory.build_voice_chat_service(StubConfig())

    def boom(text):
        raise RuntimeError("气泡炸了")

    svc.on_sentence = boom
    svc._enqueue_sentence("你好。")
    assert svc._sentences.get_nowait()[1] == "你好。"


def test_on_interrupt_seam_called(qapp, keys, fake_player):
    svc = factory.build_voice_chat_service(StubConfig())
    hits = []
    svc.on_interrupt = lambda: hits.append(1)
    svc._interrupt_playback()
    assert hits == [1]
