# TidyAI

**A safe, AI-assisted PC cleaner and optimizer for Windows.**

TidyAI scans your PC for junk and startup items, asks a language model for a
second opinion, and then *validates every suggestion through a deterministic
safety layer* before showing you exactly what will happen. The AI never
executes anything.

> Built as a university coursework project. Safety, transparency and
> reproducibility come before features.

## Status

Phase 4 — read-only scanner, category review UI, trash-based cleanup with
re-validation, dry run and audit trail.

![Cleaner page](docs/screenshots/cleaner.png)

## Quick start

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
python -m tidyai
```

The default provider is **Mock** — fully offline, deterministic, no API key
required. Add a Gemini/OpenAI/Anthropic key in Settings to enable real AI
verdicts.

Full documentation is in [`docs/`](docs/). See also:

- [ARCHITECTURE.md](docs/ARCHITECTURE.md)
- [SAFETY.md](docs/SAFETY.md)
- [DECISIONS.md](docs/DECISIONS.md)
- [USER_GUIDE.md](docs/USER_GUIDE.md)

## Development

```powershell
ruff check .
ruff format --check .
mypy src/tidyai
pytest --cov=tidyai --cov-report=term-missing
```

## License

MIT — see [LICENSE](LICENSE).
