from __future__ import annotations

import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from .safety import (Paths, is_safe, matches_exclude, safe_exists, safe_isdir,
                     safe_islink, safe_scandir, safe_isfile, tree_stats)


@dataclass
class RepoItem:
    path: Path
    category: str
    label: str
    size: int = 0
    files: int = 0
    mtime: float = 0.0
    risk: str = "moderate"
    note: str = ""
    selected: bool = False
    parent: Optional[Path] = None


REPO_CATEGORIES: Dict[str, Dict[str, str]] = {
    "node-modules": {"label": "node_modules", "risk": "moderate", "description": "Зависимости Node.js рядом с package.json"},
    "node-build-artifacts": {"label": "Артефакты сборки Node.js", "risk": "moderate", "description": "Каталоги сборки и кэши проекта Node.js"},
    "rust-artifacts": {"label": "Артефакты Rust", "risk": "moderate", "description": "Каталог target рядом с Cargo.toml"},
    "go-artifacts": {"label": "Артефакты Go", "risk": "moderate", "description": "Игнорируемые Git каталоги bin и dist"},
    "git-worktrees": {"label": "Git worktrees", "risk": "risky", "description": "Осиротевшие или давно не использовавшиеся рабочие деревья"},
}


def default_roots(paths) -> List[Path]:
    out = []
    try:
        for name in ("Projects", "Developer", "Code", "dev", "workspace", "repos"):
            p = Path(paths.home) / name
            if safe_isdir(p) and not safe_islink(p):
                out.append(p)
    except (OSError, TypeError, ValueError):
        pass
    return out


def _regular_marker(parent: Path, name: str) -> bool:
    p = parent / name
    if safe_islink(p):
        return False
    try:
        return safe_isfile(p)
    except OSError:
        return False


def _git_ignored(parent: Path, name: str) -> bool:
    try:
        ignored = subprocess.run(["git", "-C", str(parent), "check-ignore", "-q", "--", name],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 timeout=5, check=False)
        if ignored.returncode != 0:
            return False
        tracked = subprocess.run(["git", "-C", str(parent), "ls-files", "--error-unmatch", "--", name],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                timeout=5, check=False)
        return tracked.returncode != 0
    except (OSError, subprocess.SubprocessError):
        return False


def _nested_git(path: Path, skip_top: bool = False) -> bool:
    """Есть ли внутри каталога вложенный .git.

    skip_top=True — не считать самый верхний .git (linked worktree всегда
    содержит .git-файл в корне: это не вложенный репозиторий).
    """
    stack = [path]
    while stack:
        current = stack.pop()
        for ent in safe_scandir(current):
            try:
                p = Path(ent.path)
                if ent.name == ".git":
                    if skip_top and current == path:
                        continue
                    return True
                if ent.is_dir(follow_symlinks=False) and not ent.is_symlink():
                    stack.append(p)
            except OSError:
                continue
    return False


def _eligible(path: Path, paths, excludes, skip_top_git: bool = False) -> bool:
    try:
        return (safe_exists(path) and not safe_islink(path) and safe_isdir(path)
                and is_safe(path, paths) and not matches_exclude(path, excludes)
                and not _nested_git(path, skip_top=skip_top_git))
    except (OSError, ValueError, TypeError):
        return False


def _walk_markers(roots: Sequence[Path]):
    for root in roots:
        if safe_islink(root) or not safe_isdir(root):
            continue
        stack = [(root, 0)]
        while stack:
            directory, depth = stack.pop()
            yield directory
            if depth >= 4:
                continue
            for entry in safe_scandir(directory):
                try:
                    if entry.name in (".git", "node_modules") or entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        stack.append((Path(entry.path), depth + 1))
                except OSError:
                    continue


def _worktrees(roots: Sequence[Path], paths, excludes, min_age_days):
    """Связанные git worktrees: осиротевшие (нет каталога) и устаревшие.

    Для каждой записи <repo>/.git/worktrees/<name>/gitdir читаем путь к
    .git-файлу worktree. Если самого каталога уже нет — запись «осиротевшая»,
    её полезно вычистить (репозиторий держит ссылку). Если каталог есть и
    не менялся дольше порога — «устаревшая».
    """
    cutoff = time.time() - (min_age_days if min_age_days is not None else 7) * 86400
    seen = set()
    for root in roots:
        if safe_islink(root):
            continue
        # Метаданные worktree: <repo>/.git/worktrees/<name>/gitdir
        stack = [(root, 0)]
        while stack:
            d, depth = stack.pop()
            meta = d / ".git" / "worktrees"
            for wt in safe_scandir(meta):
                try:
                    gd = Path(wt.path) / "gitdir"
                    if safe_islink(gd) or not safe_isfile(gd):
                        continue
                    content = gd.read_text(errors="replace").strip()
                    if not content:
                        continue
                    linked_git = Path(content)
                    if not linked_git.is_absolute():
                        linked_git = (Path(wt.path) / linked_git).resolve()
                    target = linked_git.parent
                    key = ("wt-meta", str(wt.path))
                    if key in seen:
                        continue
                    seen.add(key)
                    if not safe_exists(target):
                        # осиротевшая запись: самого worktree нет, но репозиторий
                        # всё ещё держит ссылку — чистим метаданные записи
                        if _eligible(Path(wt.path), paths, excludes):
                            yield Path(wt.path)
                        continue
                    if _eligible(target, paths, excludes, skip_top_git=True):
                        _s, _f, mt = tree_stats(target)
                        if mt < cutoff:
                            yield target
                except (OSError, ValueError):
                    continue
            if depth < 6:
                for e in safe_scandir(d):
                    try:
                        if e.name != ".git" and not e.is_symlink() and e.is_dir(follow_symlinks=False):
                            stack.append((Path(e.path), depth + 1))
                    except OSError:
                        pass
        for name in (".claude/worktrees", ".cursor/worktrees", ".codex/worktrees"):
            base = root / name
            for e in safe_scandir(base):
                try:
                    p = Path(e.path)
                    st = os.lstat(p)
                    if (not e.is_symlink() and e.is_dir(follow_symlinks=False)
                            and st.st_mtime < cutoff
                            and _eligible(p, paths, excludes, skip_top_git=True)):
                        yield p
                except OSError:
                    continue


def scan_repo_artifacts(paths, categories: Optional[Sequence[str]] = None,
                        roots: Optional[Sequence[Path]] = None,
                        min_age_days: Optional[float] = None,
                        excludes: Sequence[str] = (), include_go: bool = False,
                        progress=None) -> List[RepoItem]:
    wanted = set(categories) if categories is not None else set(REPO_CATEGORIES)
    roots = list(roots) if roots is not None else default_roots(paths)
    found: Dict[tuple, RepoItem] = {}
    cutoff = time.time() - (30 if min_age_days is None else min_age_days) * 86400
    markers = list(_walk_markers(roots))
    total = len(markers)
    for done, parent in enumerate(markers, 1):
        if progress:
            try:
                progress(done, total, str(parent))
            except Exception:
                pass
        try:
            specs = []
            if "node-modules" in wanted and _regular_marker(parent, "package.json"):
                specs.append(("node-modules", "node_modules", "node_modules рядом с package.json", False, True))
            if "node-build-artifacts" in wanted and _regular_marker(parent, "package.json"):
                for n in (".next", ".turbo", ".parcel-cache"):
                    specs.append(("node-build-artifacts", n, f"Артефакты {n} рядом с package.json", False, False))
                for n in ("coverage", "dist", "build", "out", ".cache"):
                    specs.append(("node-build-artifacts", n, f"Игнорируемые артефакты {n} рядом с package.json", True, False))
            if "rust-artifacts" in wanted and _regular_marker(parent, "Cargo.toml"):
                specs.append(("rust-artifacts", "target", "Каталог target рядом с Cargo.toml", False, False))
            if ("go-artifacts" in wanted and (include_go or categories is not None and "go-artifacts" in categories)
                    and _regular_marker(parent, "go.mod")):
                for n in ("bin", "dist"):
                    specs.append(("go-artifacts", n, f"Игнорируемые артефакты Go {n} рядом с go.mod", True, False))
            for cat, name, label, ignored, age_rule in specs:
                p = parent / name
                if not _eligible(p, paths, excludes) or not _regular_marker(parent, {"node-modules":"package.json", "node-build-artifacts":"package.json", "rust-artifacts":"Cargo.toml", "go-artifacts":"go.mod"}[cat]):
                    continue
                if ignored and not _git_ignored(parent, name):
                    continue
                size, files, mt = tree_stats(p)
                if age_rule and max(parent.stat().st_mtime, mt) > cutoff:
                    continue
                found[(cat, str(p))] = RepoItem(p, cat, label, size, files, mt, REPO_CATEGORIES[cat]["risk"], parent=parent)
        except (OSError, ValueError):
            continue
    if "git-worktrees" in wanted:
        for p in _worktrees(roots, paths, excludes, min_age_days):
            size, files, mt = tree_stats(p)
            if ".git/worktrees" in str(p).replace(os.sep, "/"):
                label = "Осиротевшая запись git worktree (каталог уже удалён)"
            else:
                label = "Устаревший или осиротевший Git worktree"
            found[("git-worktrees", str(p))] = RepoItem(
                p, "git-worktrees", label, size, files, mt, "risky",
                parent=p.parent)
    return sorted(found.values(), key=lambda item: item.size, reverse=True)


def revalidate(item: RepoItem, paths) -> bool:
    try:
        p = item.path
        if item.category == "git-worktrees":
            if not safe_exists(p) or safe_islink(p) or not safe_isdir(p):
                return False
            # либо запись .git/worktrees/<name>, либо каталог worktree
            return is_safe(p, paths) and not _nested_git(
                p, skip_top=".git/worktrees" not in str(p).replace(os.sep, "/"))
        if not safe_exists(p) or safe_islink(p) or not safe_isdir(p) or not is_safe(p, paths) or _nested_git(p):
            return False
        parent = item.parent or p.parent
        markers = {"node-modules": "package.json", "node-build-artifacts": "package.json",
                   "rust-artifacts": "Cargo.toml", "go-artifacts": "go.mod"}
        if item.category in markers and not _regular_marker(parent, markers[item.category]):
            return False
        if item.category in ("node-build-artifacts", "go-artifacts"):
            generic = {"coverage", "dist", "build", "out", ".cache", "bin"}
            if p.name in generic and not _git_ignored(parent, p.name):
                return False
        return True
    except (OSError, ValueError, TypeError):
        return False
