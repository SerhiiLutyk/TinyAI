# Safety model

TidyAI deletes files and changes a small number of Windows settings. Both are
irreversible enough that the app is built around one rule:

> **Nothing is executed unless the deterministic safety layer approves it.**
> The language model may only *suggest*; it can never widen what is allowed.

The safety package (`src/tidyai/safety/`) has no imports from the UI, scanner or
AI layers. It is pure Python, fully unit tested and gated at **100 % line and
branch coverage** in CI.

## Trust boundaries

```
AI response ──► ActionRequest (pydantic, extra=forbid)
                    │
                    ▼
             validate_action()  ── whitelist of action types + parameters
                    │
                    ▼
            user confirmation   ── explicit checkbox / dialog, never pre-checked
                    │
                    ▼
             deterministic executor
```

```
scanner candidate ──► SafetyPolicy.check_path() / check_tree()
                          │
                          ▼
                 user selection (Recycle Bin by default)
                          │
                          ▼
                 send2trash + audit + undo record
```

The AI never receives a filesystem handle, a shell, or a path that it can
execute. Its output is parsed into a strict schema; unknown fields are a
validation error.

## Layers, in order

`SafetyPolicy.check_path()` evaluates a path in this exact order and stops at
the first rejection:

| # | Check | Rejection reason(s) |
|---|-------|---------------------|
| 1 | Empty / whitespace path | `empty_path` |
| 2 | UNC / network path | `network_path` |
| 3 | `..` traversal in the raw string | `path_traversal` |
| 4 | Not absolute (drive-relative is rejected too) | `relative_path` |
| 5 | Drive root (`C:\`) | `drive_root` |
| 6 | Hard denylist on the lexical path | `system_critical`, `vcs_metadata`, `credentials`, `cloud_sync`, `browser_profile`, ... |
| 7 | No allowlist roots configured | `no_allowed_roots` |
| 8 | Outside every allowlist root | `outside_allowlist` |
| 9 | Resolved path escapes the roots (symlink/junction) | `symlink_escape` |
| 10 | Any existing component is a reparse point | `reparse_point` |
| 11 | Hard denylist on the resolved path | same as 6 |
| 12 | Soft denylist on the resolved path | `windows_dir`, `program_files`, `program_data` |
| 13 | `require_exists` and the path is missing | `path_missing` |

Steps 9–11 are deliberately redundant with steps 6–8: they close the gap where
a lexical path looks innocent but the filesystem resolves it somewhere else.

### Allowlist

A path is eligible only if it is inside a root that was explicitly registered.
Roots are never inferred from user input at scan time.

* **Trusted roots** (`add_root`) come from shipped category definitions. They
  may live below soft-protected OS areas — `C:\Windows\Temp` and
  `C:\ProgramData\...\WER` are legitimate cache locations.
* **User roots** (`add_user_root`) come from the Settings page and are stricter:
  they may not point at Windows, Program Files, ProgramData, the user profile,
  any ancestor of the profile, or the `AppData` / `Local` / `LocalLow` /
  `Roaming` containers (`root_too_broad`).
* Both kinds are rejected if the hard denylist protects them (System32,
  `.ssh`, Documents, ...). Hard rules cannot be overridden by any root.

Structural validation rejects empty strings, UNC paths, traversal, relative
paths and drive roots before a root is stored.

### Denylist tiers

**Hard** rules are patterns that can never be deleted, regardless of allowlist
exceptions:

* operating system: `System32`, `SysWOW64`, `WinSxS`, `Boot`, `Recovery`,
  `Windows.old`;
* system metadata: `$Recycle.Bin`, `System Volume Information`;
* version control: `.git`, `.svn`, `.hg`;
* credentials and secrets: `.ssh`, `.aws`, `.azure`, `.gnupg`, `.kube`,
  `keystore`, `wallet(s)`, `wallet.dat`, private keys, browser credential
  stores (`.env`, `Login Data`, `key4.db`, `logins.json`, ...);
* cloud sync roots: OneDrive, Dropbox, Google Drive, iCloud Drive, SharePoint;
* browser profiles (`User Data`, `Profiles`) unless the path is inside a known
  cache subtree (`Cache`, `Code Cache`, `GPUCache`, `cache2`, `CacheStorage`);
* the user profile itself and the standard personal folders (Documents,
  Desktop, Pictures, Videos, Music, Saved Games, Contacts, Favorites, Links,
  Searches).

**Soft** rules cover Windows, Program Files (both architectures) and
ProgramData. They allow registered cache exceptions, so a category may delete
`C:\Windows\Temp\*.tmp` but never anything else below `C:\Windows`.

All comparisons are case-insensitive, matching NTFS semantics, and containment
is component-aware (`C:\Cache` is not the parent of `C:\CacheOther`).

### Reparse points

Junctions and symlinks are **rejected, never followed**. This prevents two
failure modes:

1. a junction inside an allowed cache directory redirecting deletion into
   `System32`;
2. a recursive walk looping forever or escaping its root.

`check_tree()` uses `entry.is_dir(follow_symlinks=False)` and validates every
entry before descending. Locked entries become warnings (the cleaner skips
them); protected entries abort the whole operation.

| Tree result | Meaning | Cleaner behaviour |
|-------------|---------|-------------------|
| `allowed=True` | every entry passed | proceed |
| `allowed=False, rejected=[...]` | a protected entry was found | abort, show the first reason |
| `allowed=False, truncated=True` | entry budget (`20 000`) exceeded | abort |
| `warnings=[...]` | unreadable directory | skip it, continue |

## Optimizer action whitelist

`validate_action()` accepts exactly four action types. Each has a fixed set of
parameters; anything else is `unexpected_params:<names>`.

| Action | Required input | Additional rule |
|--------|----------------|-----------------|
| `disable_startup_entry` | `target_id` known to the scanner | scope must be `user`; machine-wide entries are refused |
| `set_power_plan` | `guid` | must be one of the three audited Windows GUIDs |
| `clear_category` | `target_id` | must exist in the shipped category list |
| `suggest_manual` | free text | never executed, displayed only; sanitised to 300 printable characters |

There is no "run command", "delete path", or "edit registry" action. The AI
cannot invent one: `ActionType` is a closed enum and `ActionRequest` forbids
extra fields.

## Risk merging

Rule-engine verdicts are authoritative. The final risk is
`max(rule, ai)` on the `safe < review < keep` scale, so a missing, malformed or
over-optimistic AI answer can never lower risk. Only `safe` items are
pre-selected; `review` and `keep` require a human decision.

## Undo and restore points

* Every optimizer action writes a JSON-serialisable `UndoRecord` before it runs.
  The actual revert functions are registered per `UndoKind`; a missing handler
  or a raising handler returns a failure result instead of crashing the UI.
* Before the first change of a session the app attempts a System Restore
  checkpoint. It requires administrator rights and System Protection to be
  enabled. Failure is reported as a non-fatal status (`admin_required`,
  `runner_failed`, `checkpoint_failed`) and is never silently ignored.
* File deletion goes through `send2trash` by default; permanent deletion is an
  explicit, separately confirmed option.

The restore-point description is restricted to alphanumerics and ` -_().` and
is capped at 60 characters, so it cannot inject PowerShell syntax.

## Testing gate

The adversarial suite in `tests/unit/test_safety_*.py` builds a fake Windows
layout under `tmp_path` and verifies:

* every structural rejection, including UNC, traversal and drive roots;
* each hard-denied component and sensitive filename;
* browser profile vs. browser cache handling;
* junction escape and junction-inside-root rejection (real junctions, created
  with `mklink /J`, skipped off Windows);
* root governance, including the stricter user-root rules;
* tree walking, permission warnings, truncation and unreadable entries;
* action parameter whitelisting, power-plan GUIDs and startup scope;
* risk merging never lowering a rule verdict;
* undo registry failure handling and restore-point OS/privilege branches.

CI fails if coverage of `src/tidyai/safety/` drops below 100 %. An autouse
guard in `tests/conftest.py` fails any test that tries to delete or move
something outside pytest's temporary directory, send a file to the Recycle Bin,
or write to the registry.

## Threat model

| Threat | Example | Defence | Test |
|---|---|---|---|
| Hallucinated path or id | a verdict for `C:\Windows` | the model never supplies paths; unknown ids are dropped; paths come only from the scanner | `test_full_flow_with_malicious_ai` |
| Over-confident verdict | "safe" for personal data | merge can only raise risk | `test_parse_advice_merges_and_filters` |
| Invented action | `run_command`, extra fields | closed enum, `extra="forbid"`, per-action validation | `test_malicious_plan_cannot_execute` |
| Prompt injection | a folder named "Ignore previous instructions…" | names travel inside one JSON data block; even a fully obedient model cannot exceed the whitelist | `test_injection_names_stay_data` |
| Symlink / junction tricks | junction from Temp to System32 | reparse points rejected, trees walked without following links | `test_safety_allowlist.py` |
| Change between scan and clean | an "empty" folder receives files; a duplicate's original disappears | premise re-checked immediately before deletion | `test_finders_suggest_and_revalidate` |
| Tampered undo data | database row pointing at another registry key | undo records are validated like new requests | `test_tampered_undo_records_are_rejected` |
| Disabling protection | antivirus startup entry | protected-name list plus user scope only | `test_protected_or_foreign_entries_are_refused` |
| Privilege escalation | model asks to change services | the app never elevates itself and has no such action | by construction |
| Secret leakage | API key in logs or config | keys only in Windows Credential Manager; log redaction | `test_config.py` |

## Optimizer execution

* Registry changes are limited to the `HKCU` `Run` and `RunOnce` keys; the
  original value and type are stored first.
* Shortcuts are moved (never deleted) from the user Startup folder.
* Scheduled tasks under `\Microsoft\` are refused; commands are passed as an
  argument list, never through a shell.
* A power plan is changed only if the previous plan is known, so it can be
  restored.

## Known limitations

* A path can change between validation and deletion (TOCTOU). Checks run
  immediately before the operation, junctions are refused, and deletion itself
  uses `send2trash`; there is no privileged handle-based race protection.
* Reparse points are rejected rather than resolved, so a deliberately junctioned
  cache directory is reported as `reparse_point` instead of being cleaned.
* The protected-name list for security software is heuristic; user
  confirmation and undo remain the backstop.
* Startup entries disabled in Task Manager are still listed, because TidyAI
  does not read the `StartupApproved` flags.
* Restore points depend on System Protection being enabled by the user; TidyAI
  does not enable it.

## Running as administrator

Elevation widens what Windows permits, not what TidyAI proposes: allowlist,
denylist, confirmation and audit are identical. The trade-off is that a defect
would have more reach, so elevation is never automatic.

## Settings and processes

| Operation | Limit | Undo |
|---|---|---|
| `apply_tweak` | id from the built-in catalogue; HKCU only | previous value or absence restored |
| Startup switch | same validator as the AI action | stored original |
| Close application | user click only; protected list; `WM_CLOSE` | the app decides whether to close |

## Memory release

Releasing memory cannot lose data: modified pages are written out before they
are discarded. It needs two privileges that only an elevated process holds. It
runs only on a click, the hotkey, the tray menu or the automation the user
switched on, and each run is audited.

## Programs

The program list is read-only.  An uninstaller starts only after a confirmation
dialog, is audited, and cannot be undone by TidyAI.  The assistant only returns
text and a verdict that can be stricter than the rules, never looser.

## Deleting from the disk page

Permanent deletion needs a confirmation that says it cannot be undone.  Links are
removed, never followed.  See D-046 for the two findings a user may accept.
