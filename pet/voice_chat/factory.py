# -*- coding: utf-8 -*-
"""从 config 组装 VoiceChatService（AppShell 懒构建入口，蓝图 §3.9/§8）。

密钥走 keyring（tts_secrets）：豆包云 ASR/TTS 共用 voice_chat/doubao_key，
LLM 用 voice_chat/llm_key（DeepSeek deepseek-flash，首 token 快）。
缺失抛 VoiceChatUnavailable（消息含原因），宿主走可见提示，不崩不静默。
chat 重 import 放函数内（voice_chat 顶层轻 import 红线）。
"""
from __future__ import annotations

from pet import tts_secrets

from .player import StreamPlayer
from .service import VoiceChatService
from .tts import DoubaoCloudTts, GptSovitsLocalTts

#: 云 TTS 默认音色（阶段 3 用户开通的 3.0 音色）
_DEFAULT_CLOUD_VOICE = "multi_female_sajiaoxuemei_v3_uranus_bigtts"


class VoiceChatUnavailable(RuntimeError):
    """密钥/依赖缺失，无法构建语音对话服务。"""


def build_voice_chat_service(config, *, log=print) -> VoiceChatService:
    from pet.chat.models import ProviderConfig
    from pet.chat.providers import OpenAICompatibleProvider
    from pet.chat.service import ChatService

    asr_key = tts_secrets.get("voice_chat/doubao_key")
    llm_key = tts_secrets.get("voice_chat/llm_key")
    if not asr_key:
        raise VoiceChatUnavailable("缺少豆包云密钥：请在设置页「语音对话」里配置")
    if not llm_key:
        raise VoiceChatUnavailable("缺少 LLM 密钥（keyring voice_chat/llm_key）")

    provider = ProviderConfig(
        "deepseek", name="DeepSeek", base_url="https://api.deepseek.com",
        chat_path="/v1/chat/completions", model="deepseek-flash",
        api_key_ref="voice_chat/llm_key", api_key=llm_key,
        temperature=0.7, max_tokens=512,
    )
    chat = ChatService(provider=OpenAICompatibleProvider())

    backend = config.get("voice_chat_tts_backend") or "doubao_cloud"
    if backend == "gpt_sovits":
        ref_audio = config.get("voice_chat_tts_ref_audio") or ""
        if not ref_audio:
            raise VoiceChatUnavailable(
                "本地 GPT-SoVITS 需要参考音频：请在设置页「语音对话」填写参考音频与参考文本")
        tts = GptSovitsLocalTts(
            url=config.get("voice_chat_tts_url") or "http://127.0.0.1:9880",
            ref_audio=ref_audio,
            prompt_text=config.get("voice_chat_tts_ref_text") or "",
            text_lang=config.get("voice_chat_tts_language") or "zh",
        )
    else:
        tts = DoubaoCloudTts(
            asr_key, voice_id=config.get("voice_chat_tts_voice") or _DEFAULT_CLOUD_VOICE)

    device = config.get("voice_chat_input_device")
    mic_device = None if device is None or int(device) < 0 else int(device)
    return VoiceChatService(
        chat_service=chat, provider_config=provider, tts=tts, player=StreamPlayer(),
        asr_key=asr_key, mic_device=mic_device,
        rms_threshold=float(config.get("voice_chat_endpoint_rms") or 300),
        short_ms=int(config.get("voice_chat_endpoint_short_ms") or 160),
        long_ms=int(config.get("voice_chat_endpoint_long_ms") or 450),
        barge_in_enabled=bool(config.get("voice_chat_interrupt_enabled", True)),
        log=log,
    )
