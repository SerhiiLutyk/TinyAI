"""The "my decision" submenu shared by the cleaner and the disk page."""

from __future__ import annotations

from collections.abc import Callable

from qfluentwidgets import Action, FluentIcon, RoundMenu

from tidyai.core.i18n import tr

#: ``(verdict, text key, icon)``; ``None`` forgets the decision.
CHOICES = (
    ("keep", "decision.keep", FluentIcon.PIN),
    ("review", "decision.review", FluentIcon.QUESTION),
    ("safe", "decision.safe", FluentIcon.ACCEPT),
    (None, "decision.forget", FluentIcon.CANCEL),
)


def decision_menu(parent: object, chosen: Callable[[str | None], None]) -> RoundMenu:
    menu = RoundMenu(tr("decision.title"), parent)
    menu.setIcon(FluentIcon.EDIT)
    for verdict, key, icon in CHOICES:
        menu.addAction(
            Action(icon, tr(key), triggered=lambda _=False, value=verdict: chosen(value))
        )
    return menu
