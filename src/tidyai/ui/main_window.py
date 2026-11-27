"""Main Fluent window with the left navigation rail."""

from __future__ import annotations

from loguru import logger
from PySide6.QtCore import QEvent, QTimer
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWidgets import QApplication
from qfluentwidgets import FluentIcon, FluentWindow, NavigationItemPosition, qconfig

from tidyai.core.container import Services
from tidyai.core.i18n import tr
from tidyai.core.process import spawn_self
from tidyai.launch import MINI_FLAG
from tidyai.ui.icons import app_icon
from tidyai.ui.memory_monitor import MemoryMonitor
from tidyai.ui.memory_text import describe
from tidyai.ui.pages.about import AboutPage
from tidyai.ui.pages.analyzer import AnalyzerPage
from tidyai.ui.pages.apps import AppsPage
from tidyai.ui.pages.assistant import AssistantPage
from tidyai.ui.pages.cleaner import CleanerPage
from tidyai.ui.pages.dashboard import DashboardPage
from tidyai.ui.pages.history import HistoryPage
from tidyai.ui.pages.memory import MemoryPage
from tidyai.ui.pages.optimizer import OptimizerPage
from tidyai.ui.pages.settings import SettingsPage
from tidyai.ui.shortcuts import (
    encode_geometry,
    install_shortcuts,
    restore_geometry,
)
from tidyai.ui.theme import refresh_stylesheet
from tidyai.ui.tray import GlobalHotkey, MemoryTray

#: Window width from which the navigation rail shows its labels.
WIDE_WINDOW = 1180


class MainWindow(FluentWindow):
    """Top-level window.  Owns the page instances and the navigation rail."""

    def __init__(self, services: Services, *, parent=None) -> None:
        super().__init__(parent)
        self.services = services
        self.setWindowTitle("TidyAI")
        self.setWindowIcon(app_icon())
        self.resize(1260, 840)
        self.setMinimumSize(1000, 650)

        self.dashboard_page = DashboardPage(services)
        self.cleaner_page = CleanerPage(services)
        self.analyzer_page = AnalyzerPage(services)
        self.apps_page = AppsPage(services)
        self.memory_monitor = MemoryMonitor(services, self)
        self.memory_page = MemoryPage(services, self.memory_monitor)
        self.tray: MemoryTray | None = None
        self.hotkey = GlobalHotkey(lambda: self.memory_monitor.clean("hotkey"))
        self._exiting = False
        self._hotkey_wanted = False
        self.optimizer_page = OptimizerPage(services)
        self.assistant_page = AssistantPage(services)
        self.history_page = HistoryPage(services)
        self.settings_page = SettingsPage(services)
        self.about_page = AboutPage(services)

        self.addSubInterface(self.dashboard_page, FluentIcon.HOME, tr("nav.dashboard"))
        self._menu_headers: dict[str, object] = {}
        self._menu_group("space")
        self.addSubInterface(self.cleaner_page, FluentIcon.BROOM, tr("nav.cleaner"))
        self.addSubInterface(self.analyzer_page, FluentIcon.PIE_SINGLE, tr("nav.analyzer"))
        self.addSubInterface(self.apps_page, FluentIcon.APPLICATION, tr("nav.apps"))
        self._menu_group("speed")
        self.addSubInterface(self.optimizer_page, FluentIcon.SPEED_HIGH, tr("nav.optimizer"))
        self.addSubInterface(self.memory_page, FluentIcon.TILES, tr("nav.memory"))
        self._menu_group("more")
        self.addSubInterface(self.assistant_page, FluentIcon.ROBOT, tr("nav.assistant"))
        self.addSubInterface(self.history_page, FluentIcon.HISTORY, tr("nav.history"))
        self.addSubInterface(self.settings_page, FluentIcon.SETTING, tr("nav.settings"))
        self.addSubInterface(
            self.about_page,
            FluentIcon.INFO,
            tr("nav.about"),
            NavigationItemPosition.BOTTOM,
        )

        self.navigationInterface.setExpandWidth(228)
        self.navigationInterface.setMinimumExpandWidth(WIDE_WINDOW)
        self._rail_wide: bool | None = None
        self._sync_rail()
        self.stackedWidget.setContentsMargins(0, 0, 0, 0)
        self.stackedWidget.currentChanged.connect(self._on_page_changed)
        services.bus.subscribe("navigate", self._handle_navigate)

        # A flat, designed background reads better than Mica behind the cards.
        self.setMicaEffectEnabled(False)
        self.setCustomBackgroundColor(QColor("#F3F5F9"), QColor("#0E1116"))
        qconfig.themeChangedFinished.connect(refresh_stylesheet)

        self._center_on_screen()
        self._pages = {
            "dashboard": self.dashboard_page,
            "cleaner": self.cleaner_page,
            "analyzer": self.analyzer_page,
            "optimizer": self.optimizer_page,
            "memory": self.memory_page,
            "apps": self.apps_page,
            "assistant": self.assistant_page,
            "history": self.history_page,
            "settings": self.settings_page,
            "about": self.about_page,
        }
        install_shortcuts(self)
        self.memory_page.on_integration_changed = self.apply_background_settings
        self.memory_page.on_to_tray = self.to_tray
        self.memory_monitor.updated.connect(self._on_memory)
        self.memory_monitor.cleaned.connect(self._on_memory_cleaned)
        self.apply_background_settings()
        self.memory_monitor.start()
        self._restore_session()
        self.dashboard_page.on_shown()

    # ------------------------------------------------------------------
    # -- background: tray icon and hotkey ---------------------------------
    def apply_background_settings(self) -> None:
        config = self.services.config.memory
        if config.tray_icon:
            self.ensure_tray()
        elif self.tray is not None:
            self.tray.hide()
            self.tray.deleteLater()
            self.tray = None
        newly_wanted = config.hotkey and not self._hotkey_wanted
        self._hotkey_wanted = config.hotkey
        # Say it once, not after every other setting that is changed.
        if not self.hotkey.set_enabled(config.hotkey) and newly_wanted:
            self.memory_page.info("warning", tr("memory.hotkey_taken"))

    def ensure_tray(self) -> bool:
        """Show the notification-area icon; ``False`` if there is no such area."""
        if self.tray is None:
            if not MemoryTray.isSystemTrayAvailable():
                return False
            self.tray = MemoryTray(
                on_open=self.bring_to_front,
                on_clean=self.memory_monitor.clean,
                on_exit=self.exit_application,
                parent=self,
            )
            self.tray.show_stats(self.memory_monitor.stats)
        self.tray.show()
        return True

    def bring_to_front(self) -> None:
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()

    def to_tray(self) -> None:
        """Leave only the small tray process, which needs far less memory."""
        if not self.is_busy():
            switch = self.services.switcher or spawn_self
            self.hotkey.set_enabled(False)
            if switch([MINI_FLAG]):
                self.allow_exit()
                self.close()
                app = QApplication.instance()
                if app is not None and self.services.switcher is None:
                    app.quit()
                return
            self.apply_background_settings()
        # Something is still running (or the switch failed): only hide.
        if self.ensure_tray():
            self.hide()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if (
            event.type() == QEvent.Type.WindowStateChange
            and self.isMinimized()
            and hasattr(self, "memory_monitor")
            and self.services.config.memory.minimize_to_tray
        ):
            QTimer.singleShot(0, self, self.to_tray)

    def allow_exit(self) -> None:
        """The next close really ends the program, even with close-to-tray on."""
        self._exiting = True

    def exit_application(self) -> None:
        if self.is_busy():
            self.bring_to_front()
            return
        self.allow_exit()
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _on_memory(self, stats: object) -> None:
        if self.tray is not None:
            self.tray.show_stats(stats)  # type: ignore[arg-type]

    def _on_memory_cleaned(self, result: object, automatic: bool) -> None:
        hidden = not self.isVisible() or self.isMinimized()
        if self.tray is not None and self.services.config.memory.notify and (automatic or hidden):
            self.tray.showMessage("TidyAI", describe(result))  # type: ignore[arg-type]

    def _restore_session(self) -> None:
        """Reopen where the user left off."""
        ui = self.services.config.ui
        if ui.window_geometry:
            restore_geometry(self, ui.window_geometry)
        if ui.start_page != "dashboard":
            self.show_page(ui.start_page)

    def _remember_session(self) -> None:
        ui = self.services.config.ui
        current = self.stackedWidget.currentWidget()
        ui.window_geometry = encode_geometry(self)
        ui.start_page = next(
            (name for name, page in self._pages.items() if page is current), "dashboard"
        )
        try:
            self.services.save()
        except OSError:
            logger.exception("Could not remember the window position")

    def _center_on_screen(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:  # pragma: no cover - headless without screen
            return
        geometry = screen.availableGeometry()
        self.move(
            geometry.center().x() - self.width() // 2,
            geometry.center().y() - self.height() // 2,
        )

    def _sync_rail(self) -> None:
        """Expanded labels on wide windows, icons only when space is tight."""
        wide = self.width() >= WIDE_WINDOW
        if wide == self._rail_wide:
            return
        self._rail_wide = wide
        if wide:
            self.navigationInterface.expand(useAni=False)
        else:
            self.navigationInterface.panel.collapse()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "_rail_wide"):
            self._sync_rail()

    def _on_page_changed(self, index: int) -> None:
        page = self.stackedWidget.widget(index)
        if page is not None and hasattr(page, "on_shown"):
            page.on_shown()

    def show_page(self, name: str) -> None:
        page = self._pages.get(name)
        if page is not None:
            self.switchTo(page)

    def _handle_navigate(self, payload: object) -> None:
        """Navigate from a page or execute a page action (e.g. start a scan)."""
        if isinstance(payload, str):
            self.show_page(payload)
            return
        if not isinstance(payload, dict):
            return
        page_name = str(payload.get("page", ""))
        self.show_page(page_name)
        action = payload.get("action")
        if isinstance(action, str) and page_name in self._pages:
            page = self._pages[page_name]
            callback = getattr(page, action, None)
            if callable(callback):
                callback()

    def page(self, name: str) -> object:
        return self._pages.get(name)

    def is_busy(self) -> bool:
        """True while any page is scanning or changing something."""
        return self.memory_monitor.busy or any(
            getattr(page, "_busy", False) for page in self._pages.values()
        )

    def _menu_group(self, name: str) -> None:
        header = self.navigationInterface.addItemHeader(tr(f"nav.group_{name}"))
        self._menu_headers[name] = header

    def retranslate(self) -> None:
        for name, header in self._menu_headers.items():
            header.setText(tr(f"nav.group_{name}"))  # type: ignore[attr-defined]
        if self.tray is not None:
            self.tray.retranslate()
        for name, page in self._pages.items():
            item = self.navigationInterface.widget(page.objectName())
            if item is not None:
                item.setText(tr(f"nav.{name}"))
            if hasattr(page, "retranslate"):
                page.retranslate()

    def closeEvent(self, event) -> None:
        self._remember_session()
        if not self._exiting and self.services.config.memory.close_to_tray:
            event.ignore()
            QTimer.singleShot(0, self, self.to_tray)
            return
        self.hotkey.set_enabled(False)
        self.memory_monitor.timer.stop()
        if self.tray is not None:
            self.tray.hide()
        self.services.bus.publish("app.closing")
        super().closeEvent(event)
