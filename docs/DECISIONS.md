# Design decisions

This file records every non-obvious choice. Format: **decision — rationale —
consequences**. Entries are appended as the project evolves.

## D-001 — Project lives in a `TidyAI/` subfolder

The workspace root contains unrelated coursework projects and binaries. TidyAI
is self-contained in its own git repository at `TidyAI/` so that it can be
submitted independently.

## D-002 — Python 3.13 runtime, `requires-python >= 3.12`

The assignment targets Python 3.12, but the build machine only has Python 3.13.
The code base avoids 3.13-only syntax and is tested on 3.13; `pyproject.toml`
declares `>=3.12` so a 3.12 grader environment works. CI additionally pins
3.12 (see `.github/workflows/ci.yml`).

## D-003 — JSON dictionaries for i18n instead of Qt `.ts`/`.qm`

A JSON catalogue (`core/locales/{uk,en}.json`) is easier to review in a
coursework submission, needs no `lrelease` build step, and keeps all strings in
one place. The `Translator` falls back to English and then to the key, so a
missing translation never produces an empty label. Strings inside Qt widgets
are re-read through `Page.retranslate()`.

## D-004 — Default provider is `Mock`

The acceptance criteria require the app to launch and demo without an API key.
MockProvider is deterministic, offline and reused as the fallback when a real
provider fails. Real providers are opt-in via Settings. `TIDYAI_OFFLINE=1`
forces mock mode (used by tests).

## D-005 — `sqlite3` rather than SQLModel/SQLAlchemy

The schema is six small tables. Plain `sqlite3` keeps the dependency surface
tiny, makes the audit/undo guarantees explicit in SQL, and avoids ORM identity
map surprises in a desktop app. The repository methods are thin and fully
typed.

## D-006 — Threading: `QThreadPool` + plain Python services

Scanning/cleaning run in `QRunnable` workers; the service layer is pure Python
and reports progress through an `EventBus`. A Qt signal bridge marshals events
to the UI thread. `qasync` is not used because everything is synchronous and
blocking work is offloaded; this keeps the mental model simpler and the service
layer testable without asyncio.

## D-007 — Screenshots are rendered with the `windows` QPA platform

The `offscreen` platform plugin on Windows exposes zero font families, which
produces tofu boxes in grabbed images. `scripts/make_screenshots.py` therefore
uses the native platform, moves the window on-screen, and grabs each page. Tests
still use `offscreen` (they assert behaviour, not pixels).

## D-008 — Health score weighting and the SMART cap

The five components and their thresholds are documented in
`src/tidyai/system/health.py` and `docs/HEALTH.md`. Unknown data is neutral, not
perfect (junk: 15/20, SMART: 7/10). A failing SMART prediction caps the total at
40 so a dying disk can never be presented as "excellent".

## D-009 — Startup impact is a heuristic hint only

`estimate_impact()` is used for the UI badge and the prompt, never for safety
decisions. It is deliberately simple (known heavy tokens → high) and documented
as such, because a wrong impact label cannot cause harm.

## D-010 — WMI first, PowerShell second, defaults last

Hardware collection tries WMI (cheap when it works), falls back to one batched
PowerShell/CIM call, then to `N/A`. Each failed section appends a warning that is
logged and shown in the UI as availability, never as a crash.


## D-012 — Safety layer is built before any deletion code

`tidyai/safety/` has no imports from UI, scanner or AI. It is a pure, fully
unit-tested module (100 % coverage gate) that answers one question: "given this
path and this action, may we proceed?" Everything else depends on it, never the
other way around.
