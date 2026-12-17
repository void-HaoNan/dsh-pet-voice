# -*- coding: utf-8 -*-
"""设置页「语音对话」域（2026-12-17 改版：从「语音」域迁出为独立侧栏域）。

**为什么独立成域**：用户指令——「功能页开一次 + 语音域翻找一次」太繁琐，要一步直达；
本域同时是**未来新模块的范式**（新模块 = 独立侧栏域 + 这种薄装配模块，对话框只接线，
行数预算红线不变）。

**两态（同一个侧栏域，内容互斥）**：

- 激活态（``feature_activation.is_active("voice_chat")``）：域页 = 语音对话页的全部行
  （``SettingsSection("语音对话", rows)``，与「语音报时」同一套压平装配）。行从
  ``VoiceChatSettingsPage`` 搬进本域后，页自己的 ``_refresh_dependencies`` 仍按行对象
  ``setVisible``——搬家不改显隐状态。
- 未激活态：域页**只有一行**「启用语音对话」开关 + 重启生效说明，不放别的设置行
  （没激活的模块不摆半套设置：看着能用、点下去全不生效才是误导）。

**写回**：激活态调 ``voice_chat_page.apply_to_config()``（``voice_chat_*`` 平铺键；云密钥
进钥匙串不进 config）。未激活态**不直接写 config**：``feature_activation`` 的「下次启动」
集在整个设置窗里只有一份真值——功能页的 staged pending 集（``settings_features``），
本域只是那个开关的第二个界面：拨这里的开关立刻改功能页的 pending（卡片同步），落盘由
功能页的统一写回（``FeaturesPage.write_to_config``）完成——同一套语义：只加/删
``voice_chat``、盘上未知模块 ID 原样保留、没改动就一个字都不写；**绝不写任何
``voice_chat_*`` 配置键**（「不写回」守卫的语义不变）。

> 为什么不自己在保存时 ``config.set("feature_activation", ...)``：功能页的写回在
> ``_write_config`` 末尾、按它自己的 pending 集整值提交，两个写者会在同一张表上互相
> 覆盖（实测：本域写的 ``voice_chat`` 被功能页按构造期的 pending 抹掉）。

行键 ``voice_chat_activate`` **不是配置键**：``settings_default_marks`` 的「行键即顶层
键」回落查 ``Config._initial_data()`` 查不到它，整行不参与默认值标记/单项重置；保存链
只走本模块的 :func:`write_to_config`（对话框不按行键泛写），所以它永远不会被当配置键
写盘（``tests/test_feature_modules_gating.py`` 的「不写回」用例盯着这一点）。
"""

from __future__ import annotations

from PySide6.QtWidgets import QVBoxLayout, QWidget

from .feature_activation import is_active, pending_enabled
from .settings_widgets import SettingRow, SettingsSection, ToggleSwitch

#: 未激活态那一行的行键（**不是配置键**，见模块文档）。
ACTIVATE_ROW_KEY = "voice_chat_activate"
ACTIVATE_LABEL = "启用语音对话"
ACTIVATE_HINT = "开启后重启桌宠生效；全部设置项随之出现。"

#: 域页卡名：与侧栏域名一致（``settings_page_guide.SECTION_GUIDE`` 按标题给组描述）。
SECTION_TITLE = "语音对话"

#: 本域作用的模块 id（``features.FEATURES`` 里的键）。
FEATURE_ID = "voice_chat"


class VoiceChatDomain(QWidget):
    """「语音对话」域页：激活态挂语音对话页的行，未激活态只挂启用开关。"""

    def __init__(self, dialog):
        super().__init__(dialog)
        self.setObjectName("settingsDomainVoiceChat")
        self._dialog = dialog
        self._active = is_active(FEATURE_ID)
        #: 未激活态的启用行（激活态为 ``None``）。
        self.activate_row: SettingRow | None = None
        self.activate_toggle: ToggleSwitch | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(18)
        if self._active:
            rows = self._page_rows()
            if rows:
                layout.addWidget(SettingsSection(SECTION_TITLE, rows, self))
        else:
            self.activate_toggle = ToggleSwitch(self)
            # 初值取**盘上的「下次启动」集**（不是本次运行快照）：设置进程必须反映待
            # 生效状态；已勾但还没重启时开关就是开的，说明文字也照实写「重启后生效」。
            self.activate_toggle.setChecked(FEATURE_ID in pending_enabled(dialog.config))
            self.activate_row = SettingRow(
                ACTIVATE_ROW_KEY, ACTIVATE_LABEL, ACTIVATE_HINT, self.activate_toggle
            )
            layout.addWidget(SettingsSection(SECTION_TITLE, [self.activate_row], self))
        layout.addStretch(1)

    def bind_features_page(self, page) -> None:
        """与「功能」页接成**同一个开关**：两处改动都落在功能页的 pending 集上。

        两个入口若各存各的状态，同一次保存里两个写者会互相覆盖（功能页按它自己的
        pending 集整值提交）；所以这里不留第二份状态，只做双向显示同步。
        """
        if page is None or self.activate_toggle is None:
            return
        self.activate_toggle.setChecked(FEATURE_ID in page.pending())
        self.activate_toggle.toggled.connect(
            lambda checked: page.set_pending_feature(FEATURE_ID, checked))
        card_toggle = page.feature_toggle(FEATURE_ID)
        if card_toggle is not None:
            card_toggle.toggled.connect(self.activate_toggle.setChecked)

    def _page_rows(self) -> list[SettingRow]:
        """语音对话页的行（创建序 = 页内显示序）。页没构造 = 没有行。"""
        page = getattr(self._dialog, "voice_chat_page", None)
        if page is None:
            return []
        return list(page.rows.values())

    # ------------------------------------------------------------ 保存
    def write_to_config(self, config) -> None:
        """写回本域在本次保存里该写的东西（staged，不自己 save）。"""
        if not self._active:
            # 未激活态：pending 集由功能页在本次保存里统一写回（拨开关时已即时改它），
            # 这里再写一次就是把同一张表交给两个写者——不写。
            return
        page = getattr(self._dialog, "voice_chat_page", None)
        if page is not None:
            page.apply_to_config()


def build_domain(dialog) -> QWidget:
    """构造「语音对话」域页内容（由设置对话框调用；保存走对话框的统一写回）。"""
    return VoiceChatDomain(dialog)


def write_to_config(dialog, config) -> None:
    """对话框保存链入口：把域页的改动写给 ``config``（没有域页时静默跳过）。"""
    domain = getattr(dialog, "voice_chat_domain", None)
    if domain is not None:
        domain.write_to_config(config)
