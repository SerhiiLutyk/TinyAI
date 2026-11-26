"""Programs page: what is installed, advice about each and its uninstaller."""

from __future__ import annotations

from datetime import date
from typing import cast

from loguru import logger
from PySide6.QtCore import Qt, QThreadPool
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    ComboBox,
    FluentIcon,
    LineEdit,
    MessageBox,
    PrimaryPushButton,
    PrimaryToolButton,
    PushButton,
    ScrollArea,
    SearchLineEdit,
    TreeWidget,
)

from tidyai.actions.uninstall import AppsService, app_facts, app_note
from tidyai.ai.advisor import FileAnswer
from tidyai.ai.plan import build_explain_prompt
from tidyai.core.container import Services
from tidyai.core.i18n import tr
from tidyai.core.utils import format_bytes
from tidyai.safety import is_admin
from tidyai.system.apps import InstalledApp
from tidyai.ui.theme import SPACE_M, SPACE_S
from tidyai.ui.widgets.cards import Card, Label, RiskBadge, translated
from tidyai.ui.widgets.page import Page, align_headers
from tidyai.ui.widgets.payload_dialog import confirm_payload
from tidyai.ui.widgets.workers import Worker

SORTS = ("size", "name", "date")
COLUMNS = ("apps.col_name", "apps.col_publisher", "cleaner.col_size", "apps.col_date")
#: Page width below which the publisher column is hidden.
NARROW = 1150
_ID_ROLE = Qt.ItemDataRole.UserRole


class AppsPage(Page):
    def __init__(self, services: Services, parent: QWidget | None = None) -> None:
        super().__init__("apps.title", "apps.subtitle", scroll=False, parent=parent)
        self.services = services
        self.service = cast(AppsService, services.apps) or AppsService(
            services.db, admin_checker=services.admin_checker or is_admin
        )
        self.apps: list[InstalledApp] = []
        self.current: InstalledApp | None = None
        self._loaded = False
        self._loading = False
        self._launched = False
        self._asking: set[str] = set()
        self._answers: dict[str, tuple[str, FileAnswer]] = {}
        self._build_ui()
        self._show_current()

    # -- UI -----------------------------------------------------------------
    def _build_ui(self) -> None:
        self.refresh_button = translated(PushButton(FluentIcon.SYNC, ""), "apps.refresh")
        self.refresh_button.clicked.connect(self.refresh)
        self.settings_button = translated(
            PushButton(FluentIcon.SETTING, ""), "apps.windows_settings"
        )
        self.settings_button.clicked.connect(self.open_settings)
        self.add_header_action(self.settings_button)
        self.add_header_action(self.refresh_button)

        bar = QHBoxLayout()
        bar.setSpacing(SPACE_S)
        self.search = SearchLineEdit()
        self.search.setPlaceholderText(tr("apps.search"))
        self.search.textChanged.connect(lambda _: self._fill())
        bar.addWidget(self.search, 1)
        self.sort = ComboBox()
        for key in SORTS:
            self.sort.addItem(tr(f"apps.sort_{key}"), userData=key)
        self.sort.setMinimumWidth(190)
        self.sort.currentIndexChanged.connect(lambda _: self._fill())
        bar.addWidget(self.sort)
        self.body.addLayout(bar)
        self.summary = Label(role="caption", wrap=True)
        self.body.addWidget(self.summary)

        columns = QHBoxLayout()
        columns.setSpacing(SPACE_M)
        table_card = Card(padding=8)
        self.tree = TreeWidget()
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setColumnCount(len(COLUMNS))
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column, width in ((1, 170), (2, 100), (3, 110)):
            self.tree.setColumnWidth(column, width)
        self._set_headers()
        self.tree.currentItemChanged.connect(self._on_selected)
        table_card.content.addWidget(self.tree)
        columns.addWidget(table_card, 1)
        columns.addWidget(self._build_details())
        self.body.addLayout(columns, 1)

    def _build_details(self) -> QWidget:
        card = Card(padding=18)
        card.setFixedWidth(340)
        card.content.setSpacing(SPACE_S)
        self.name_label = Label(role="heading", wrap=True)
        card.content.addWidget(self.name_label)
        self.meta_label = Label(role="caption", wrap=True)
        self.meta_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        card.content.addWidget(self.meta_label)

        scroll = ScrollArea()
        scroll.setObjectName("pageScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.viewport().setAutoFillBackground(False)
        holder = QWidget()
        holder.setObjectName("transparent")
        body = QVBoxLayout(holder)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(SPACE_S)
        badge_row = QHBoxLayout()
        self.badge = RiskBadge("review")
        badge_row.addWidget(self.badge)
        badge_row.addStretch(1)
        body.addLayout(badge_row)
        self.note_label = Label(role="body", wrap=True)
        body.addWidget(self.note_label)
        self.answer_card = Card(padding=12, name="inset")
        self.question_label = Label(role="accent", wrap=True)
        self.answer_card.content.addWidget(self.question_label)
        answer_row = QHBoxLayout()
        self.answer_badge = RiskBadge("review")
        answer_row.addWidget(self.answer_badge)
        answer_row.addStretch(1)
        self.answer_card.content.addLayout(answer_row)
        self.answer_label = Label(role="muted", wrap=True)
        self.answer_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.answer_card.content.addWidget(self.answer_label)
        body.addWidget(self.answer_card)
        body.addStretch(1)
        scroll.setWidget(holder)
        holder.setAutoFillBackground(False)
        card.content.addWidget(scroll, 1)

        self.ask_button = translated(PushButton(FluentIcon.ROBOT, ""), "apps.ask_needed")
        self.ask_button.clicked.connect(lambda: self.ask(tr("apps.question")))
        card.content.addWidget(self.ask_button)
        row = QHBoxLayout()
        self.input = LineEdit()
        self.input.setMaxLength(500)
        self.input.setPlaceholderText(tr("apps.ask_placeholder"))
        self.input.returnPressed.connect(lambda: self.ask(self.input.text()))
        self.send_button = PrimaryToolButton(FluentIcon.SEND)
        self.send_button.setFixedSize(40, 33)
        self.send_button.clicked.connect(lambda: self.ask(self.input.text()))
        row.addWidget(self.input, 1)
        row.addWidget(self.send_button)
        card.content.addLayout(row)
        card.content.addSpacing(SPACE_S)
        self.blocked_label = Label(role="caption", wrap=True)
        card.content.addWidget(self.blocked_label)
        self.uninstall_button = translated(
            PrimaryPushButton(FluentIcon.DELETE, ""), "apps.uninstall"
        )
        self.uninstall_button.setMinimumHeight(40)
        self.uninstall_button.clicked.connect(self.uninstall_current)
        card.content.addWidget(self.uninstall_button)
        return card

    def _set_headers(self) -> None:
        self.tree.setHeaderLabels([tr(key) for key in COLUMNS])
        align_headers(self.tree)

    def resizeEvent(self, event: object) -> None:
        super().resizeEvent(event)  # type: ignore[arg-type]
        self.tree.setColumnHidden(1, self.width() < NARROW)

    # -- list -----------------------------------------------------------------
    def on_shown(self) -> None:
        # Loaded on first use, and again after an uninstaller was started.
        if not self._loaded or self._launched:
            self.refresh()

    def refresh(self) -> None:
        if self._loading:
            return
        self._loading = True
        self._launched = False
        self.refresh_button.setEnabled(False)
        self.summary.setText(tr("apps.loading"))
        worker = Worker(self.service.apps)
        worker.signals.finished.connect(self._on_loaded)
        worker.signals.failed.connect(self._on_load_failed)
        QThreadPool.globalInstance().start(worker)

    def refresh_action(self) -> None:
        self.refresh()

    def _on_loaded(self, payload: object) -> None:
        self.apps = cast(list[InstalledApp], payload)
        self._loading = False
        self._loaded = True
        self.refresh_button.setEnabled(True)
        self._fill()

    def _on_load_failed(self, message: str) -> None:
        self._loading = False
        self.refresh_button.setEnabled(True)
        self.summary.setText(message)

    def visible_apps(self) -> list[InstalledApp]:
        words = self.search.text().lower().split()
        found = [
            app
            for app in self.apps
            if all(word in f"{app.name} {app.publisher}".lower() for word in words)
        ]
        order = self.sort.currentData()
        if order == "size":
            found.sort(key=lambda app: (-app.size_bytes, app.name.lower()))
        elif order == "date":
            found.sort(key=lambda app: app.installed or date.min, reverse=True)
        else:
            found.sort(key=lambda app: app.name.lower())
        return found

    def _fill(self) -> None:
        selected = self.current.id if self.current else ""
        found = self.visible_apps()
        self.tree.blockSignals(True)
        self.tree.clear()
        keep: QTreeWidgetItem | None = None
        for app in found:
            item = QTreeWidgetItem(
                [
                    app.name,
                    app.publisher,
                    format_bytes(app.size_bytes) if app.size_bytes else "—",
                    app.installed.strftime("%d.%m.%Y") if app.installed else "—",
                ]
            )
            item.setToolTip(0, app.name)
            item.setToolTip(1, app.publisher)
            item.setData(0, _ID_ROLE, app.id)
            self.tree.addTopLevelItem(item)
            if app.id == selected:
                keep = item
        if keep is not None:
            self.tree.setCurrentItem(keep)
        self.tree.blockSignals(False)
        # A program that vanished (uninstalled or filtered out) is deselected.
        self.current = next((app for app in found if app.id == selected), None)
        total = sum(app.size_bytes for app in found)
        self.summary.setText(
            tr("apps.summary", count=len(found), size=format_bytes(total)) if self._loaded else ""
        )
        self._show_current()

    def select(self, app_id: str) -> None:
        for row in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(row)
            if item.data(0, _ID_ROLE) == app_id:
                self.tree.setCurrentItem(item)
                return

    def _on_selected(self, item: QTreeWidgetItem | None, _previous: object = None) -> None:
        app_id = item.data(0, _ID_ROLE) if item else ""
        self.current = next((app for app in self.apps if app.id == app_id), None)
        self._show_current()

    # -- details --------------------------------------------------------------
    def _show_current(self) -> None:
        app = self.current
        for widget in (self.badge, self.meta_label, self.note_label):
            widget.setVisible(app is not None)
        if app is None:
            self.name_label.setText(tr("apps.pick"))
            self.blocked_label.setText("")
        else:
            self.name_label.setText(app.name)
            facts = [
                app.publisher,
                tr("apps.version", version=app.version) if app.version else "",
                format_bytes(app.size_bytes) if app.size_bytes else tr("apps.size_unknown"),
                app.location,
            ]
            self.meta_label.setText("\n".join(fact for fact in facts if fact))
            risk, note = app_note(app, self.services.config.ui.language)
            self.badge.set_risk(risk.value)
            self.note_label.setText(note)
            reason = self.service.check(app).reason
            self.blocked_label.setText(tr(f"apps.blocked_{reason}") if reason else "")
        answer = self._answers.get(app.id) if app else None
        self.answer_card.setVisible(answer is not None)
        if answer is not None:
            question, reply = answer
            self.question_label.setText(question)
            self.answer_badge.set_risk(reply.risk)
            text = reply.text
            if reply.error:
                text = f"{text}\n\n({tr('errors.llm_failed')})"
            self.answer_label.setText(text)
        self._update_buttons()

    def _update_buttons(self) -> None:
        app = self.current
        busy = app is not None and app.id in self._asking
        self.ask_button.setEnabled(app is not None and not busy)
        self.ask_button.setText(tr("assistant.thinking" if busy else "apps.ask_needed"))
        self.input.setEnabled(app is not None)
        self.send_button.setEnabled(app is not None and not busy)
        allowed = app is not None and self.service.check(app).allowed
        self.uninstall_button.setEnabled(allowed)

    # -- assistant ------------------------------------------------------------
    def ask(self, question: str) -> None:
        app, question = self.current, question.strip()
        if app is None or not question or app.id in self._asking:
            return
        advisor = self.services.get_advisor()
        language = self.services.config.ui.language
        facts = app_facts(app, language)
        if self.services.config.llm.always_preview and not advisor.offline:
            prompt = build_explain_prompt(facts, question, language=language)
            if not confirm_payload(prompt, self.window(), self.services):
                return
        self.input.clear()
        self._asking.add(app.id)
        self._update_buttons()
        app_id = app.id
        worker = Worker(
            lambda: (app_id, question, advisor.explain(facts, question, language=language))
        )
        worker.signals.finished.connect(self._on_answer)
        worker.signals.failed.connect(self._on_answer_failed)
        QThreadPool.globalInstance().start(worker)

    def _on_answer(self, payload: object) -> None:
        app_id, question, answer = cast(tuple[str, str, FileAnswer], payload)
        self._asking.discard(app_id)
        self._answers[app_id] = (question, answer)
        self._show_current()

    def _on_answer_failed(self, message: str) -> None:
        logger.debug("Program question failed: {}", message)
        self._asking.clear()
        self._update_buttons()
        self.info("error", tr("assistant.error"))

    # -- uninstall ------------------------------------------------------------
    def uninstall_current(self) -> None:
        app = self.current
        if app is None or not self.service.check(app).allowed:
            return
        box = MessageBox(
            tr("apps.confirm_title", name=app.name), tr("apps.confirm_text"), self.window()
        )
        box.yesButton.setText(tr("apps.confirm_yes"))
        box.cancelButton.setText(tr("common.cancel"))
        if not box.exec():
            return
        status = self.service.uninstall(app)
        if status == "started":
            self._launched = True
            self.info("success", tr("apps.started"))
        elif status == "cancelled":
            self.info("warning", tr("apps.cancelled"))
        else:
            self.info("error", tr("apps.failed"))

    def open_settings(self) -> None:
        if not self.service.open_windows_settings():
            self.info("error", tr("apps.failed"))

    def retranslate(self) -> None:
        super().retranslate()
        self._set_headers()
        self.search.setPlaceholderText(tr("apps.search"))
        self.input.setPlaceholderText(tr("apps.ask_placeholder"))
        for index, key in enumerate(SORTS):
            self.sort.setItemText(index, tr(f"apps.sort_{key}"))
        self._fill()
