# -*- coding: utf-8 -*-
"""实时语音对话（轻量编排层）。

顶层保持轻 import：采集/端点/ASR/TTS/播放各自惰性加载重依赖，
架构守卫与启动成本口径同 pet/tts（见 docs/ADDING-A-TTS-PROVIDER.md）。
"""