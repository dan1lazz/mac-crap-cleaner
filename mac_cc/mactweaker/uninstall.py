"""Поиск приложений и связанных данных для удаления.

Безопасность: модуль только формирует кандидатов; удаление выполняется лишь
после явного выбора пользователя через переданный Deleter. Символические
ссылки не обходятся, защищённые пользовательские данные исключены.
"""
from __future__ import annotations

import fnmatch
import os
import plistlib
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Tuple

from .leftovers import read_bundle_info
from .safety import Deleter, Paths, safe_exists, safe_isdir, safe_lstat, safe_scandir, tree_stats


@dataclass
class RelatedPath:
    path: Path
    kind: str  # support|prefs|caches|logs|savedstate|webkit|httpstorages|container|group|launchagent
    size: int = 0


@dataclass
class AppEntry:
    name: str
    bundle_id: str
    path: Path
    size: int = 0
    related: List[RelatedPath] = field(default_factory=list)
    total_size: int = 0


_DENY_HOME = {
    "documents", "desktop", "pictures", "music", "movies", "public",
    ".ssh", ".gnupg", ".aws", ".config", ".kube", ".docker",
}

#: Самые разделы ~/Library, которые удалять как «связанные» нельзя
#: (удалять можно только их конкретные дочерние элементы).
_DENY_LIB = {
    "keychains", "mail", "messages", "calendars", "contacts", "photos",
    "mobile documents", "application support", "caches", "preferences",
    "logs", "containers", "group containers", "saved application state",
    "httpstorages", "webkit", "launchagents", "application scripts",
}


def _under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return path != root
    except ValueError:
        return False


def _is_link(path: Path) -> bool:
    st = safe_lstat(path)
    return bool(st and stat.S_ISLNK(st.st_mode))


def _size(path: Path) -> int:
    try:
        return int(tree_stats(path, follow_symlinks=False)[0])
    except (OSError, ValueError, TypeError):
        return 0


def _safe_candidate(path: Path, paths: Paths) -> bool:
    try:
        p = Path(os.path.abspath(str(path)))
        home = Path(os.path.abspath(str(paths.home)))
        system_roots = [Path(os.path.abspath(str(paths.sysroot / "Applications"))),
                        Path(os.path.abspath(str(paths.sysroot / "System" / "Applications")))]
        if not (_under(p, home) or p == home or any(_under(p, r) for r in system_roots)):
            return False
        try:
            rel_parts = p.relative_to(home).parts
        except ValueError:
            rel_parts = ()
        if rel_parts and rel_parts[0].lower() in _DENY_HOME:
            return False
        if rel_parts and rel_parts[0].lower() == "library":
            # Library/<раздел> — трогать нельзя; Library/Keychains/... и
            # прочие защищённые разделы тоже; а Library/Caches/<App> можно.
            if len(rel_parts) == 1 or len(rel_parts) == 2:
                return False
            if len(rel_parts) > 2 and rel_parts[1].lower() in {
                    "keychains", "mail", "messages", "calendars", "contacts",
                    "photos", "mobile documents"}:
                return False
        # A candidate may not traverse a symlink at its final component.
        return safe_exists(p) and not _is_link(p)
    except (OSError, ValueError, TypeError):
        return False


def find_related(app: AppEntry, paths: Paths) -> List[RelatedPath]:
    home = Path(paths.home)
    lib = home / "Library"
    bid = app.bundle_id.strip()
    name = app.name.strip()
    variants = {name, name.lower(), name.replace(" ", ""), name.lower().replace(" ", "")}
    ids = {bid} if bid else set()
    candidates = []

    def add(path: Path, kind: str) -> None:
        candidates.append((path, kind))

    for value in variants:
        if value:
            add(lib / "Application Support" / value, "support")
            add(lib / "Caches" / value, "caches")
            add(lib / "Logs" / value, "logs")
            add(lib / "WebKit" / value, "webkit")
    for value in ids:
        add(lib / "Preferences" / (value + ".plist"), "prefs")
        add(lib / "Caches" / value, "caches")
        add(lib / "Saved Application State" / (value + ".savedState"), "savedstate")
        add(lib / "WebKit" / value, "webkit")
        add(lib / "HTTPStorages" / value, "httpstorages")
        add(lib / "HTTPStorages" / (value + ".binarycookies"), "httpstorages")
        add(lib / "Containers" / value, "container")
        add(lib / "Application Scripts" / value, "container")

    group_dir = lib / "Group Containers"
    if ids:
        for entry in safe_scandir(group_dir):
            try:
                group = Path(entry.path)
                if _is_link(group) or not safe_isdir(group):
                    continue
                low = group.name.lower()
                if any(fnmatch.fnmatchcase(low, "*" + x.lower() + "*") for x in ids):
                    add(group, "group")
            except (OSError, ValueError):
                continue

    agents = lib / "LaunchAgents"
    for entry in safe_scandir(agents):
        try:
            p = Path(entry.path)
            if p.suffix.lower() != ".plist" or _is_link(p):
                continue
            with p.open("rb") as fh:
                data = plistlib.load(fh)
            programs = [data.get("Program", "")] + list(data.get("ProgramArguments", []) or [])
            for program in programs:
                if not isinstance(program, str) or not program:
                    continue
                try:
                    target = Path(program)
                    if target.is_absolute() and _under(target, app.path):
                        add(p, "launchagent")
                        break
                except (TypeError, ValueError):
                    continue
        except (OSError, ValueError, plistlib.InvalidFileException):
            continue

    result: List[RelatedPath] = []
    seen = set()
    for candidate, kind in candidates:
        try:
            if not _safe_candidate(candidate, paths):
                continue
            # дедупликация по inode: на регистронезависимой APFS
            # «Telegram» и «telegram» — один и тот же каталог
            st = safe_lstat(candidate)
            key = (st.st_dev, st.st_ino) if st is not None else \
                os.path.realpath(str(candidate))
            if key in seen:
                continue
            seen.add(key)
            result.append(RelatedPath(candidate, kind, _size(candidate)))
        except (OSError, ValueError):
            continue
    return result


def list_apps(paths: Paths, include_system: bool = False, include_sizes: bool = True) -> List[AppEntry]:
    roots = [Path(paths.sysroot) / "Applications", Path(paths.home) / "Applications"]
    if include_system:
        roots.append(Path(paths.sysroot) / "System" / "Applications")
    result: List[AppEntry] = []
    seen = set()
    for root in roots:
        for entry in safe_scandir(root):
            try:
                app_path = Path(entry.path)
                if app_path.suffix.lower() != ".app" or _is_link(app_path) or not safe_isdir(app_path):
                    continue
                real = str(app_path.resolve(strict=True))
                if real in seen:
                    continue
                info = read_bundle_info(app_path)
                if not info or not info.bundle_id:
                    continue
                seen.add(real)
                size = _size(app_path) if include_sizes else 0
                app = AppEntry(info.name, info.bundle_id, app_path, size)
                app.related = find_related(app, paths)
                app.total_size = size + (sum(r.size for r in app.related) if include_sizes else 0)
                result.append(app)
            except (OSError, ValueError, RuntimeError):
                continue
    return sorted(result, key=lambda item: item.total_size, reverse=True)


def build_plan(app: AppEntry) -> List[Path]:
    return [app.path] + [r.path for r in app.related]


def remove_app(app: AppEntry, deleter: Deleter) -> Tuple[int, List[Path]]:
    try:
        return deleter.delete(build_plan(app))
    except OSError:
        return 0, build_plan(app)
