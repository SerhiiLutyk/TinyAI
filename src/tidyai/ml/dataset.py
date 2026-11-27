"""Collect labelled examples for the model.

Four sources, from the most to the least trustworthy:

* ``user``  - the user's own decisions;
* ``scan``  - items of earlier searches, labelled by the rules (or made stricter
  by the assistant);
* ``disk``  - a few files from many folders (see ``harvest``), labelled by the
  rules; there are many of them, so each counts for little;
* ``seed``  - a short built-in list, mostly of things that must be kept, which
  ordinary searches never contain.  These paths are invented.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import PureWindowsPath

from tidyai.core.db import Database
from tidyai.core.decisions import path_key
from tidyai.safety import RiskLevel

#: How much one example of each source counts during training.
WEIGHTS = {"user": 8.0, "scan": 1.0, "disk": 0.15, "seed": 1.0}
MAX_SCAN_EXAMPLES = 20_000
#: ``C:, Users, name, AppData, Local, Program`` - the parts that name a branch.
GROUP_DEPTH = 6


@dataclass(frozen=True)
class Example:
    path: str
    size_bytes: int
    label: RiskLevel
    source: str
    #: What the rules said, where known; used only to compare, never to train.
    rule: RiskLevel | None = None

    @property
    def group(self) -> int:
        """A stable number per branch of the tree (usually one program's folder).

        Neighbouring files are alike, so a whole branch is examined at once.
        """
        parts = PureWindowsPath(self.path).parent.parts[:GROUP_DEPTH]
        branch = "\\".join(parts).casefold()
        return int.from_bytes(hashlib.sha256(branch.encode()).digest()[:4], "big")


def _seed() -> list[Example]:
    home = r"C:\Users\someone"
    keep = (
        r"Documents\report.docx",
        r"Documents\Work\contract.pdf",
        r"Documents\budget.xlsx",
        r"Documents\Study\coursework.docx",
        r"Documents\slides.pptx",
        r"Documents\notes.txt",
        r"Pictures\Holiday\photo.jpg",
        r"Pictures\scan.png",
        r"Pictures\Camera\video.mp4",
        r"Desktop\passwords.kdbx",
        r"Desktop\project\main.py",
        r"Desktop\diploma.docx",
        r"Videos\family.mov",
        r"Music\album\track.mp3",
        r".ssh\id_rsa",
        r".ssh\known_hosts",
        r".aws\credentials",
        r".gnupg\secring.gpg",
        r"AppData\Roaming\Wallet\wallet.dat",
        r"AppData\Local\Google\Chrome\User Data\Default\Login Data",
        r"AppData\Roaming\Mozilla\Firefox\Profiles\abc\key4.db",
        r"source\repos\app\.git\config",
        r"Saved Games\world\save.dat",
        r"OneDrive\Documents\taxes.pdf",
    )
    system = (
        r"C:\Windows\System32\kernel32.dll",
        r"C:\Windows\System32\drivers\disk.sys",
        r"C:\Windows\explorer.exe",
        r"C:\Windows\WinSxS\component\file.dll",
        r"C:\Program Files\App\app.exe",
        r"C:\Program Files\App\library.dll",
        r"C:\Program Files (x86)\Game\data\assets.pak",
        r"C:\ProgramData\App\settings.db",
    )
    safe = (
        r"AppData\Local\Temp\setup.tmp",
        r"AppData\Local\Temp\install\log.txt",
        r"AppData\Local\Google\Chrome\User Data\Default\Cache\data_1",
        r"AppData\Local\Mozilla\Firefox\Profiles\abc\cache2\entry",
        r"AppData\Local\App\GPUCache\data_0",
        r"AppData\Local\CrashDumps\app.exe.100.dmp",
        r"AppData\Local\Microsoft\Windows\Explorer\thumbcache_256.db",
        r"AppData\Roaming\discord\Code Cache\js\index",
    )
    review = (
        r"Downloads\setup.exe",
        r"Downloads\installer.msi",
        r"Downloads\archive.zip",
        r"Downloads\image.iso",
        r"Downloads\old\backup.7z",
        r"AppData\Local\App\logs\old.bak",
        r"Videos\Captures\recording.mkv",
        r"Downloads\movie.mp4",
    )
    found = [Example(f"{home}\\{path}", 200_000, RiskLevel.KEEP, "seed") for path in keep]
    found += [Example(path, 900_000, RiskLevel.KEEP, "seed") for path in system]
    found += [Example(f"{home}\\{path}", 3_000_000, RiskLevel.SAFE, "seed") for path in safe]
    found += [Example(f"{home}\\{path}", 90_000_000, RiskLevel.REVIEW, "seed") for path in review]
    return found


def collect(db: Database, disk: Iterable[Example] = ()) -> list[Example]:
    """One example per path; the user's word wins over everything else."""
    chosen: dict[str, Example] = {}
    for example in (*disk, *_seed()):
        chosen[path_key(example.path)] = example
    for row in db.training_items(MAX_SCAN_EXAMPLES):
        try:
            label = RiskLevel(str(row["risk"]))
        except ValueError:
            continue
        path = str(row["path"])
        chosen[path_key(path)] = Example(path, int(row["size_bytes"]), label, "scan", label)
    for decision in db.list_decisions():
        key = path_key(decision.path)
        earlier = chosen.get(key)
        rule = decision.rule_risk or (earlier.rule if earlier else None)
        chosen[key] = Example(
            decision.path,
            decision.size_bytes,
            RiskLevel(decision.verdict),
            "user",
            RiskLevel(rule) if rule else None,
        )
    return list(chosen.values())
