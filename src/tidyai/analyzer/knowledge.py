"""Built-in knowledge about common files and folders (works fully offline).

``describe`` answers "what is this and is it safe to remove?".  It is advice for
people; whether TidyAI itself may move the item is decided by the safety layer.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from tidyai.safety import RiskLevel

SAFE, REVIEW, KEEP = RiskLevel.SAFE, RiskLevel.REVIEW, RiskLevel.KEEP


@dataclass(frozen=True)
class FileInfo:
    kind: str
    risk: RiskLevel
    uk: str
    en: str

    def text(self, language: str) -> str:
        return self.uk if language == "uk" else self.en


def _info(kind: str, risk: RiskLevel, uk: str, en: str) -> FileInfo:
    return FileInfo(kind, risk, uk, en)


_NAMES: dict[str, FileInfo] = {
    "pagefile.sys": _info(
        "pagefile",
        KEEP,
        "Файл підкачки Windows — продовження оперативної пам’яті. Видаляти не можна; "
        "розмір змінюється в «Додаткових параметрах системи».",
        "The Windows page file, an extension of RAM. Do not delete it; change its size in "
        "Advanced system settings.",
    ),
    "swapfile.sys": _info(
        "swapfile",
        KEEP,
        "Службовий файл підкачки для застосунків Windows. Видаляти не можна.",
        "A swap file used by Windows apps. Do not delete it.",
    ),
    "hiberfil.sys": _info(
        "hibernation",
        KEEP,
        "Файл гібернації. Не видаляйте вручну: якщо гібернація не потрібна, виконайте "
        "від імені адміністратора «powercfg /h off».",
        "The hibernation file. Do not delete it by hand: if you never hibernate, run "
        "'powercfg /h off' as administrator.",
    ),
}

_FOLDERS: dict[str, FileInfo] = {
    "windows": _info(
        "windows",
        KEEP,
        "Сама операційна система. Видалення чогось звідси може зламати Windows. "
        "Для очищення є «Очищення диска».",
        "The operating system itself. Removing anything here can break Windows. Use Disk "
        "Cleanup instead.",
    ),
    "windows.old": _info(
        "windows_old",
        REVIEW,
        "Попередня версія Windows після оновлення. Якщо відкат не потрібен, видаліть "
        "через «Параметри → Пам’ять → Тимчасові файли».",
        "The previous Windows installation. If you will not roll back, remove it through "
        "Settings → Storage → Temporary files.",
    ),
    "program files": _info(
        "programs",
        KEEP,
        "Встановлені програми. Не видаляйте теки вручну — деінсталюйте програму в «Параметрах».",
        "Installed applications. Do not delete folders by hand; uninstall the app in Settings.",
    ),
    "program files (x86)": _info(
        "programs",
        KEEP,
        "Встановлені 32-бітні програми. Деінсталюйте їх через «Параметри».",
        "Installed 32-bit applications. Uninstall them through Settings.",
    ),
    "programdata": _info(
        "programdata",
        KEEP,
        "Спільні дані й налаштування програм. Видалення може зламати програми.",
        "Shared application data and settings. Removing it can break applications.",
    ),
    "$recycle.bin": _info(
        "recycle",
        REVIEW,
        "Кошик Windows. Очистьте його штатною командою, коли переконаєтеся, що там "
        "немає потрібного.",
        "The Recycle Bin. Empty it from Windows once you are sure nothing is needed.",
    ),
    "system volume information": _info(
        "restore",
        KEEP,
        "Точки відновлення та службові дані дисків. Керуються через «Захист системи».",
        "Restore points and volume metadata. Managed through System Protection.",
    ),
    "temp": _info(
        "temp",
        SAFE,
        "Тимчасові файли програм. Зазвичай їх можна прибрати; зайняті файли краще залишити.",
        "Temporary files. Usually safe to remove; leave files that are in use.",
    ),
    "node_modules": _info(
        "node_modules",
        REVIEW,
        "Залежності проєкту JavaScript. Відновлюються командою «npm install», але "
        "потрібні для запуску проєкту.",
        "Dependencies of a JavaScript project. 'npm install' restores them, but the "
        "project needs them to run.",
    ),
    ".venv": _info(
        "venv",
        REVIEW,
        "Віртуальне середовище Python. Його можна створити заново, якщо є список залежностей.",
        "A Python virtual environment. It can be recreated from the dependency list.",
    ),
    ".git": _info(
        "git",
        KEEP,
        "Історія репозиторію Git. Видалення знищить усі версії проєкту.",
        "Git history. Deleting it destroys every version of the project.",
    ),
    "steamapps": _info(
        "steam",
        REVIEW,
        "Ігри Steam. Видаляйте гру через Steam, а не вручну.",
        "Steam games. Uninstall a game from Steam rather than deleting it by hand.",
    ),
    "documents": _info(
        "personal",
        KEEP,
        "Ваші документи. TidyAI їх не видаляє.",
        "Your documents. TidyAI never deletes them.",
    ),
    "appdata": _info(
        "appdata",
        KEEP,
        "Налаштування та дані ваших програм. Видаляти цілком не можна; безпечні лише "
        "кеші всередині.",
        "Settings and data of your applications. Never delete it whole; only caches "
        "inside are safe.",
    ),
}

_CACHE = _info(
    "cache",
    SAFE,
    "Кеш: копії даних для пришвидшення. Програма створить їх знову.",
    "A cache: copies kept for speed. The application will rebuild it.",
)

_EXTENSIONS: dict[tuple[str, ...], FileInfo] = {
    (".tmp", ".temp", ".chk"): _info(
        "temporary",
        SAFE,
        "Тимчасовий файл. Якщо його не використовує програма, можна прибрати.",
        "A temporary file. Safe to remove when no program is using it.",
    ),
    (".log", ".etl"): _info(
        "log",
        SAFE,
        "Журнал роботи програми. Потрібен лише для діагностики.",
        "A log file, only needed for troubleshooting.",
    ),
    (".dmp", ".mdmp"): _info(
        "dump",
        SAFE,
        "Знімок пам’яті після збою. Потрібен лише для пошуку причини помилки.",
        "A crash dump, only useful for finding the cause of an error.",
    ),
    (".exe", ".msi", ".msix", ".appx"): _info(
        "program",
        REVIEW,
        "Програма або інсталятор. Старі інсталятори в «Завантаженнях» зазвичай не "
        "потрібні, але перевірте.",
        "A program or installer. Old installers in Downloads are often unneeded, but check first.",
    ),
    (".dll", ".sys", ".drv", ".ocx"): _info(
        "library",
        KEEP,
        "Бібліотека або драйвер, потрібні програмам чи Windows. Не видаляйте.",
        "A library or driver required by programs or Windows. Do not delete it.",
    ),
    (".zip", ".rar", ".7z", ".tar", ".gz"): _info(
        "archive",
        REVIEW,
        "Архів. Якщо вміст уже розпаковано й копія не потрібна, можна прибрати.",
        "An archive. Removable if already extracted and no copy is needed.",
    ),
    (".iso", ".img"): _info(
        "image",
        REVIEW,
        "Образ диска. Зазвичай потрібен один раз для встановлення.",
        "A disk image, usually needed once for an installation.",
    ),
    (".vhd", ".vhdx", ".vmdk", ".vdi"): _info(
        "virtual_disk",
        KEEP,
        "Віртуальний диск (WSL, Docker або віртуальна машина). Усередині можуть бути "
        "всі ваші дані з неї.",
        "A virtual disk (WSL, Docker or a virtual machine). It may hold all of its data.",
    ),
    (".gguf", ".safetensors", ".ckpt", ".pt", ".onnx"): _info(
        "ai_model",
        REVIEW,
        "Модель нейромережі. Її можна завантажити знову, але вона велика.",
        "A neural network model. It can be downloaded again, but it is large.",
    ),
    (".mp4", ".mkv", ".avi", ".mov", ".jpg", ".jpeg", ".png", ".heic", ".raw", ".mp3"): _info(
        "media",
        REVIEW,
        "Фото, відео або музика. Це особисті дані — вирішуйте самі.",
        "Photo, video or music. Personal data: your decision.",
    ),
    (".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".pdf", ".txt", ".odt"): _info(
        "document",
        KEEP,
        "Документ. Може бути важливим — не видаляйте без перегляду.",
        "A document. It may matter; do not delete it without looking.",
    ),
    (".kdbx", ".pem", ".key", ".pfx", ".wallet"): _info(
        "secret",
        KEEP,
        "Паролі, ключі або гаманець. Не видаляйте.",
        "Passwords, keys or a wallet. Do not delete it.",
    ),
    (".pak", ".bin", ".dat", ".db", ".sqlite"): _info(
        "app_data",
        REVIEW,
        "Дані якоїсь програми. Перевірте, якій програмі належить тека.",
        "Application data. Check which program owns the folder.",
    ),
}

_UNKNOWN_FILE = _info(
    "unknown",
    REVIEW,
    "Невідомий тип файлу. Перевірте, до якої програми він належить.",
    "An unknown file type. Check which application it belongs to.",
)
_UNKNOWN_FOLDER = _info(
    "folder",
    REVIEW,
    "Звичайна тека. Відкрийте її та подивіться на вміст.",
    "An ordinary folder. Open it and look at what is inside.",
)
_INSIDE_SYSTEM = ("windows", "program files", "program files (x86)", "programdata")


_PERSONAL = ("documents", "pictures", "desktop", "saved games")
_CACHE_NAMES = frozenset({".cache", "__pycache__", "cache2", "caches", "cache_data"})


#: Named like caches, but programs keep real data there: Store apps put settings
#: and even game saves in ``LocalCache``; ``InstallCache`` holds game content.
_NOT_CACHES = frozenset({"localcache", "installcache"})


def _is_cache_name(name: str) -> bool:
    """``GPUCache`` or ``Code Cache``, but not a project called ``cache-service``."""
    if name in _NOT_CACHES:
        return False
    return name.endswith("cache") or name in _CACHE_NAMES


def _in_system_temp(parents: list[str]) -> bool:
    """Only the real temporary folders; any other "temp" may hold anything."""
    return any(
        part == "temp" and index > 0 and parents[index - 1] in ("local", "windows")
        for index, part in enumerate(parents)
    )


def describe(path: Path, *, is_dir: bool) -> FileInfo:
    """Best offline explanation for a file or folder."""
    name = path.name.lower()
    parts = [part.lower() for part in path.parts]
    parents = parts[:-1]
    if not is_dir and name in _NAMES:
        return _NAMES[name]
    if is_dir and name == "temp":
        system = _in_system_temp([*parents, name])
        return _FOLDERS["temp"] if system else _UNKNOWN_FOLDER
    if is_dir and name in _FOLDERS:
        return _FOLDERS[name]
    if "$recycle.bin" in parents:
        return _FOLDERS["$recycle.bin"]
    in_temp = _in_system_temp(parents)
    in_cache = any(_is_cache_name(part) for part in (parts if is_dir else parents))
    for root in _INSIDE_SYSTEM:
        if root in parents:
            # Known cache locations inside protected trees stay removable.
            return _FOLDERS["temp"] if in_temp else _FOLDERS[root]
    for protected in (".git", "system volume information"):
        if protected in parents:
            return _FOLDERS[protected]
    if any(folder in parents for folder in _PERSONAL):
        return _FOLDERS["documents"]
    suffix = path.suffix.lower()
    if not is_dir:
        for suffixes, info in _EXTENSIONS.items():
            if suffix in suffixes and info.risk is KEEP:
                return info
    if in_cache:
        return _CACHE
    if in_temp:
        return _FOLDERS["temp"]
    for folder in ("node_modules", ".venv", "steamapps"):
        if folder in parents:
            return _FOLDERS[folder]
    if is_dir:
        return _UNKNOWN_FOLDER
    for suffixes, info in _EXTENSIONS.items():
        if suffix in suffixes:
            return info
    return _UNKNOWN_FILE
