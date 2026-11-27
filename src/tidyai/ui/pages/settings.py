"""Settings page — providers, privacy, safety and appearance.

Every change is applied immediately and persisted through :class:`ConfigStore`.
API keys never reach the JSON file: the password field talks to the secret
store (Windows Credential Manager in production, an in-memory fake in tests).
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QThreadPool
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    ColorPickerButton,
    ComboBox,
    DoubleSpinBox,
    FluentIcon,
    LineEdit,
    ListWidget,
    MessageBox,
    PasswordLineEdit,
    PushButton,
    SegmentedWidget,
    SpinBox,
    SwitchButton,
    TransparentPushButton,
)

from tidyai.ai import (
    AiAdvisor,
    Candidate,
    ProviderError,
    build_prompt,
    create_provider,
    sanitise_candidates,
)
from tidyai.core.config import (
    DEFAULT_BASE_URLS,
    DEFAULT_MODELS,
    PROVIDER_LABELS,
    AppConfig,
    default_config,
)
from tidyai.core.container import Services
from tidyai.core.i18n import configure, tr
from tidyai.safety import RiskLevel, SafetyPolicy
from tidyai.ui.theme import ACCENT_PRESETS, SPACE_M, SPACE_S, apply_theme
from tidyai.ui.widgets.cards import Card, Label, translated
from tidyai.ui.widgets.local_model import LocalModelCard
from tidyai.ui.widgets.ml_card import LocalMLCard
from tidyai.ui.widgets.page import Page
from tidyai.ui.widgets.payload_dialog import PayloadPreviewDialog
from tidyai.ui.widgets.workers import Worker

CLOUD_PROVIDERS = ("groq", "gemini", "openai", "anthropic")
#: The three choices shown first; a service is picked only for the last one.
AI_MODES = ("off", "local", "cloud")
_MODE_OF = {"mock": "off", "ollama": "local"}
THEME_ORDER = ("dark", "light", "system")
LANGUAGE_ORDER = ("uk", "en")

SAMPLE_CANDIDATES: tuple[Candidate, ...] = (
    Candidate(
        id="c_001",
        label="thumbcache_96.db",
        folder=r"C:\Users\<USER>\AppData\Local\Microsoft\Windows\Explorer",
        size_bytes=48 * 1024 * 1024,
        file_count=1,
        rule_risk=RiskLevel.SAFE,
        kind="junk",
    ),
    Candidate(
        id="c_002",
        label="wallet.dat",
        folder=r"C:\Users\<USER>\AppData\Roaming\Wallets",
        size_bytes=2 * 1024 * 1024,
        file_count=1,
        rule_risk=RiskLevel.REVIEW,
        kind="junk",
    ),
)


class SettingRow(QWidget):
    """Caption + description on the left, a Fluent control on the right."""

    def __init__(
        self,
        title_key: str,
        control: QWidget,
        *,
        description_key: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._title_key = title_key
        self._description_key = description_key
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACE_M)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        self.title_label = Label(title_key, "body", wrap=True)
        texts.addWidget(self.title_label)
        self.description_label: Label | None = None
        if description_key:
            self.description_label = Label(description_key, "caption", wrap=True)
            texts.addWidget(self.description_label)
        layout.addLayout(texts, 1)
        layout.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        self.control = control

    def retranslate(self) -> None:
        self.title_label.setText(tr(self._title_key))
        if self.description_label is not None:
            self.description_label.setText(tr(self._description_key))


class SettingsPage(Page):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__("settings.title", "settings.subtitle", max_width=1040, parent=parent)
        self.services = services
        self._rows: list[SettingRow] = []
        self._loading = False
        self._testing = False

        self._build_llm_section()
        self.model_card = LocalMLCard(self.services)
        self.body.addWidget(self.model_card)
        self._build_privacy_section()
        self._build_safety_section()
        self._build_appearance_section()
        self._build_footer()
        self._translate_switches()
        self._translate_suffixes()
        self._load_values()

    # -- construction ---------------------------------------------------
    def _card(self, title_key: str) -> tuple[Card, QVBoxLayout]:
        card = Card(padding=22)
        card.content.addWidget(Label(title_key, "heading"))
        card.content.addSpacing(SPACE_S)
        column = QVBoxLayout()
        column.setSpacing(SPACE_M)
        card.content.addLayout(column)
        self.body.addWidget(card)
        return card, column

    def _row(
        self,
        column: QVBoxLayout,
        title_key: str,
        control: QWidget,
        description_key: str = "",
    ) -> SettingRow:
        row = SettingRow(title_key, control, description_key=description_key)
        column.addWidget(row)
        self._rows.append(row)
        return row

    def _build_llm_section(self) -> None:
        _card, column = self._card("settings.llm")

        column.addWidget(Label("settings.ai_question", "body", wrap=True))
        self.mode_tabs = SegmentedWidget()
        for mode in AI_MODES:
            self.mode_tabs.addItem(
                routeKey=mode,
                text=tr(f"settings.mode_{mode}"),
                onClick=lambda _=False, value=mode: self.select_mode(value),
            )
        tabs = QHBoxLayout()
        tabs.addWidget(self.mode_tabs)
        tabs.addStretch(1)
        column.addLayout(tabs)
        self.key_status = Label(role="caption", wrap=True)
        column.addWidget(self.key_status)

        self.cloud_combo = ComboBox()
        for name in CLOUD_PROVIDERS:
            self.cloud_combo.addItem(PROVIDER_LABELS[name], userData=name)
        self.cloud_combo.setMinimumWidth(300)
        self.cloud_combo.currentIndexChanged.connect(self._on_cloud_changed)
        self.cloud_row = self._row(column, "settings.provider", self.cloud_combo)

        self.local_card = LocalModelCard(self.services)
        self.local_card.model_chosen.connect(self._use_local_model)
        column.addWidget(self.local_card)

        key_row = QWidget()
        key_layout = QHBoxLayout(key_row)
        key_layout.setContentsMargins(0, 0, 0, 0)
        key_layout.setSpacing(SPACE_S)
        self.key_edit = PasswordLineEdit()
        self.key_edit.setPlaceholderText(tr("settings.key_placeholder"))
        self.key_edit.setMinimumWidth(240)
        self.key_edit.returnPressed.connect(self.save_key)
        self.save_key_button = PushButton(tr("settings.save_key"))
        self.save_key_button.clicked.connect(self.save_key)
        key_layout.addWidget(self.key_edit, 1)
        key_layout.addWidget(self.save_key_button, 0)
        self.key_row = self._row(column, "settings.api_key", key_row, "settings.api_key_hint")

        actions = QHBoxLayout()
        actions.setSpacing(SPACE_S)
        self.test_button = PushButton(tr("settings.test_connection"))
        self.test_button.clicked.connect(self.test_connection)
        self.advanced_button = translated(
            TransparentPushButton(FluentIcon.SETTING, ""), "settings.advanced"
        )
        self.advanced_button.setCheckable(False)
        self.advanced_button.clicked.connect(self.toggle_advanced)
        actions.addWidget(self.test_button)
        actions.addWidget(self.advanced_button)
        actions.addStretch(1)
        column.addLayout(actions)
        self.llm_status = Label(role="caption", wrap=True)
        column.addWidget(self.llm_status)

        # Rarely needed settings, folded away until asked for.
        self.advanced = QWidget()
        self.advanced.setObjectName("transparent")
        more = QVBoxLayout(self.advanced)
        more.setContentsMargins(0, 0, 0, 0)
        more.setSpacing(SPACE_M)
        self.model_edit = LineEdit()
        self.model_edit.setMinimumWidth(300)
        self.model_edit.editingFinished.connect(self._persist)
        self.model_row = self._row(more, "settings.model", self.model_edit)

        self.base_url_edit = LineEdit()
        self.base_url_edit.setMinimumWidth(300)
        self.base_url_edit.setPlaceholderText("https://...")
        self.base_url_edit.editingFinished.connect(self._persist)
        self.url_row = self._row(more, "settings.base_url", self.base_url_edit)

        self.timeout_spin = DoubleSpinBox()
        self.timeout_spin.setRange(5.0, 300.0)
        self.timeout_spin.setDecimals(0)
        self.timeout_spin.setSingleStep(5.0)
        self.timeout_spin.setMinimumWidth(130)
        self.timeout_spin.valueChanged.connect(self._persist)
        self.timeout_row = self._row(more, "settings.timeout", self.timeout_spin)

        self.offline_switch = SwitchButton()
        self.offline_switch.checkedChanged.connect(self._on_offline_changed)
        self._row(more, "settings.offline_mode", self.offline_switch, "settings.offline_hint")

        self.preview_switch = SwitchButton()
        self.preview_switch.checkedChanged.connect(self._persist)
        self._row(more, "settings.always_preview", self.preview_switch)

        self.preview_button = PushButton(tr("settings.preview_payload"))
        self.preview_button.clicked.connect(self.show_payload)
        shown = QHBoxLayout()
        shown.addWidget(self.preview_button)
        shown.addStretch(1)
        more.addLayout(shown)
        self.advanced.setVisible(False)
        column.addWidget(self.advanced)

    def toggle_advanced(self) -> None:
        self.advanced.setVisible(self.advanced.isHidden())

    def _build_privacy_section(self) -> None:
        _card, column = self._card("settings.privacy")

        self.anonymize_switch = SwitchButton()
        self.anonymize_switch.checkedChanged.connect(self._persist)
        self._row(column, "settings.anonymize", self.anonymize_switch, "settings.anonymize_hint")

        self.folder_level_switch = SwitchButton()
        self.folder_level_switch.checkedChanged.connect(self._persist)
        self._row(
            column,
            "settings.folder_level",
            self.folder_level_switch,
            "settings.folder_level_hint",
        )

        self.startup_switch = SwitchButton()
        self.startup_switch.checkedChanged.connect(self._persist)
        self._row(column, "settings.send_startup", self.startup_switch)

        self.process_switch = SwitchButton()
        self.process_switch.checkedChanged.connect(self._persist)
        self._row(column, "settings.send_processes", self.process_switch)

        self.max_candidates_spin = SpinBox()
        self.max_candidates_spin.setRange(1, 500)
        self.max_candidates_spin.setMinimumWidth(130)
        self.max_candidates_spin.valueChanged.connect(self._persist)
        self._row(column, "settings.max_candidates", self.max_candidates_spin)

    def _build_safety_section(self) -> None:
        _card, column = self._card("settings.safety")

        self.permanent_switch = SwitchButton()
        self.permanent_switch.checkedChanged.connect(self._persist)
        self._row(
            column,
            "settings.permanent_delete",
            self.permanent_switch,
            "settings.permanent_warning",
        )

        self.restore_switch = SwitchButton()
        self.restore_switch.checkedChanged.connect(self._persist)
        self._row(column, "settings.restore_point", self.restore_switch)

        self.age_spin = SpinBox()
        self.age_spin.setRange(0, 3650)
        self.age_spin.setMinimumWidth(130)
        self.age_spin.valueChanged.connect(self._persist)
        self._row(column, "settings.min_age", self.age_spin)

        self.large_size_spin = SpinBox()
        self.large_size_spin.setRange(10, 100_000)
        self.large_size_spin.setMinimumWidth(130)
        self.large_size_spin.valueChanged.connect(self._persist)
        self._row(column, "settings.large_file_size", self.large_size_spin)

        column.addWidget(Label("settings.extra_roots", "body"))
        column.addWidget(Label("settings.extra_roots_hint", "caption", wrap=True))
        self.roots_list = ListWidget()
        column.addWidget(self.roots_list)
        roots_actions = QHBoxLayout()
        roots_actions.setSpacing(SPACE_S)
        self.add_root_button = PushButton(tr("settings.add_folder"))
        self.add_root_button.clicked.connect(self.add_root)
        self.remove_root_button = PushButton(tr("settings.remove_folder"))
        self.remove_root_button.clicked.connect(self.remove_root)
        roots_actions.addWidget(self.add_root_button)
        roots_actions.addWidget(self.remove_root_button)
        roots_actions.addStretch(1)
        column.addLayout(roots_actions)

        column.addWidget(Label("settings.search_roots", "body"))
        column.addWidget(Label("settings.search_roots_hint", "caption", wrap=True))
        self.search_list = ListWidget()
        column.addWidget(self.search_list)
        search_actions = QHBoxLayout()
        search_actions.setSpacing(SPACE_S)
        self.add_search_button = translated(PushButton(), "settings.add_folder")
        self.add_search_button.clicked.connect(self.add_search_root)
        self.remove_search_button = translated(PushButton(), "settings.remove_folder")
        self.remove_search_button.clicked.connect(self.remove_search_root)
        search_actions.addWidget(self.add_search_button)
        search_actions.addWidget(self.remove_search_button)
        search_actions.addStretch(1)
        column.addLayout(search_actions)

    def _build_appearance_section(self) -> None:
        _card, column = self._card("settings.appearance")

        self.theme_combo = ComboBox()
        for name in THEME_ORDER:
            self.theme_combo.addItem(tr(f"settings.theme_{name}"), userData=name)
        self.theme_combo.setMinimumWidth(180)
        self.theme_combo.currentIndexChanged.connect(self._on_theme_changed)
        self._row(column, "settings.theme", self.theme_combo)

        self.language_combo = ComboBox()
        for code in LANGUAGE_ORDER:
            self.language_combo.addItem("Українська" if code == "uk" else "English", userData=code)
        self.language_combo.setMinimumWidth(180)
        self.language_combo.currentIndexChanged.connect(self._on_language_changed)
        self._row(column, "settings.language", self.language_combo)

        self.accent_button = ColorPickerButton(
            QColor(self.services.config.ui.accent_color),
            tr("settings.accent"),
            enableAlpha=False,
        )
        self.accent_button.colorChanged.connect(self._on_accent_changed)
        accents = QWidget()
        swatches = QHBoxLayout(accents)
        swatches.setContentsMargins(0, 0, 0, 0)
        swatches.setSpacing(SPACE_S)
        for value in ACCENT_PRESETS:
            swatch = QPushButton()
            swatch.setFixedSize(26, 26)
            swatch.setCursor(Qt.CursorShape.PointingHandCursor)
            swatch.setToolTip(value)
            swatch.setAccessibleName(value)
            swatch.setStyleSheet(
                f"QPushButton {{ background: {value}; border: none; border-radius: 13px; }}"
                "QPushButton:hover, QPushButton:focus { border: 2px solid white; }"
            )
            swatch.clicked.connect(lambda _=False, chosen=value: self.set_accent(chosen))
            swatches.addWidget(swatch)
        swatches.addWidget(self.accent_button)
        self._row(column, "settings.accent", accents)

        self.animations_switch = SwitchButton()
        self.animations_switch.checkedChanged.connect(self._persist)
        self._row(column, "settings.animations", self.animations_switch)

    def _build_footer(self) -> None:
        footer = QHBoxLayout()
        footer.setSpacing(SPACE_S)
        self.saved_label = Label(role="accent")
        self.reset_button = PushButton(tr("settings.reset_defaults"))
        self.reset_button.clicked.connect(self.reset_defaults)
        footer.addWidget(self.saved_label, 1)
        footer.addWidget(self.reset_button, 0)
        self.body.addLayout(footer)
        self.body.addStretch(1)

    # -- state ----------------------------------------------------------
    @property
    def config(self) -> AppConfig:
        return self.services.config

    def _load_values(self) -> None:
        self._loading = True
        try:
            llm = self.config.llm
            privacy = self.config.privacy
            safety = self.config.safety
            ui = self.config.ui
            if llm.provider in CLOUD_PROVIDERS:
                self.cloud_combo.setCurrentIndex(CLOUD_PROVIDERS.index(llm.provider))
            self.model_edit.setText(llm.model)
            self.base_url_edit.setText(llm.base_url)
            self.timeout_spin.setValue(llm.timeout_s)
            self.offline_switch.setChecked(llm.offline_mode)
            self.preview_switch.setChecked(llm.always_preview)
            self.anonymize_switch.setChecked(privacy.anonymize_user)
            self.folder_level_switch.setChecked(privacy.folder_level_only)
            self.startup_switch.setChecked(privacy.send_startup_entries)
            self.process_switch.setChecked(privacy.send_processes)
            self.max_candidates_spin.setValue(privacy.max_candidates)
            self.permanent_switch.setChecked(safety.permanent_delete)
            self.restore_switch.setChecked(safety.require_restore_point)
            self.age_spin.setValue(safety.large_file_min_age_days)
            self.large_size_spin.setValue(safety.large_file_min_mb)
            self.roots_list.clear()
            for root in safety.extra_allowlist_roots:
                self.roots_list.addItem(QListWidgetItem(root))
            self.search_list.clear()
            for root in safety.large_file_roots:
                self.search_list.addItem(QListWidgetItem(root))
            self.theme_combo.setCurrentIndex(self._index_of(THEME_ORDER, ui.theme))
            self.language_combo.setCurrentIndex(self._index_of(LANGUAGE_ORDER, ui.language))
            self.animations_switch.setChecked(ui.animations)
            self._refresh_key_status()
            self._update_provider_enabled()
            self._fit_lists()
        finally:
            self._loading = False

    @staticmethod
    def _index_of(order: tuple[str, ...], value: str) -> int:
        return order.index(value) if value in order else 0

    @staticmethod
    def _combo_value(combo: ComboBox, fallback: str) -> str:
        data = combo.currentData()
        return str(data) if data else fallback

    def _refresh_key_status(self) -> None:
        provider = self.config.llm.provider
        if provider == "mock":
            self.key_status.setText(tr("settings.provider_mock_hint"))
        elif provider == "ollama":
            self.key_status.setText(tr("local.no_key"))
        elif self.services.store.has_api_key(provider):
            self.key_status.setText(tr("settings.saved_key_hint", provider=provider))
        else:
            self.key_status.setText(tr("settings.no_key_hint", provider=provider))

    def _update_provider_enabled(self) -> None:
        provider = self.config.llm.provider
        mode = _MODE_OF.get(provider, "cloud")
        self.mode_tabs.setCurrentItem(mode)
        for widget in (self.key_edit, self.save_key_button):
            widget.setEnabled(mode == "cloud")
        for widget in (self.cloud_row, self.key_row):
            widget.setVisible(mode == "cloud")
        for widget in (self.model_row, self.url_row, self.timeout_row, self.test_button):
            widget.setVisible(mode != "off")
        self.local_card.setVisible(mode == "local")

    def _use_local_model(self, model: str) -> None:
        self.model_edit.setText(model)
        self._persist()

    def on_shown(self) -> None:
        self.model_card.refresh()
        # The preview dialog can switch this off from another page.
        self._loading = True
        self.preview_switch.setChecked(self.config.llm.always_preview)
        self._loading = False
        if self.config.llm.provider == "ollama":
            self.local_card.refresh()

    # -- persistence ----------------------------------------------------
    def _persist(self) -> None:
        if self._loading:
            return
        llm = self.config.llm
        privacy = self.config.privacy
        safety = self.config.safety
        ui = self.config.ui

        llm.model = self.model_edit.text().strip() or DEFAULT_MODELS[llm.provider]
        llm.base_url = self.base_url_edit.text().strip()
        llm.timeout_s = float(self.timeout_spin.value())
        llm.offline_mode = self.offline_switch.isChecked()
        llm.always_preview = self.preview_switch.isChecked()

        privacy.anonymize_user = self.anonymize_switch.isChecked()
        privacy.folder_level_only = self.folder_level_switch.isChecked()
        privacy.send_startup_entries = self.startup_switch.isChecked()
        privacy.send_processes = self.process_switch.isChecked()
        privacy.max_candidates = int(self.max_candidates_spin.value())

        safety.permanent_delete = self.permanent_switch.isChecked()
        safety.require_restore_point = self.restore_switch.isChecked()
        safety.large_file_min_age_days = int(self.age_spin.value())
        safety.large_file_min_mb = int(self.large_size_spin.value())

        ui.theme = self._combo_value(self.theme_combo, ui.theme)  # type: ignore[assignment]
        ui.language = self._combo_value(self.language_combo, ui.language)  # type: ignore[assignment]
        ui.animations = self.animations_switch.isChecked()

        self.services.save()
        self._flash_saved()

    def _flash_saved(self) -> None:
        self._fit_lists()
        self.saved_label.setText(tr("settings.saved"))

    # -- actions --------------------------------------------------------
    def select_mode(self, mode: str) -> None:
        """No model, a model on this PC, or an internet service."""
        if mode == _MODE_OF.get(self.config.llm.provider, "cloud"):
            return
        cloud = self._combo_value(self.cloud_combo, CLOUD_PROVIDERS[0])
        self.set_provider({"off": "mock", "local": "ollama"}.get(mode, cloud))

    def _on_cloud_changed(self) -> None:
        if not self._loading:
            self.set_provider(self._combo_value(self.cloud_combo, CLOUD_PROVIDERS[0]))

    def set_provider(self, provider: str) -> None:
        llm = self.config.llm
        llm.provider = provider  # type: ignore[assignment]
        llm.model = DEFAULT_MODELS.get(provider, llm.model)
        llm.base_url = DEFAULT_BASE_URLS.get(provider, "")
        llm.offline_mode = provider in ("mock", "ollama")
        self.model_edit.setText(llm.model)
        self.base_url_edit.setText(llm.base_url)
        self._loading = True
        try:
            self.offline_switch.setChecked(llm.offline_mode)
        finally:
            self._loading = False
        self._update_provider_enabled()
        self._refresh_key_status()
        self.services.save()
        self._flash_saved()
        if provider == "ollama":
            self.local_card.refresh()

    def _on_offline_changed(self) -> None:
        if self._loading:
            return
        self.config.llm.offline_mode = self.offline_switch.isChecked()
        self.services.save()
        self._flash_saved()

    def _on_theme_changed(self) -> None:
        if self._loading:
            return
        self.config.ui.theme = self._combo_value(self.theme_combo, "dark")  # type: ignore[assignment]
        apply_theme(self.config)
        self.services.save()
        self._flash_saved()

    def _on_language_changed(self) -> None:
        if self._loading:
            return
        language = self._combo_value(self.language_combo, "uk")
        self.config.ui.language = language  # type: ignore[assignment]
        configure(language)  # type: ignore[arg-type]
        self.services.save()
        window = self.window()
        if hasattr(window, "retranslate"):
            window.retranslate()  # type: ignore[operator]
        self._flash_saved()

    def _on_accent_changed(self, color: QColor) -> None:
        self.config.ui.accent_color = color.name().upper()
        apply_theme(self.config)
        self.services.save()
        self._flash_saved()

    def save_key(self) -> None:
        provider = self.config.llm.provider
        if provider in ("mock", "ollama"):
            return
        key = self.key_edit.text().strip()
        if not key:
            self.info("warning", tr("settings.key_missing"))
            return
        self.services.store.set_api_key(provider, key)
        self.key_edit.clear()
        self._refresh_key_status()
        self.info("success", tr("settings.key_saved"))

    def test_connection(self) -> None:
        if self._testing:
            return
        llm = self.config.llm
        key = self.services.store.get_api_key(llm.provider)
        try:
            provider = create_provider(llm, key)
        except Exception as exc:
            self.llm_status.setText(tr("settings.connection_fail", error=str(exc)))
            return
        self._testing = True
        self.test_button.setEnabled(False)
        self.test_button.setText(tr("settings.testing"))
        self.llm_status.setText(tr("settings.testing"))
        prompt = build_prompt(SAMPLE_CANDIDATES, language=self.config.ui.language)

        def probe() -> object:
            try:
                completion = provider.complete(prompt)
            except ProviderError as exc:
                return exc
            close = getattr(provider, "close", None)
            if callable(close):
                close()
            return completion

        worker = Worker(probe)
        worker.signals.finished.connect(self._on_probe_finished)
        worker.signals.failed.connect(self._on_probe_failed)
        QThreadPool.globalInstance().start(worker)

    def _reset_test_button(self) -> None:
        self._testing = False
        self.test_button.setEnabled(True)
        self.test_button.setText(tr("settings.test_connection"))

    def _on_probe_finished(self, result: object) -> None:
        self._reset_test_button()
        if isinstance(result, ProviderError):
            self._on_probe_failed(str(result))
            return
        latency = int(getattr(result, "latency_ms", 0) or 0)
        self.llm_status.setText(tr("settings.connection_ok", latency=latency))
        self.info("success", tr("settings.connection_ok", latency=latency))

    def _on_probe_failed(self, message: str) -> None:
        self._reset_test_button()
        self.llm_status.setText(tr("settings.connection_fail", error=message))
        self.info("error", tr("settings.connection_fail", error=message))

    def show_payload(self) -> None:
        privacy = self.config.privacy
        candidates = sanitise_candidates(SAMPLE_CANDIDATES, privacy)
        prompt = build_prompt(
            candidates,
            language=self.config.ui.language,
            task="junk",
        )
        dialog = PayloadPreviewDialog(prompt, self.window())
        dialog.exec()
        dialog.deleteLater()

    def add_root(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, tr("settings.add_folder"))
        if not folder:
            return
        existing = {self.roots_list.item(index).text() for index in range(self.roots_list.count())}
        if folder in existing:
            return
        try:
            policy = SafetyPolicy()
            decision = policy.add_user_root(folder)
            if not decision.accepted:
                self.info("error", tr("settings.folder_rejected", reason=decision.reason))
                return
        except Exception as exc:  # pragma: no cover - defensive
            self.info("error", str(exc))
            return
        self.roots_list.addItem(QListWidgetItem(folder))
        self.config.safety.extra_allowlist_roots = [
            self.roots_list.item(index).text() for index in range(self.roots_list.count())
        ]
        self.services.save()
        self._flash_saved()

    def remove_root(self) -> None:
        row = self.roots_list.currentRow()
        if row < 0:
            return
        self.roots_list.takeItem(row)
        self.config.safety.extra_allowlist_roots = [
            self.roots_list.item(index).text() for index in range(self.roots_list.count())
        ]
        self.services.save()
        self._flash_saved()

    def set_accent(self, value: str) -> None:
        self.accent_button.setColor(QColor(value))
        self._on_accent_changed(QColor(value))

    def add_search_root(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, tr("settings.add_folder"))
        if not folder or folder in self._search_roots():
            return
        decision = SafetyPolicy().add_user_root(folder)
        if not decision.accepted:
            self.info("error", tr("settings.folder_rejected", reason=decision.reason))
            return
        self.search_list.addItem(QListWidgetItem(folder))
        self._save_search_roots()

    def remove_search_root(self) -> None:
        row = self.search_list.currentRow()
        if row >= 0:
            self.search_list.takeItem(row)
            self._save_search_roots()

    def _search_roots(self) -> list[str]:
        return [self.search_list.item(i).text() for i in range(self.search_list.count())]

    def _save_search_roots(self) -> None:
        roots = self._search_roots()
        self.config.safety.large_file_roots = roots
        self.config.safety.duplicate_roots = list(roots)
        self.services.save()
        self._flash_saved()

    def reset_defaults(self) -> None:
        box = MessageBox(tr("settings.reset_defaults"), tr("settings.reset_confirm"), self.window())
        if not box.exec():
            return
        self.services.store.save(default_config())
        self._load_values()
        apply_theme(self.config)
        configure(self.config.ui.language)
        window = self.window()
        if hasattr(window, "retranslate"):
            window.retranslate()  # type: ignore[operator]
        self._flash_saved()

    # -- misc -----------------------------------------------------------
    def advisor(self) -> AiAdvisor:
        return self.services.get_advisor()

    def _fit_lists(self) -> None:
        """Folder lists are only as tall as their content; empty ones vanish."""
        for folders, remove in (
            (self.roots_list, self.remove_root_button),
            (self.search_list, self.remove_search_button),
        ):
            count = folders.count()
            folders.setVisible(count > 0)
            remove.setVisible(count > 0)
            if count:
                folders.setFixedHeight(min(count, 6) * max(36, folders.sizeHintForRow(0)) + 12)

    def _translate_suffixes(self) -> None:
        self.timeout_spin.setSuffix(f" {tr('settings.unit_seconds')}")
        self.age_spin.setSuffix(f" {tr('settings.unit_days')}")
        self.large_size_spin.setSuffix(f" {tr('settings.unit_megabytes')}")

    def _translate_switches(self) -> None:
        for switch in self.findChildren(SwitchButton):
            switch.setOnText(tr("common.enabled"))
            switch.setOffText(tr("common.disabled"))
            switch.label.setText(switch.onText if switch.isChecked() else switch.offText)

    def retranslate(self) -> None:
        super().retranslate()
        self._translate_switches()
        self._translate_suffixes()
        self.local_card.retranslate()
        self.model_card.retranslate()
        self.key_edit.setPlaceholderText(tr("settings.key_placeholder"))
        self.save_key_button.setText(tr("settings.save_key"))
        self.test_button.setText(tr("settings.test_connection"))
        self.preview_button.setText(tr("settings.preview_payload"))
        self.add_root_button.setText(tr("settings.add_folder"))
        self.remove_root_button.setText(tr("settings.remove_folder"))
        self.reset_button.setText(tr("settings.reset_defaults"))
        for mode in AI_MODES:
            self.mode_tabs.widget(mode).setText(tr(f"settings.mode_{mode}"))
        for index, name in enumerate(THEME_ORDER):
            self.theme_combo.setItemText(index, tr(f"settings.theme_{name}"))
        self._refresh_key_status()
        self._flash_saved()
