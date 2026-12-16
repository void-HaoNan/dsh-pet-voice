# -*- coding: utf-8 -*-
"""流式播放：winmm waveOut 边收边写（复用 pet/sound_winmm.WinmmApi）。

独立通道——不碰 VoiceChimeService/QMediaPlayer（报时/朗读），出声仲裁属阶段 5（C4）。
write 非阻塞（~0.2ms 级），reset 立即截断（打断用），close 收尾。
"""
from __future__ import annotations


class PlayerError(RuntimeError):
    """播放设备不可用/状态错误。"""


class StreamPlayer:
    """waveOut 流式播放器。open(fmt) 后才能 write；reset 截断当前播放。"""

    def __init__(self, api=None):
        # 惰性导入：sound_winmm 顶层是 ctypes stdlib，但保持 voice_chat 顶层最轻
        if api is None:
            from pet.sound_winmm import default_api
            api = default_api()
            if api is None:
                raise PlayerError("winmm 不可用（default_api 探测失败）")
        self._api = api
        self._handle: int | None = None
        self._rate = 0

    @property
    def sample_rate(self) -> int:
        return self._rate

    def open(self, sample_rate: int, channels: int = 1, bits: int = 16) -> None:
        if self._handle is not None:
            self.close()
        try:
            self._handle = self._api.open(channels=channels, sample_rate=sample_rate, bits=bits)
        except Exception as exc:
            self._handle = None
            raise PlayerError(f"waveOut 打开失败：{exc}") from exc
        self._rate = sample_rate

    def write(self, pcm: bytes) -> None:
        if self._handle is None:
            raise PlayerError("未 open 就 write")
        if pcm:
            self._api.write(self._handle, pcm)

    def reset(self) -> None:
        """立即截断（打断）；设备未开时安全空操作。"""
        if self._handle is not None:
            self._api.reset(self._handle)

    def busy(self) -> bool:
        if self._handle is None:
            return False
        return self._api.pending_count(self._handle) > 0

    def close(self) -> None:
        if self._handle is not None:
            try:
                self._api.reset(self._handle)
                self._api.close(self._handle)
            finally:
                self._handle = None
                self._rate = 0