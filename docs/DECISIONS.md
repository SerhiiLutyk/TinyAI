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


## D-011 — The denylist has two tiers, and hard rules ignore exceptions

Hard rules (System32, `.git`, `.ssh`, browser profiles, cloud roots, personal
folders) cannot be overridden by configuration. Soft rules (Windows, Program
Files, ProgramData) exist because legitimate cache locations live there
(`Windows\Temp`, WER); a category must register those subtrees as allowlist
roots to clean them. A single flat denylist would either block all OS cleanup or
allow a bad config to reach System32.

## D-012 — Safety layer is built before any deletion code

`tidyai/safety/` has no imports from UI, scanner or AI. It is a pure, fully
unit-tested module (100 % coverage gate) that answers one question: "given this
path and this action, may we proceed?" Everything else depends on it, never the
other way around.

## D-013 — User-added roots are stricter than shipped category roots

Shipped categories are reviewed with the code and may target caches below
Windows/Program Files. A root typed into Settings is arbitrary input, so
`add_user_root()` additionally rejects Windows, Program Files, ProgramData, the
profile, its ancestors and the AppData containers (`root_too_broad`). Both paths
still run the hard denylist, which no root can override.

## D-014 — Reparse points are rejected, not followed

A junction below an allowed cache folder could redirect a recursive delete into
System32. Rather than resolving the link and trusting the target, the policy
denies any path containing a component with the reparse attribute and walks
trees with `follow_symlinks=False`. The trade-off is that a junctioned cache is
skipped, which is safe and explainable.

## D-015 — Restore points are best-effort and never block a cleanup

`Checkpoint-Computer` needs administrator rights and System Protection enabled.
TidyAI is not elevated as a whole; it reports `admin_required` /
`checkpoint_failed` and continues with reversible (Recycle Bin) actions and undo
records. Failure is surfaced in the UI, never swallowed.

## D-016 — Undo records are pure data plus a handler registry

`UndoRecord` is JSON-serialisable and can be stored in SQLite; revert logic is
registered per `UndoKind` by the actions layer. This keeps the safety package
free of filesystem, registry and UI dependencies, allows undo across restarts,
and guarantees that an unknown or failing handler becomes an error message
instead of a crash.

## D-017 — Scan categories define *containers*, never the target itself

A category owns a list of roots (cache directories) and optional file globs.
The scanner enumerates the *children* of each root; deleting the root directory
itself is never proposed. This prevents a UI bug or a stray selection from
turning "clean the Temp folder" into "delete the Temp folder", and makes each
candidate independently re-validatable immediately before deletion.

## D-018 — Category roots are trusted allowlist entries

`CleanerScanner` builds its own `SafetyPolicy` and registers every shipped
category root with `add_root()`. Categories are code-reviewed, so they may
legitimately point below soft-protected areas (`Windows\Temp`,
`ProgramData\...\WER`). User-configured roots go through `add_user_root()` and
the stricter `root_too_broad` rules. Hard denylist matches still win over both.

## D-019 — Scanning never mutates and measures with `follow_symlinks=False`

`measure_tree()` walks iteratively, skips reparse points and stops after a fixed
entry budget. All sizes are estimates for the review screen; the authoritative
check happens again in `CleanerService.clean()`. A path that disappears or
becomes protected between scan and clean fails revalidation, is counted as
skipped and is never touched; freed-space totals use the scan-time sizes and are
reported as estimates.

## D-020 — Dry run is a distinct execution path

`clean(dry_run=True)` runs every validation and audit step but replaces the
filesystem call with a "planned" audit row. It shares the same code path as the
real cleanup, so a preview cannot disagree with what a real run would attempt.
Dry-run results are never written back into the scan result.


## D-021 — AI envelopes are strict, plan actions are filtered one by one

Verdict responses with unknown top-level fields are rejected (one repair
attempt, then rules). In optimizer plans the envelope is strict too, but each
action is validated separately, so one bad action does not discard the rest.

## D-022 — Prompts are versioned Markdown templates

`ai/prompts/*_v1.md` hold the instructions and few-shot examples. Data is always
a separate JSON message.

## D-023 — No elevation helper; the Recycle Bin is not emptied

Administrator-only locations are reported as unavailable instead of relaunching
anything elevated, which keeps the attack surface at zero. Emptying the Recycle
Bin is permanent and therefore left to Windows. Both are deliberate deviations
from the original brief.

## D-024 — Startup entries are disabled by removal with a stored original

The value (or shortcut) is removed and kept in the undo record. This is simple
to audit and fully reversible from History.

## D-025 — Finder categories use user-root rules and re-check their premise

Large files, duplicates and empty folders search only user-selected folders, are
never pre-selected and are verified again right before deletion.

## D-026 — Tree checks use a fast path for plain children

Once a directory is validated, children without a reparse attribute only need
the deny rules. A real scan dropped from more than six minutes to about twenty
seconds; links still take the full check.

## D-027 — One application stylesheet instead of per-widget styles

Widgets declare roles, so theme, accent and language switch live. Mica is off:
a designed flat background reads better behind the cards. The default accent is
blue (`#3B82F6`).

## D-028 — The local model is Ollama, optional and sized to the hardware

Bundling model weights and an inference runtime would add gigabytes to the
executable and tie it to particular hardware. Ollama runs on a GPU or on the
processor, so TidyAI only talks to `127.0.0.1`, constrains answers with a JSON
schema, sends at most 25 candidates and recommends a model that fits. Without
Ollama the rule engine answers, so no GPU or model is ever required. Live runs
with `gemma3:4b` showed two weaknesses, handled in code: the answer language is
restated in the system message, and the rule plan is appended to the model's
optimizer plan.

## D-029 — Elevation is optional and only on request

The original brief asked never to elevate the whole application. The project
owner asked for a button that unlocks every feature, so TidyAI can restart
itself elevated through the standard UAC prompt. It never does so on its own,
refuses while an operation is running, and the safety rules do not change.

## D-030 — The disk analyzer may remove only what user roots allow

An item can go to the Recycle Bin only if the knowledge base does not say
"keep" and the safety policy accepts its parent as a user root. The AI verdict
is advisory and can only be stricter than the rules.

## D-031 — Nothing that would bypass the Recycle Bin is moved

Windows permanently deletes items larger than a drive's Recycle Bin limit. The
limit is read before moving; such items are skipped and reported.

## D-032 — The analyzer walks folders in several threads

Profiling a real C: drive (1.2 million files) showed that most of the time is
kernel time spent opening folders, which releases the interpreter lock. Solid
state drives get eight threads, spinning disks two. Reading the NTFS file table
directly would be faster still but needs administrator rights and a raw-volume
parser, which is out of scope.

## D-033 — The optimizer may change a fixed catalogue of user settings

Seven well-known values under `HKEY_CURRENT_USER` can be written, each with the
previous value stored for undo. The model refers to them only by id through the
new `apply_tweak` action. Anything outside the catalogue is refused by the
registry backend itself.

## D-034 — Flipping a switch is the confirmation

Startup and settings switches act immediately because the user chose that exact
item; they are audited and undoable. Model plans still need a confirmation
dialog.

## D-035 — Applications are asked to close, never terminated

Closing posts `WM_CLOSE` to visible windows, protected system and security
processes are excluded, and no AI action can reach it.

## D-036 — The request preview is opt-in

The brief suggested a preview before sending; the project owner found the dialog
on every request tiresome. It is now off by default (existing settings are
migrated once), remains available in Settings, and the dialog itself offers "do
not show again". What is sent is unchanged: anonymised metadata only.

## D-037 — Two executable layouts

The single file stays for portability. `build_exe.ps1 -Fast` builds a folder
that skips unpacking at every launch.

## D-038 — Memory release uses the same calls as Mem Reduct

Working sets, system file cache and the memory lists are released through
`EmptyWorkingSet`, `SetSystemFileCacheSize` and `NtSetSystemInformation`. The
last of these is not a documented API, so it may change between Windows
versions; a failure is reported per area and never raised. The aggressive areas
are off by default, automatic cleaning has a cooldown, and the AI has no access
to any of it.

## D-039 — Background features are opt-in

Tray icon, close to tray, hotkey and start with Windows are all off until the
user turns them on. Autostart is one `HKCU` Run value and never elevated.

## D-040 — Safety rules checked against the Mem Reduct source

Taken from it: the area order and default set, the all-zero extended structure
for combining pages, the "freezes" areas being excluded from automatic runs, and
a confirmation for manual runs.  Different on purpose: the threshold cooldown is
5 minutes instead of 30 seconds, the question appears only for risky areas, and
without administrator rights the user's own working sets can still be trimmed.
The file cache uses the documented `SetSystemFileCacheSize`.

Checked on Windows 11 (build 26200): all eight areas report success with
administrator rights, working sets also without them.

## D-041 — Uninstalling means starting the program's own uninstaller

TidyAI deletes no program files or registry keys.  The uninstall string comes
from the registry, so it is parsed rather than given to a shell: script hosts,
relative and network paths are refused, Windows Installer entries are rebuilt
from the product code, nothing is silent, and an elevated TidyAI refuses entries
the user could have written.  Libraries, drivers and Windows parts are blocked
by rules the assistant cannot relax.

## D-042 — One chosen item inside a broad folder may be recycled

A drive root, the profile or `AppData\Roaming` can still never be an allowed
root, but the single file or folder the user picked inside one can.  It passes
the same hard rules and tree check.  Refused: those broad folders themselves,
other accounts, `Microsoft` and `Packages` in `AppData`, `$…` and `NTUSER`
files, and system files in a drive root.

## D-043 — The disk page follows WinDirStat

An expandable tree on top, the map of the same folder below, linked both ways.

## D-044 — The tray is a separate small process

Hiding the window would keep every page and scan result in memory.  Sending the
window to the tray starts `--mini`, which imports only plain Qt and the memory
code, and ends the full program; opening it again does the reverse.  While a
scan or cleanup runs, the window is only hidden.

## D-045 — Administrator at start keeps the UAC question

Mem Reduct can skip the question with a scheduled task.  TidyAI does not: its
executable sits in a folder the user can write to, so such a task would let any
program gain administrator rights silently.

Measured on Windows 11: full window 206 MB working set (133 MB private), tray
mode 5 MB (44 MB private).  As administrator the file cache call took the cache
from 242 MB to 0.

## D-046 — Permanent deletion on the disk page

At the user's request the disk page can delete past the Recycle Bin: a button or
`Shift+Delete`, one confirmation, the same safety check run again, an audit row.
Two findings inside a folder may now be accepted after a warning: a repository,
and a browser-like folder that is not under any `AppData`.  Credentials, system
areas, cloud folders and live browser profiles stay refused.

## D-047 — Folder analysis: rules find, the assistant comments

The candidates and every figure come from the scan and the local knowledge base.
The model receives at most the usual anonymised candidate list and may only make
a verdict stricter.  Nothing is selected or deleted without the user.

## D-048 — Four scan threads and no cycle collection while scanning

Measured on an SSD with 1.4 million files and a warm cache, three runs each: the
old settings took 17.7-18.3 s and the new ones 17.1-17.7 s, with about a quarter
less processor time.
Reading the NTFS file table would be faster still but needs administrator rights.

## D-049 — Plain choices first, dangerous actions last

The highlighted button is always the one that can be taken back; permanent
deletion is a red outline.  The assistant's "review" unticks items in categories
the rules call safe.  AI settings start with three choices (none, this PC,
internet); the rest is under "Advanced".  The dashboard names one next step and
treats a drive as full only when under 15 % and under 50 GB are free.  Moving to
the Recycle Bin is never reported as freed space.

## D-050 — The user's word is stored and enforced

Right-click records "always keep", "needs a look" or "safe to delete" per path.
"Keep" blocks deleting the item, anything inside it and any folder holding it,
in the cleaner and on the disk page.  The other two only teach the model; no
answer loosens a rule.

## D-051 — A local classifier written from scratch, off by default

Multinomial logistic regression over path tokens and a size bucket, in plain
Python (no new dependency).  It is trained on the user's decisions, earlier
search results and a short invented list of things to keep.  It may only make a
verdict stricter and only above 80 % confidence.

It is examined by five-fold cross-validation over branches of the folder tree.
On this PC's data on 30.11.2026 (1421 scan examples, no user decisions yet):
62 % accuracy against a 57 % baseline, and 71 % of not-safe items called safe.
A split by single files reports 100 %, which only shows that neighbouring files
give each other away: three folders hold most of the data.  The model therefore
says it is of little use until there is more varied, human-labelled data.

## D-052 — Better data rather than a cleverer formula

Down-weighting crowded folders and dropping folder tokens were both tried on the
same data and did not help on unseen branches (64.4 % and 57.6 % mean accuracy
against 64.8 %, twelve splits).  Instead the settings card offers to label files
one at a time, taking turns between folders and including the user's own ones.

## D-053 — A sample of the whole disk, labelled by the rules

Up to about 5 000 files, three per folder, weight 0.15.  Measured on 30.11.2026,
four splits, unseen branches.  Disk sample: accuracy 46 % before and 91 % after,
not-safe items called safe 47 % and 3 %.  Search results: those mistakes fell
from 61 % to 6 %, but accuracy fell from 64 % to 43 % and confident false alarms
rose from 2 % to 6 %.  Weights 0.05, 0.15, 0.4 and 1 were compared on these same
splits, so the figures are somewhat optimistic.  The labels come from the rules:
this teaches the model to generalise them, not to know better than they do.
