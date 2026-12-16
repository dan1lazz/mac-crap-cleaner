"""
mactweaker.extras — расширенные категории очистки (паритет с mac-cleaner-cli).

Профили basic/dev/aggressive (junk.py) чистят кэши. Этот модуль добавляет
отдельные тематические категории, которые включаются только явно:

    trash            Корзина (safe)
    browser-cache    кэши Chrome/Safari/Firefox/Arc (moderate)
    temp-files       /tmp и /private/var/folders (safe, по умолчанию старше 24 ч)
    downloads        старые файлы в ~/Downloads (risky)
    ios-backups      резервные копии iPhone/iPad (risky)
    mail-attachments вложения Mail (risky)
    language-files   неиспользуемые локализации внутри .app (risky)
    large-files      файлы больше порога в Downloads/Documents/Desktop (risky)
    duplicates       дубликаты файлов (оставляем самую свежую копию) (risky)

Опасные (risky) категории требуют явного согласия: в CLI — --unsafe,
в TUI — переключателя «показывать рискованные». Удаление идёт через
общий safety.Deleter: по умолчанию в Корзину (обратимо), с журналом.

Правила безопасности здесь свои: пути этих категорий лежат в защищённых
пользовательских каталогах (Documents, Application Support, Mail), поэтому
is_safe() их не пропускает. Разрешение даётся ТОЧЕЧНО валидатором
_extra_allowed() только для пути, соответствующего выбранной категории.
"""

from __future__ import annotations

import hashlib
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from .i18n import tr
from .safety import (Deleter, Paths, dir_size, expand_glob, human, is_datavault,
                     matches_exclude, safe_exists, safe_isdir, safe_isfile,
                     safe_lstat, safe_scandir, tree_stats)


# --------------------------------------------------------------------------- #
#  Описание категорий
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class CategorySpec:
    cid: str
    name: str
    group: str
    risk: str                 # safe | moderate | risky
    description: str
    needs_review: bool = False
    default_age_days: Optional[float] = None       # None — без фильтра возраста


CATEGORIES: Tuple[CategorySpec, ...] = (
    CategorySpec("trash", "Корзина", "Базовое", "safe",
                 "содержимое ~/.Trash — удаляется навсегда", needs_review=True),
    CategorySpec("temp-files", "Временные файлы", "Базовое", "safe",
                 "/tmp и /private/var/folders/*/*/T (старше 24 часов)",
                 default_age_days=1.0),
    CategorySpec("browser-cache", "Кэш браузеров", "Браузеры", "moderate",
                 "Chrome, Safari, Firefox, Arc — закройте браузеры заранее"),
    CategorySpec("downloads", "Старые файлы в ~/Downloads", "Пользователь",
                 "risky", "файлы в ~/Downloads старше 30 дней", needs_review=True,
                 default_age_days=30.0),
    CategorySpec("ios-backups", "Резервные копии iOS", "Пользователь", "risky",
                 "бэкапы iPhone/iPad в MobileSync/Backup", needs_review=True),
    CategorySpec("mail-attachments", "Вложения Mail", "Пользователь", "risky",
                 "скачанные вложения почты", needs_review=True),
    CategorySpec("language-files", "Локализации приложений", "Приложения",
                 "risky", "неиспользуемые .lproj внутри .app (ломает подпись!)",
                 needs_review=True),
    CategorySpec("large-files", "Крупные файлы", "Пользователь", "risky",
                 "файлы больше порога в ~/Downloads, ~/Documents, ~/Desktop",
                 needs_review=True),
    CategorySpec("duplicates", "Дубликаты файлов", "Пользователь", "risky",
                 "одинаковые файлы; остаётся самая свежая копия",
                 needs_review=True),
)

CATEGORY_BY_ID: Dict[str, CategorySpec] = {c.cid: c for c in CATEGORIES}
RISKY_LEVELS = ("risky",)

#: Локализации, которые НИКОГДА не удаляются.
KEEP_LPROJ = frozenset({
    "en", "en_US", "en_GB", "pt", "pt_BR", "pt_PT", "Base",
})

#: Расширения, которые точно не являются мусором в ~/Downloads.
DOWNLOAD_SKIP_EXT = frozenset({
    ".app", ".txt", ".md", ".pdf", ".doc", ".docx", ".xls", ".xlsx",
    ".ppt", ".pptx", ".rtf", ".pages", ".numbers", ".key", ".csv",
})


@dataclass
class CategoryTarget:
    """Один кандидат на удаление в расширенной категории."""
    category: str
    path: Path
    display: str = ""
    size: int = 0
    files: int = 1
    mtime: float = 0.0
    risk: str = "safe"
    note: str = ""
    selected: bool = False
    kind: str = "path"          # path | trash-exit
    locked: bool = False        # дубликат, оставленный как оригинал (не удаляем)

    @property
    def label(self) -> str:
        return self.display or self.path.name

    @property
    def age_days(self) -> float:
        return (time.time() - self.mtime) / 86400.0 if self.mtime else 0.0

    def preview(self, paths: Paths, limit: int = 2) -> str:
        return paths.short(self.path)


@dataclass
class CategoryScanResult:
    targets: List[CategoryTarget] = field(default_factory=list)
    errors: List[Dict[str, str]] = field(default_factory=list)
    skipped: List[Dict[str, str]] = field(default_factory=list)


# --------------------------------------------------------------------------- #
#  Точечная валидация путей
# --------------------------------------------------------------------------- #

def _under(p: Path, root: Path) -> bool:
    try:
        s, r = str(p), str(root)
        return s == r or s.startswith(r + os.sep)
    except (TypeError, ValueError):
        return False


def _extra_allowed(cat: str, p: Path, paths: Paths) -> bool:
    """Разрешён ли этот путь именно для этой категории.

    is_safe() намеренно защищает Documents/Application Support/Containers;
    для расширенных категорий пользователь явно выбрал категорию, поэтому
    проверяем точное соответствие ожидаемому расположению.
    """
    try:
        p = Path(p)
        lp = str(p)
    except (TypeError, ValueError):
        return False
    if is_datavault(p):
        return False
    if cat == "trash":
        return _under(p, paths.trash)
    if cat == "temp-files":
        k = paths.sysroot
        return (_under(p, k / "tmp") or _under(p, k / "private" / "tmp")
                or _under(p, k / "private" / "var" / "folders"))
    if cat == "browser-cache":
        lib = str(paths.lib)
        prefixes = (
            f"{lib}/Caches/Google/Chrome",
            f"{lib}/Caches/com.apple.Safari",
            f"{lib}/Caches/Firefox",
            f"{lib}/Caches/company.thebrowser.Browser",
            f"{lib}/Application Support/Google/Chrome",
            f"{lib}/Application Support/Firefox",
        )
        return any(lp == x or lp.startswith(x + os.sep) for x in prefixes)
    if cat == "downloads":
        return _under(p, paths.downloads)
    if cat == "ios-backups":
        return _under(p, paths.lib / "Application Support" / "MobileSync" / "Backup")
    if cat == "mail-attachments":
        return (_under(p, paths.lib / "Containers" / "com.apple.mail" / "Data"
                       / "Library" / "Mail Downloads")
                or (lp.startswith(str(paths.lib / "Mail") + os.sep)
                    and ("/MailData/Attachments/" in lp
                         or "/Attachments/" in lp)))
    if cat == "language-files":
        return lp.endswith(".lproj") and ".app/Contents/Resources/" in lp
    if cat == "large-files":
        return (_under(p, paths.downloads) or _under(p, paths.home / "Documents")
                or _under(p, paths.home / "Desktop"))
    if cat == "duplicates":
        return (_under(p, paths.downloads) or _under(p, paths.home / "Documents")
                or _under(p, paths.home / "Desktop"))
    return False


# --------------------------------------------------------------------------- #
#  Сканеры категорий
# --------------------------------------------------------------------------- #

def _stat_file(p: Path) -> Tuple[int, float]:
    st = safe_lstat(p)
    if st is None:
        return 0, 0.0
    return int(st.st_size), float(st.st_mtime)


def _target(cat: str, p: Path, paths: Paths, spec: CategorySpec,
            selected: bool = False, display: str = "",
            size: Optional[int] = None, files: Optional[int] = None,
            mtime: Optional[float] = None, note: str = "") -> CategoryTarget:
    if size is None:
        if safe_isdir(p):
            s, c, m, _trunc = tree_stats(p, report_truncation=True)
            size, files, mtime = s, c, m
        else:
            size, mtime = _stat_file(p)
            files = 1 if mtime else 0
    return CategoryTarget(category=cat, path=p, display=display or p.name,
                          size=size, files=files or 0, mtime=mtime or 0.0,
                          risk=spec.risk, note=note,
                          selected=selected and not spec.risk == "risky",
                          kind="trash-exit" if cat == "trash" else "path")


def _scan_trash(paths: Paths, spec: CategorySpec, cfg: dict,
                excludes: Sequence[str]) -> List[CategoryTarget]:
    out: List[CategoryTarget] = []
    for e in safe_scandir(paths.trash):
        p = Path(e.path)
        if matches_exclude(p, excludes) or not _extra_allowed("trash", p, paths):
            continue
        t = _target(spec.cid, p, paths, spec, selected=True)
        t.selected = True
        out.append(t)
    return out


def _scan_temp(paths: Paths, spec: CategorySpec, cfg: dict,
               excludes: Sequence[str]) -> List[CategoryTarget]:
    min_age = cfg.get("tempFilesMinAgeHours", 24.0) / 24.0
    if cfg.get("tempFilesMinAgeHours") is None:
        min_age = spec.default_age_days or 1.0
    cutoff = time.time() - min_age * 86400
    roots: List[Path] = [paths.sysroot / "tmp",
                         paths.sysroot / "private" / "var" / "folders"]
    out: List[CategoryTarget] = []
    seen: set = set()

    def add_dir(dirpath: Path, depth: int = 0) -> None:
        for e in safe_scandir(dirpath):
            p = Path(e.path)
            try:
                if e.is_symlink():
                    continue
                is_dir = e.is_dir(follow_symlinks=False)
                st = safe_lstat(p)
                if st is None:
                    continue
            except OSError:
                continue
            # var/folders/<xx>/<yy>/T — обходим только до каталога T
            if is_dir and depth == 0 and "folders" in str(dirpath):
                if e.name == "T":
                    add_dir(p, depth=1)
                else:
                    add_dir(p, depth=0)
                continue
            if str(p) in seen:
                continue
            if is_dir and depth == 0:
                # верхний уровень /tmp: заходим внутрь только на 1 уровень
                add_dir(p, depth=1)
                continue
            if st.st_mtime > cutoff:
                continue
            if matches_exclude(p, excludes):
                continue
            seen.add(str(p))
            t = _target(spec.cid, p, paths, spec, selected=True,
                        mtime=st.st_mtime, size=st.st_size if not is_dir else None,
                        files=1 if not is_dir else None)
            out.append(t)

    for r in roots:
        if safe_isdir(r):
            add_dir(r, 0)
    return out


def _scan_browser(paths: Paths, spec: CategorySpec, cfg: dict,
                  excludes: Sequence[str]) -> List[CategoryTarget]:
    lib = paths.lib
    pats = [
        str(lib / "Caches" / "Google" / "Chrome"),
        str(lib / "Caches" / "com.apple.Safari"),
        str(lib / "Caches" / "Firefox"),
        str(lib / "Caches" / "company.thebrowser.Browser"),
        str(lib / "Application Support" / "Google" / "Chrome" / "*" / "Cache"),
        str(lib / "Application Support" / "Google" / "Chrome" / "*" / "Code Cache"),
        str(lib / "Application Support" / "Google" / "Chrome" / "*" / "GPUCache"),
    ]
    out: List[CategoryTarget] = []
    seen: set = set()
    for pat in pats:
        for p in expand_glob(pat, paths, ()):
            if str(p) in seen:
                continue
            if not _extra_allowed("browser-cache", p, paths):
                continue
            if matches_exclude(p, excludes):
                continue
            seen.add(str(p))
            out.append(_target(spec.cid, p, paths, spec, selected=True))
    return out


def _scan_downloads(paths: Paths, spec: CategorySpec, cfg: dict,
                    excludes: Sequence[str]) -> List[CategoryTarget]:
    days = cfg.get("downloadsDaysOld")
    if days is None:
        days = spec.default_age_days if spec.default_age_days is not None else 30.0
    cutoff = time.time() - float(days) * 86400
    out: List[CategoryTarget] = []
    for e in safe_scandir(paths.downloads):
        p = Path(e.path)
        try:
            if e.is_symlink() or e.is_dir(follow_symlinks=False):
                continue
        except OSError:
            continue
        st = safe_lstat(p)
        if st is None or st.st_mtime > cutoff:
            continue
        if matches_exclude(p, excludes):
            continue
        out.append(_target(spec.cid, p, paths, spec,
                           selected=False, mtime=st.st_mtime, size=st.st_size,
                           display=e.name))
    return out


def _scan_ios_backups(paths: Paths, spec: CategorySpec, cfg: dict,
                      excludes: Sequence[str]) -> List[CategoryTarget]:
    root = paths.lib / "Application Support" / "MobileSync" / "Backup"
    out: List[CategoryTarget] = []
    for e in safe_scandir(root):
        p = Path(e.path)
        try:
            if e.is_symlink():
                continue
        except OSError:
            continue
        if matches_exclude(p, excludes):
            continue
        name = e.name
        shown = name[:8] + "…" if len(name) > 8 else name
        # iOS-бэкап: маскируем идентификатор устройства в интерфейсе
        t = _target(spec.cid, p, paths, spec, selected=False, display=shown)
        t.note = e.name           # полное имя доступно в JSON/отладке
        out.append(t)
    return out


def _scan_mail_attachments(paths: Paths, spec: CategorySpec, cfg: dict,
                           excludes: Sequence[str]) -> List[CategoryTarget]:
    lib = paths.lib
    pats = [
        str(lib / "Containers" / "com.apple.mail" / "Data" / "Library"
            / "Mail Downloads" / "*"),
        str(lib / "Mail" / "*" / "MailData" / "Attachments" / "*"),
        str(lib / "Mail" / "*" / "MailData" / "Attachments" / "*" / "*"),
    ]
    out: List[CategoryTarget] = []
    seen: set = set()
    for pat in pats:
        for p in expand_glob(pat, paths, ()):
            if str(p) in seen:
                continue
            if not _extra_allowed("mail-attachments", p, paths):
                continue
            if matches_exclude(p, excludes):
                continue
            seen.add(str(p))
            out.append(_target(spec.cid, p, paths, spec, selected=False))
    return out


def _scan_language_files(paths: Paths, spec: CategorySpec, cfg: dict,
                         excludes: Sequence[str]) -> List[CategoryTarget]:
    out: List[CategoryTarget] = []
    app_roots = [paths.sysroot / "Applications", paths.home / "Applications"]
    for root in app_roots:
        if not safe_isdir(root):
            continue
        for e in safe_scandir(root):
            try:
                if e.is_symlink() or not e.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if not e.name.endswith(".app"):
                continue
            app = Path(e.path)
            res = app / "Contents" / "Resources"
            if not safe_isdir(res):
                continue
            for le in safe_scandir(res):
                try:
                    if not le.name.endswith(".lproj") or not le.is_dir(
                            follow_symlinks=False):
                        continue
                except OSError:
                    continue
                stem = le.name[:-6]
                if stem in KEEP_LPROJ:
                    continue
                p = Path(le.path)
                if matches_exclude(p, excludes):
                    continue
                t = _target(spec.cid, p, paths, spec, selected=False,
                            display=f"{e.name[:-4]} → {le.name}")
                out.append(t)
    return out


def _walk_files(roots: Sequence[Path], max_depth: int) -> List[Path]:
    """Файлы (не симлинки) до глубины max_depth; скрытые пропускаются."""
    out: List[Path] = []
    seen: set = set()

    def visit(d: Path, depth: int) -> None:
        for e in safe_scandir(d):
            p = Path(e.path)
            try:
                if e.is_symlink() or e.name.startswith("."):
                    continue
                is_dir = e.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                if depth < max_depth:
                    visit(p, depth + 1)
                continue
            if not safe_isfile(p):
                continue
            try:
                st = safe_lstat(p)
                if st is None or str(p) in seen:
                    continue
            except OSError:
                continue
            seen.add(str(p))
            out.append(p)

    for r in roots:
        if safe_isdir(r):
            visit(Path(r), 0)
    return out


def _scan_large_files(paths: Paths, spec: CategorySpec, cfg: dict,
                      excludes: Sequence[str]) -> List[CategoryTarget]:
    min_mb = cfg.get("largeFilesMinSizeMb", 500)
    min_bytes = int(float(min_mb) * 1024 * 1024)
    roots = [paths.downloads, paths.home / "Documents", paths.home / "Desktop"]
    out: List[CategoryTarget] = []
    for p in _walk_files(roots, 3):
        if matches_exclude(p, excludes):
            continue
        size, mtime = _stat_file(p)
        if size < min_bytes:
            continue
        out.append(_target(spec.cid, p, paths, spec, selected=False,
                           size=size, files=1, mtime=mtime))
    out.sort(key=lambda t: -t.size)
    return out


def _file_hash(p: Path, limit: Optional[int] = None) -> Optional[str]:
    h = hashlib.sha1()
    try:
        with open(p, "rb") as fh:
            left = limit
            while True:
                chunk = fh.read(65536 if left is None or left > 65536 else left)
                if not chunk:
                    break
                h.update(chunk)
                if left is not None:
                    left -= len(chunk)
                    if left <= 0:
                        break
    except OSError:
        return None
    return h.hexdigest()


def _scan_duplicates(paths: Paths, spec: CategorySpec, cfg: dict,
                     excludes: Sequence[str]) -> List[CategoryTarget]:
    min_mb = cfg.get("duplicatesMinSizeMb", 1)
    min_bytes = int(float(min_mb) * 1024 * 1024)
    roots = [paths.downloads, paths.home / "Documents", paths.home / "Desktop"]
    by_size: Dict[int, List[Path]] = {}
    for p in _walk_files(roots, 5):
        if matches_exclude(p, excludes):
            continue
        size, _ = _stat_file(p)
        if size < min_bytes:
            continue
        by_size.setdefault(size, []).append(p)

    out: List[CategoryTarget] = []
    for size, group in by_size.items():
        if len(group) < 2:
            continue
        # быстрый фильтр по первым 64 КБ, затем полный хеш
        by_head: Dict[Tuple[str, str], List[Path]] = {}
        for p in group:
            hd = _file_hash(p, 65536)
            if hd is None:
                continue
            by_head.setdefault((hd, str(size)), []).append(p)
        for _key, cands in by_head.items():
            if len(cands) < 2:
                continue
            by_full: Dict[str, List[Path]] = {}
            for p in cands:
                fh = _file_hash(p)
                if fh is None:
                    continue
                by_full.setdefault(fh, []).append(p)
            for _fh, same in by_full.items():
                if len(same) < 2:
                    continue
                # оставляем самую свежую копию
                same.sort(key=lambda x: (_stat_file(x)[1], str(x)), reverse=True)
                for p in same[1:]:
                    _, mt = _stat_file(p)
                    out.append(_target(spec.cid, p, paths, spec, selected=False,
                                       size=size, files=1, mtime=mt))
    out.sort(key=lambda t: -t.size)
    return out


_SCANNERS = {
    "trash": _scan_trash,
    "temp-files": _scan_temp,
    "browser-cache": _scan_browser,
    "downloads": _scan_downloads,
    "ios-backups": _scan_ios_backups,
    "mail-attachments": _scan_mail_attachments,
    "language-files": _scan_language_files,
    "large-files": _scan_large_files,
    "duplicates": _scan_duplicates,
}


# --------------------------------------------------------------------------- #
#  Публичный API
# --------------------------------------------------------------------------- #

def list_categories() -> List[CategorySpec]:
    return list(CATEGORIES)


def is_risky(cid: str) -> bool:
    spec = CATEGORY_BY_ID.get(cid)
    return bool(spec and spec.risk == "risky")


def resolve_category_ids(ids: Optional[Sequence[str]],
                         include_risky: bool = False) -> Tuple[List[str], List[Dict[str, str]]]:
    """Развернуть список id (можно 'all') в конкретные категории.

    Возвращает (включённые, пропущенные с причиной). Рискованные категории
    без явного включения пропускаются (RISK_NOT_ENABLED).
    """
    skipped: List[Dict[str, str]] = []
    if not ids or "all" in ids:
        chosen = [c.cid for c in CATEGORIES]
    else:
        chosen = []
        for raw in ids:
            cid = raw.strip().lower()
            if cid not in CATEGORY_BY_ID:
                skipped.append({"category": cid, "reason": "unknown category"})
                continue
            if cid not in chosen:
                chosen.append(cid)
    out: List[str] = []
    for cid in chosen:
        if CATEGORY_BY_ID[cid].risk == "risky" and not include_risky:
            skipped.append({"category": cid, "reason": "RISK_NOT_ENABLED"})
            continue
        out.append(cid)
    return out, skipped


def revalidate(t: CategoryTarget, paths: Paths) -> bool:
    """Перепроверить кандидата прямо перед удалением (путь не подменён)."""
    p = Path(t.path)
    if not safe_exists(p):
        return False
    if not _extra_allowed(t.category, p, paths):
        return False
    if safe_lstat(p) is None:
        return False
    try:
        if p.is_symlink():
            return False
    except OSError:
        return False
    return True


def scan_categories(paths: Paths,
                    ids: Optional[Sequence[str]] = None,
                    include_risky: bool = False,
                    settings: Optional[dict] = None,
                    excludes: Sequence[str] = (),
                    progress=None) -> CategoryScanResult:
    """Просканировать расширенные категории."""
    res = CategoryScanResult()
    cfg = settings or {}
    chosen, skipped = resolve_category_ids(ids, include_risky=include_risky)
    res.skipped.extend(skipped)
    total = len(chosen)
    seen: Dict[str, int] = {}
    for i, cid in enumerate(chosen):
        spec = CATEGORY_BY_ID[cid]
        if progress:
            progress(i, total, spec.name)
        fn = _SCANNERS.get(cid)
        if fn is None:
            continue
        try:
            targets = fn(paths, spec, cfg, excludes)
        except Exception as exc:  # noqa: BLE001 — одна категория не валит скан
            res.errors.append({"category": cid, "error": str(exc)[:160]})
            continue
        res.targets.extend(targets)
    if progress:
        progress(total, total, "")
    res.targets.sort(key=lambda t: -t.size)
    return res


def group_by_category(targets: Sequence[CategoryTarget]) -> Dict[str, List[CategoryTarget]]:
    out: Dict[str, List[CategoryTarget]] = {}
    for t in targets:
        out.setdefault(t.category, []).append(t)
    for v in out.values():
        v.sort(key=lambda x: -x.size)
    return out


def selected_targets(targets: Sequence[CategoryTarget]) -> List[CategoryTarget]:
    return [t for t in targets if t.selected and not t.locked]


def clean_targets(targets: Sequence[CategoryTarget], deleter: Deleter,
                  paths: Optional[Paths] = None) -> Tuple[int, int, int]:
    """Удалить отмеченные цели расширенных категорий.

    Корзина (trash) чистится навсегда: Deleter с mode='hard' (уважает dry).
    Остальное — тем режимом, что задан у deleter (по умолчанию в Корзину).
    Возвращает (освобождено байт, ошибок, пропущено).
    """
    freed = errors = skipped = 0
    sel = [t for t in targets if t.selected and not t.locked]
    trash_targets = [t for t in sel if t.kind == "trash-exit"]
    other = [t for t in sel if t.kind != "trash-exit"]

    if trash_targets:
        hard = deleter if deleter.mode == "hard" else Deleter(
            deleter.paths, mode="hard" if deleter.mode != "dry" else "dry",
            use_sudo=deleter.use_sudo, journal=deleter.journal)
        paths_list = [t.path for t in trash_targets]
        f, failed = hard.delete(paths_list)
        freed += f
        skipped += len(failed)

    if other:
        if paths is not None:
            keep = [t for t in other if revalidate(t, paths)]
            skipped += len(other) - len(keep)
        else:
            keep = other
        by_mode = deleter
        f, failed = by_mode.delete([t.path for t in keep])
        freed += f
        skipped += len(failed)
    return freed, errors, skipped


def scan_summary(result: CategoryScanResult) -> List[Dict[str, object]]:
    """Сводка по категориям для JSON/CLI-вывода."""
    grouped = group_by_category(result.targets)
    rows: List[Dict[str, object]] = []
    for spec in CATEGORIES:
        items = grouped.get(spec.cid, [])
        if not items and spec.cid not in {s.get("category") for s in result.skipped}:
            continue
        rows.append({
            "id": spec.cid,
            "name": spec.name,
            "group": spec.group,
            "safetyLevel": spec.risk,
            "totalSize": sum(t.size for t in items),
            "itemCount": len(items),
            "items": items,
        })
    return rows
