# -*- coding: utf-8 -*-
"""实时语音对话设置页（独立模块，装配接线归 modern_settings_dialog）。

配置键（蓝图 §5.1，顶层平铺，前缀 ``voice_chat_``）：
    voice_chat_enabled / _interrupt_enabled / _bubble_enabled
    voice_chat_asr_backend / _asr_url / _asr_language
    voice_chat_tts_backend / _tts_url / _tts_model_gpt / _tts_model_sovits /
    _tts_ref_audio / _tts_ref_text / _tts_language / _tts_voice
    voice_chat_input_device / _output_device
    voice_chat_endpoint_short_ms / _endpoint_long_ms / _endpoint_rms

云密钥不进 config：走 ``pet.tts_secrets``（secret_ref ``voice_chat/doubao_key``，
钥匙串 service ``dsh-pet-standalone``）。输入框只做一次性投递，保存后立即清空、
从不回显已存的密钥；行提示只说「已保存 / 还没设置 / 没能保存上」。

设备枚举：输入走 ``mic.MicSource.devices()``（winmm waveIn）。输出**当前没有枚举
实现**——仓库里的 waveOut 封装（``pet/sound_winmm.py``）只做播放，没有
``waveOutGetDevCaps`` 封装的设备名枚举，``pet/voice_chat/player.py`` 也不按设备打开。
所以扬声器下拉只给「系统默认（跟随 Windows）」一项；配置里已存的设备序号原样
保留并写回，不伪造设备清单。具体输出设备选择留给后续阶段。

设备键的口径与 config.py 一致：``-1`` = 系统默认（不绑定具体序号），其余为非负
设备序号。

行按后端依赖显隐：TTS 本地（GPT-SoVITS）显示地址/权重/参考音频/参考文本，
云后端显示豆包音色；ASR 本地引擎显示服务地址；任一后端是云时才显示云密钥行。

自含 QWidget：构造、``apply_to_config``、``refresh_from_config`` 都不依赖
对话框（页可独立构造）。由 modern_settings_dialog.py 在「语音」域装配并参与
``_write_config`` 保存（带 ``is_active("voice_chat")`` 闸）。
"""

from __future__ import annotations

from PySide6.QtWidgets import (
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .. import tts_secrets
from ..settings_widgets import (
    BrowserSpinBox,
    ModernSelect,
    SettingRow,
    SettingsSection,
    ToggleSwitch,
)

#: 豆包云密钥的钥匙串引用（蓝图 §5.1；与 config 键无关，明文不落配置文件）
DOUBAO_KEY_REF = "voice_chat/doubao_key"

#: 页级兜底默认值：config.py 才是默认值的唯一来源（并行子代理登记），
#: 这里只在键缺失/被手改成非法值时兜底，保证页面构造不抛异常。
DEFAULT_ASR_BACKEND = "doubao_cloud"
DEFAULT_TTS_BACKEND = "doubao_cloud"
DEFAULT_ASR_LANGUAGE = "zh"
DEFAULT_TTS_LANGUAGE = "zh"
DEFAULT_TTS_URL = "http://127.0.0.1:9880"
DEFAULT_INTERRUPT = True
DEFAULT_BUBBLE = True
DEFAULT_ENDPOINT_SHORT_MS = 160
DEFAULT_ENDPOINT_LONG_MS = 450
DEFAULT_ENDPOINT_RMS = 300

#: ``-1`` = 系统默认设备（与 config.py 的设备键口径一致：不绑定具体序号）。
DEVICE_DEFAULT = -1

#: 端点区间与 config.py 的护栏同值（0–10s / 0–32768）：上限只为防手改出天文数字，
#: 不是调优值。比 config 更窄的区间会在保存时把用户配好的合法值悄悄夹掉。
ENDPOINT_SHORT_RANGE = (0, 10000)
ENDPOINT_LONG_RANGE = (0, 10000)
ENDPOINT_RMS_RANGE = (0, 32768)

#: （值, 文案）。值就是写进 config 的字符串，换引擎只换值不改代码。
ASR_BACKENDS = (
    ("doubao_cloud", "豆包云（免安装）"),
    ("qwen3", "Qwen3-ASR（本地）"),
    ("whisper", "faster-whisper（本地）"),
)
TTS_BACKENDS = (
    ("doubao_cloud", "豆包云（免安装）"),
    ("gpt_sovits", "GPT-SoVITS（本地）"),
)
#: 语言码与蓝图 §6 一致（中文/英文；合成额外给日文）。只列现场真的会读的值，
#: 不提供「自动」这类没人消费的选项。
ASR_LANGUAGES = (
    ("zh", "中文"),
    ("en", "英文"),
)
TTS_LANGUAGES = (
    ("zh", "中文"),
    ("ja", "日文"),
    ("en", "英文"),
)

#: 云密钥行：存放位置与状态都由这一行交代（页里不重复）
SECRET_HINT = "只存系统凭据库，不写进设置文件"


def clean_choice(value, choices, default: str) -> str:
    """下拉值清洗：不在清单里（手改配置/旧值）一律回落默认，绝不抛异常。"""
    text = str(value or "").strip()
    return text if text in {key for key, _ in choices} else default


def clean_text(value) -> str:
    return str(value or "").strip()


def clean_int(value, default: int, bounds: tuple[int, int]) -> int:
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        return default
    low, high = bounds
    return min(max(number, low), high)


def clean_flag(value, default: bool) -> bool:
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"1", "true", "yes", "on"}:
            return True
        if text in {"0", "false", "no", "off", ""}:
            return False
        return default
    if value is None:
        return default
    return bool(value)


def clean_device_id(value) -> int:
    """设备序号：留空/非法一律 ``-1``（系统默认）；合法值归一成 int。"""
    if value is None or value == "" or isinstance(value, bool):
        return DEVICE_DEFAULT
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return DEVICE_DEFAULT


def input_devices() -> list[tuple[int, str]]:
    """winmm waveIn 设备清单；非 Windows/驱动异常时返回空表（只剩「系统默认」）。"""
    try:
        from .mic import MicSource

        return [(int(index), str(name)) for index, name in MicSource.devices()]
    except Exception:
        return []


def output_devices() -> list[tuple[int, str]]:
    """扬声器清单——**枚举尚未实现**，恒为空表（见模块文档「设备枚举」）。

    不伪造设备名：没有 ``waveOutGetDevCaps`` 封装之前，页面只给「系统默认」，
    配置里已有的具体设备序号原样保留。后续阶段补枚举时只改本函数。
    """
    return []


class VoiceChatSettingsPage(QWidget):
    """自含语音对话设置页（可独立构造/保存/回读）。"""

    def __init__(self, config, parent: QWidget | None = None):
        super().__init__(parent)
        self.config = config
        #: 配置键 → 行（显隐与行提示的索引用；secret 行的键不是配置键）
        self.rows: dict[str, SettingRow] = {}
        # 设备枚举一次、页面生命周期内复用：热插拔要重开设置页才刷新（够用且不反复碰 winmm）
        self._input_devices = input_devices()
        self._output_devices = output_devices()

        # ---- 基础设置 ----
        self.enabled_check = ToggleSwitch(self)
        self.interrupt_check = ToggleSwitch(self)
        self.bubble_check = ToggleSwitch(self)

        # ---- 语音识别 ----
        self.asr_backend_select = ModernSelect(self, width=230)
        for key, label in ASR_BACKENDS:
            self.asr_backend_select.addItem(label, key)
        self.asr_backend_select.currentIndexChanged.connect(self._refresh_dependencies)

        self.asr_url_edit = QLineEdit(self)
        self.asr_url_edit.setPlaceholderText("如 http://127.0.0.1:8001（本地引擎）")

        self.asr_language_select = ModernSelect(self, width=170)
        for key, label in ASR_LANGUAGES:
            self.asr_language_select.addItem(label, key)

        # ---- 语音合成 ----
        self.tts_backend_select = ModernSelect(self, width=230)
        for key, label in TTS_BACKENDS:
            self.tts_backend_select.addItem(label, key)
        self.tts_backend_select.currentIndexChanged.connect(self._refresh_dependencies)

        self.tts_url_edit = QLineEdit(self)
        self.tts_url_edit.setPlaceholderText("http://127.0.0.1:9880（GPT-SoVITS api_v2）")

        self.tts_autostart_check = ToggleSwitch(self)
        self.tts_service_dir_edit = QLineEdit(self)
        self.tts_service_dir_edit.setPlaceholderText(
            "GPT-SoVITS 整合包目录，如 D:/GPT-SoVITS-v5（留空＝不管理服务）")

        self.tts_model_gpt_edit = QLineEdit(self)
        self.tts_model_gpt_edit.setPlaceholderText("GPT 权重文件，如 D:/GPT-SoVITS/…/m.ckpt")

        self.tts_model_sovits_edit = QLineEdit(self)
        self.tts_model_sovits_edit.setPlaceholderText("SoVITS 权重文件，如 D:/GPT-SoVITS/…/m.pth")

        self.tts_ref_audio_edit = QLineEdit(self)
        self.tts_ref_audio_edit.setPlaceholderText("3–10 秒清晰人声 wav")

        self.tts_ref_text_edit = QPlainTextEdit(self)
        self.tts_ref_text_edit.setMinimumSize(280, 56)
        self.tts_ref_text_edit.setMaximumHeight(110)
        self.tts_ref_text_edit.setPlaceholderText("参考音频里说的那句话（逐字对齐）")

        self.tts_language_select = ModernSelect(self, width=170)
        for key, label in TTS_LANGUAGES:
            self.tts_language_select.addItem(label, key)

        self.tts_voice_edit = QLineEdit(self)
        self.tts_voice_edit.setPlaceholderText("豆包音色 ID，留空用默认音色")

        # ---- 云密钥（只进钥匙串）----
        self.secret_edit = QLineEdit(self)
        self.secret_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.secret_edit.setPlaceholderText("粘贴豆包 API Key（留空不变）")
        self.secret_clear_btn = QPushButton("清除", self)
        self.secret_clear_btn.setObjectName("voiceChatSecretClear")
        self.secret_clear_btn.setToolTip("清除已保存的云密钥")
        self.secret_clear_btn.clicked.connect(self._on_secret_clear)
        secret_box = QWidget(self)
        secret_layout = QHBoxLayout(secret_box)
        secret_layout.setContentsMargins(0, 0, 0, 0)
        secret_layout.setSpacing(8)
        secret_layout.addWidget(self.secret_edit)
        secret_layout.addWidget(self.secret_clear_btn)

        # ---- 设备 ----
        self.input_device_select = ModernSelect(self, width=280)
        self.output_device_select = ModernSelect(self, width=280)

        # ---- 端点（断句）----
        self.endpoint_short_ms_spin = BrowserSpinBox(self)
        self.endpoint_short_ms_spin.setRange(*ENDPOINT_SHORT_RANGE)
        self.endpoint_short_ms_spin.setSuffix(" ms")
        self.endpoint_short_ms_spin.setToolTip("停顿多久算一句话暂告一段（短句抢先回复）")

        self.endpoint_long_ms_spin = BrowserSpinBox(self)
        self.endpoint_long_ms_spin.setRange(*ENDPOINT_LONG_RANGE)
        self.endpoint_long_ms_spin.setSuffix(" ms")
        self.endpoint_long_ms_spin.setToolTip("停顿多久算这句话说完了")

        self.endpoint_rms_spin = BrowserSpinBox(self)
        self.endpoint_rms_spin.setRange(*ENDPOINT_RMS_RANGE)
        self.endpoint_rms_spin.setToolTip("环境噪声大就调高；太低会把噪声当成说话")

        # ---- Layout ----
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(18)

        root.addWidget(
            SettingsSection(
                "基础设置",
                [
                    self._row(
                        "voice_chat_enabled",
                        "启用语音对话",
                        "对着麦克风说话，桌宠用语音回你。",
                        self.enabled_check,
                    ),
                    self._row(
                        "voice_chat_interrupt_enabled",
                        "允许插话打断",
                        "桌宠朗读时你开口，它立刻停下来听。",
                        self.interrupt_check,
                    ),
                    self._row(
                        "voice_chat_bubble_enabled",
                        "回复气泡",
                        "朗读的同时在头顶显示文字。",
                        self.bubble_check,
                    ),
                ],
                self,
            )
        )

        root.addWidget(
            SettingsSection(
                "语音识别",
                [
                    self._row(
                        "voice_chat_asr_backend",
                        "识别引擎",
                        "把你说的转成文字。本地引擎要先自己装好。",
                        self.asr_backend_select,
                    ),
                    self._row(
                        "voice_chat_asr_url",
                        "识别服务地址",
                        "本地引擎的地址；豆包云走官方接口，不用填。",
                        self.asr_url_edit,
                    ),
                    self._row(
                        "voice_chat_asr_language",
                        "识别语言",
                        "你说的主要语言；自动识别适合中英夹杂。",
                        self.asr_language_select,
                    ),
                ],
                self,
            )
        )

        root.addWidget(
            SettingsSection(
                "语音合成",
                [
                    self._row(
                        "voice_chat_tts_backend",
                        "合成引擎",
                        "桌宠用哪套嗓子；它的参数就在下面。",
                        self.tts_backend_select,
                    ),
                    self._row(
                        "voice_chat_tts_voice",
                        "豆包音色",
                        "云合成的音色 ID；留空用默认音色。",
                        self.tts_voice_edit,
                    ),
                    self._row(
                        "voice_chat_tts_url",
                        "合成服务地址",
                        "本地 GPT-SoVITS 的 api_v2 地址（它得先在跑）。",
                        self.tts_url_edit,
                    ),
                    self._row(
                        "voice_chat_tts_autostart",
                        "服务随桌宠启停",
                        "开启语音对话时自动拉起本地合成服务，退出时带走（外部自启的服务不接管）。",
                        self.tts_autostart_check,
                    ),
                    self._row(
                        "voice_chat_tts_service_dir",
                        "服务目录",
                        "GPT-SoVITS 整合包根目录（含 runtime 与 api_v2.py）；状态见本页顶部。",
                        self.tts_service_dir_edit,
                    ),
                    self._row(
                        "voice_chat_tts_model_gpt",
                        "GPT 权重路径",
                        "本地模型的 GPT 部分；换模型只改这里。",
                        self.tts_model_gpt_edit,
                    ),
                    self._row(
                        "voice_chat_tts_model_sovits",
                        "SoVITS 权重路径",
                        "本地模型的 SoVITS 部分。",
                        self.tts_model_sovits_edit,
                    ),
                    self._row(
                        "voice_chat_tts_ref_audio",
                        "参考音频路径",
                        "决定音色的那段人声。",
                        self.tts_ref_audio_edit,
                    ),
                    self._row(
                        "voice_chat_tts_ref_text",
                        "参考文本",
                        "参考音频里说的那句话，要逐字对齐。",
                        self.tts_ref_text_edit,
                        stacked=True,
                    ),
                    self._row(
                        "voice_chat_tts_language",
                        "合成语言",
                        "中文就用中文参考音频 + 中文。",
                        self.tts_language_select,
                    ),
                    self._row(
                        "voice_chat_doubao_api_key",
                        "豆包 API Key",
                        SECRET_HINT,
                        secret_box,
                    ),
                ],
                self,
            )
        )

        root.addWidget(
            SettingsSection(
                "设备",
                [
                    self._row(
                        "voice_chat_input_device",
                        "麦克风",
                        "用哪只麦收音；默认跟随 Windows。",
                        self.input_device_select,
                    ),
                    self._row(
                        "voice_chat_output_device",
                        "扬声器",
                        "目前只支持系统默认扬声器；指定具体设备在后续阶段接入。",
                        self.output_device_select,
                    ),
                ],
                self,
            )
        )

        root.addWidget(
            SettingsSection(
                "断句与灵敏度",
                [
                    self._row(
                        "voice_chat_endpoint_short_ms",
                        "短句停顿",
                        "停顿这么久就先抢着回一句。",
                        self.endpoint_short_ms_spin,
                    ),
                    self._row(
                        "voice_chat_endpoint_long_ms",
                        "整句停顿",
                        "停顿这么久就算你说完了。",
                        self.endpoint_long_ms_spin,
                    ),
                    self._row(
                        "voice_chat_endpoint_rms",
                        "说话音量阈值",
                        "低于这个音量算安静；环境吵就调高。",
                        self.endpoint_rms_spin,
                    ),
                ],
                self,
            )
        )

        self.refresh_from_config()

    # ------------------------------------------------------------ 行与显隐
    def _row(self, key: str, title: str, hint: str, control: QWidget, *, stacked: bool = False) -> SettingRow:
        row = SettingRow(key, title, hint, control, stacked=stacked)
        self.rows[key] = row
        return row

    def _refresh_dependencies(self) -> None:
        """按后端编排行显隐：本地的地址/权重/参考与云的音色/密钥各归其位。"""
        tts_backend = clean_choice(
            self.tts_backend_select.currentData(), TTS_BACKENDS, DEFAULT_TTS_BACKEND
        )
        asr_backend = clean_choice(
            self.asr_backend_select.currentData(), ASR_BACKENDS, DEFAULT_ASR_BACKEND
        )
        local_tts = tts_backend == "gpt_sovits"
        cloud_tts = tts_backend == "doubao_cloud"
        local_asr = asr_backend != "doubao_cloud"

        self._set_row_visible("voice_chat_tts_voice", cloud_tts)
        for key in (
            "voice_chat_tts_url",
            "voice_chat_tts_autostart",
            "voice_chat_tts_service_dir",
            "voice_chat_tts_model_gpt",
            "voice_chat_tts_model_sovits",
            "voice_chat_tts_ref_audio",
            "voice_chat_tts_ref_text",
        ):
            self._set_row_visible(key, local_tts)
        self._set_row_visible("voice_chat_asr_url", local_asr)
        # 任一后端是云就需要密钥；全本地时这一行收起（钥匙串里的旧值不动）
        self._set_row_visible(
            "voice_chat_doubao_api_key", cloud_tts or asr_backend == "doubao_cloud"
        )

    def _set_row_visible(self, key: str, visible: bool) -> None:
        row = self.rows.get(key)
        if row is not None:
            row.setVisible(visible)

    def _refresh_secret_state(self) -> None:
        row = self.rows.get("voice_chat_doubao_api_key")
        if row is None:
            return
        row.hint_label.setText(f"{SECRET_HINT} · {self._secret_state()}")

    @staticmethod
    def _secret_state() -> str:
        if not tts_secrets.get(DOUBAO_KEY_REF):
            return "还没设置"
        if tts_secrets.persisted(DOUBAO_KEY_REF):
            return "已保存"
        # 写失败时值只在**写它的那个进程**内存里；设置页默认是独立进程，
        # 主程序读不到，所以不能说「已保存」也不能说「本次运行有效」。
        return "没能保存上（只在本进程内存，重启就没了）"

    # ------------------------------------------------------------ 设备清单
    def _reload_device_select(
        self, select: ModernSelect, devices: list[tuple[int, str]], current: int
    ) -> None:
        """重建下拉：系统默认 → 枚举项 → （必要时）已存但没检测到的旧序号。"""
        select.blockSignals(True)
        select.clear()
        select.addItem("系统默认（跟随 Windows）", DEVICE_DEFAULT)
        for data, label in devices:
            select.addItem(str(label), data)
        if current >= 0 and select.findData(current) < 0:
            # 设备拔了/换了机器：旧序号照样显示并原样写回，绝不静默清空用户配置
            select.addItem(f"当前已存（未检测到）：设备 {current}", current)
        select.setCurrentData(current)
        select.blockSignals(False)

    # ------------------------------------------------------------ 配置读写
    def refresh_from_config(self) -> None:
        """从 config 回读全部控件（只读不写；密钥永不回显）。"""
        if self.config is None:
            return
        get = self.config.get

        self.enabled_check.setChecked(clean_flag(get("voice_chat_enabled", False), False))
        self.interrupt_check.setChecked(
            clean_flag(get("voice_chat_interrupt_enabled", DEFAULT_INTERRUPT), DEFAULT_INTERRUPT)
        )
        self.bubble_check.setChecked(
            clean_flag(get("voice_chat_bubble_enabled", DEFAULT_BUBBLE), DEFAULT_BUBBLE)
        )

        self.asr_backend_select.setCurrentData(
            clean_choice(get("voice_chat_asr_backend", DEFAULT_ASR_BACKEND), ASR_BACKENDS, DEFAULT_ASR_BACKEND)
        )
        self.asr_url_edit.setText(clean_text(get("voice_chat_asr_url", "")))
        self.asr_language_select.setCurrentData(
            clean_choice(get("voice_chat_asr_language", DEFAULT_ASR_LANGUAGE), ASR_LANGUAGES, DEFAULT_ASR_LANGUAGE)
        )

        self.tts_backend_select.setCurrentData(
            clean_choice(get("voice_chat_tts_backend", DEFAULT_TTS_BACKEND), TTS_BACKENDS, DEFAULT_TTS_BACKEND)
        )
        self.tts_url_edit.setText(clean_text(get("voice_chat_tts_url", DEFAULT_TTS_URL)))
        self.tts_autostart_check.setChecked(clean_flag(get("voice_chat_tts_autostart", True), True))
        self.tts_service_dir_edit.setText(clean_text(get("voice_chat_tts_service_dir", "")))
        self.tts_model_gpt_edit.setText(clean_text(get("voice_chat_tts_model_gpt", "")))
        self.tts_model_sovits_edit.setText(clean_text(get("voice_chat_tts_model_sovits", "")))
        self.tts_ref_audio_edit.setText(clean_text(get("voice_chat_tts_ref_audio", "")))
        self.tts_ref_text_edit.setPlainText(clean_text(get("voice_chat_tts_ref_text", "")))
        self.tts_language_select.setCurrentData(
            clean_choice(get("voice_chat_tts_language", DEFAULT_TTS_LANGUAGE), TTS_LANGUAGES, DEFAULT_TTS_LANGUAGE)
        )
        self.tts_voice_edit.setText(clean_text(get("voice_chat_tts_voice", "")))

        self._reload_device_select(
            self.input_device_select,
            self._input_devices,
            clean_device_id(get("voice_chat_input_device", DEVICE_DEFAULT)),
        )
        self._reload_device_select(
            self.output_device_select,
            self._output_devices,
            clean_device_id(get("voice_chat_output_device", DEVICE_DEFAULT)),
        )

        self.endpoint_short_ms_spin.setValue(
            clean_int(
                get("voice_chat_endpoint_short_ms", DEFAULT_ENDPOINT_SHORT_MS),
                DEFAULT_ENDPOINT_SHORT_MS,
                ENDPOINT_SHORT_RANGE,
            )
        )
        self.endpoint_long_ms_spin.setValue(
            clean_int(
                get("voice_chat_endpoint_long_ms", DEFAULT_ENDPOINT_LONG_MS),
                DEFAULT_ENDPOINT_LONG_MS,
                ENDPOINT_LONG_RANGE,
            )
        )
        self.endpoint_rms_spin.setValue(
            clean_int(
                get("voice_chat_endpoint_rms", DEFAULT_ENDPOINT_RMS),
                DEFAULT_ENDPOINT_RMS,
                ENDPOINT_RMS_RANGE,
            )
        )

        self.secret_edit.clear()
        self._refresh_dependencies()
        self._refresh_secret_state()

    def apply_to_config(self) -> None:
        """把控件值写回 config；云密钥只进钥匙串，不产生任何 config 键。"""
        if self.config is None:
            return
        set_value = self.config.set

        set_value("voice_chat_enabled", self.enabled_check.isChecked())
        set_value("voice_chat_interrupt_enabled", self.interrupt_check.isChecked())
        set_value("voice_chat_bubble_enabled", self.bubble_check.isChecked())

        set_value("voice_chat_asr_backend", self.asr_backend_select.currentData() or DEFAULT_ASR_BACKEND)
        set_value("voice_chat_asr_url", self.asr_url_edit.text().strip())
        set_value("voice_chat_asr_language", self.asr_language_select.currentData() or DEFAULT_ASR_LANGUAGE)

        set_value("voice_chat_tts_backend", self.tts_backend_select.currentData() or DEFAULT_TTS_BACKEND)
        set_value("voice_chat_tts_url", self.tts_url_edit.text().strip())
        set_value("voice_chat_tts_autostart", self.tts_autostart_check.isChecked())
        set_value("voice_chat_tts_service_dir", self.tts_service_dir_edit.text().strip())
        set_value("voice_chat_tts_model_gpt", self.tts_model_gpt_edit.text().strip())
        set_value("voice_chat_tts_model_sovits", self.tts_model_sovits_edit.text().strip())
        set_value("voice_chat_tts_ref_audio", self.tts_ref_audio_edit.text().strip())
        set_value("voice_chat_tts_ref_text", self.tts_ref_text_edit.toPlainText().strip())
        set_value("voice_chat_tts_language", self.tts_language_select.currentData() or DEFAULT_TTS_LANGUAGE)
        set_value("voice_chat_tts_voice", self.tts_voice_edit.text().strip())

        # 0 是合法设备序号，不能用 ``or -1`` 折叠
        input_device = self.input_device_select.currentData()
        set_value(
            "voice_chat_input_device",
            DEVICE_DEFAULT if input_device is None else input_device,
        )
        output_device = self.output_device_select.currentData()
        set_value(
            "voice_chat_output_device",
            DEVICE_DEFAULT if output_device is None else output_device,
        )

        set_value("voice_chat_endpoint_short_ms", self.endpoint_short_ms_spin.value())
        set_value("voice_chat_endpoint_long_ms", self.endpoint_long_ms_spin.value())
        set_value("voice_chat_endpoint_rms", self.endpoint_rms_spin.value())

        self._apply_secret()

    # ------------------------------------------------------------ 凭据
    def _apply_secret(self) -> None:
        """非空即写钥匙串，输入框随即清空；留空 = 不改动已保存的值。"""
        text = self.secret_edit.text().strip()
        if not text:
            self._refresh_secret_state()
            return
        if not tts_secrets.set(DOUBAO_KEY_REF, text):
            # 值与主程序跨进程不共享：写不进钥匙串就等于没配好，必须让用户看见
            QMessageBox.warning(
                self,
                "密钥没能保存上",
                "系统钥匙串不可用：这个密钥只留在本进程内存里——重启就没了，"
                "桌宠本体也读不到它。",
            )
        self.secret_edit.clear()
        self._refresh_secret_state()

    def _on_secret_clear(self) -> None:
        tts_secrets.clear(DOUBAO_KEY_REF)
        self.secret_edit.clear()
        self._refresh_secret_state()
