"""
mactweaker.config — пользовательские настройки в ~/.mac_tweaker/config.json.

Один JSON-файл на всё: язык интерфейса (ключ "lang", его пишет i18n.py),
пороги сканеров и правила исключений. Настройки читаются один раз и
подмешиваются поверх значений по умолчанию — старые файлы с одним "lang"
продолжают работать.

Ключи (все необязательные):
    lang                    ru | en
    downloadsDaysOld        1..365, по умолчанию 30
    largeFilesMinSizeMb     1..102400, по умолчанию 500
    duplicatesMinSizeMb     0.1..102400, по умолчанию 1
    tempFilesMinAgeHours    0..720, по умолчанию 24
    nodeModulesDaysOld      0..365, по умолчанию 30
    projectScanMaxDepth     0..16, по умолчанию 4
    excludePaths            список glob-масок (путь или имя)
    includeEcosystems       ["go"] — включить Go-артефакты по умолчанию
    extraPaths              {"projects": [...], "nodeModules": [...]}
    defaultCategories       список id категорий или null (все безопасные)
    excludeCategories       список id, которые всегда пропускать
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Dict, List, Optional

from .i18n import config_path

DEFAULTS: Dict[str, object] = {
    "downloadsDaysOld": 30,
    "largeFilesMinSizeMb": 500,
    "duplicatesMinSizeMb": 1,
    "tempFilesMinAgeHours": 24,
    "nodeModulesDaysOld": 30,
    "projectScanMaxDepth": 4,
    "excludePaths": [],
    "includeEcosystems": [],
    "extraPaths": {"projects": [], "nodeModules": []},
    "defaultCategories": None,
    "excludeCategories": [],
}

#: Допустимые пределы числовых настроек: ключ → (минимум, максимум).
LIMITS: Dict[str, tuple] = {
    "downloadsDaysOld": (1, 365),
    "largeFilesMinSizeMb": (1, 102400),
    "duplicatesMinSizeMb": (0.1, 102400),
    "tempFilesMinAgeHours": (0, 720),
    "nodeModulesDaysOld": (0, 365),
    "projectScanMaxDepth": (0, 16),
}

#: Стартовый список корней проектов для `config --init`.
DEFAULT_PROJECT_ROOTS = ["~/Projects", "~/Developer", "~/Code"]


def load(paths=None) -> Dict[str, object]:
    """Прочитать конфиг, подмешав значения по умолчанию."""
    cfg: Dict[str, object] = dict(DEFAULTS)
    cfg["extraPaths"] = dict(DEFAULTS["extraPaths"])  # type: ignore[arg-type]
    cfg["excludePaths"] = []
    cfg["includeEcosystems"] = []
    cfg["excludeCategories"] = []
    p = config_path(paths)
    try:
        raw = json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return cfg
    if not isinstance(raw, dict):
        return cfg
    for k, v in raw.items():
        if k in DEFAULTS:
            cfg[k] = v
        elif k == "lang":
            cfg[k] = v
    # extraPaths: словарь с двумя списками
    ep = raw.get("extraPaths")
    if isinstance(ep, dict):
        merged = dict(DEFAULTS["extraPaths"])  # type: ignore[arg-type]
        for key in ("projects", "nodeModules"):
            if isinstance(ep.get(key), list):
                merged[key] = [str(x) for x in ep[key] if isinstance(x, str)]
        cfg["extraPaths"] = merged
    for key in ("excludePaths", "includeEcosystems", "excludeCategories"):
        if isinstance(cfg.get(key), list):
            cfg[key] = [str(x) for x in cfg[key] if isinstance(x, str)]  # type: ignore[union-attr]
    return cfg


def validate(cfg: Dict[str, object]) -> List[str]:
    """Проверить и подрезать значения. Возвращает список предупреждений."""
    warnings: List[str] = []
    for key, (lo, hi) in LIMITS.items():
        val = cfg.get(key)
        try:
            num = float(val)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            warnings.append(f"{key}: не число, используется значение по умолчанию")
            cfg[key] = DEFAULTS[key]
            continue
        clamped = max(lo, min(hi, num))
        if clamped != num:
            warnings.append(f"{key}: {num} вне диапазона {lo}..{hi}, "
                            f"используется {clamped}")
        cfg[key] = int(clamped) if float(clamped).is_integer() and lo >= 1 \
            else clamped
    # extraPaths: не больше 50 путей на список
    ep = cfg.get("extraPaths")
    if isinstance(ep, dict):
        for key in ("projects", "nodeModules"):
            vals = ep.get(key)
            if isinstance(vals, list) and len(vals) > 50:
                warnings.append(f"extraPaths.{key}: обрезано до 50 путей")
                ep[key] = vals[:50]
    return warnings


def save(cfg: Dict[str, object], paths=None) -> bool:
    """Записать конфиг (сливая с существующим, чтобы не потерять lang)."""
    p = config_path(paths)
    data: Dict[str, object] = {}
    try:
        if Path(p).exists():
            loaded = json.loads(Path(p).read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
    except (OSError, ValueError):
        data = {}
    for k, v in cfg.items():
        if k in DEFAULTS or k == "lang":
            data[k] = v
    try:
        Path(p).parent.mkdir(parents=True, exist_ok=True)
        Path(p).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                           encoding="utf-8")
        return True
    except OSError:
        return False


def init_config(paths=None, overwrite: bool = False) -> tuple:
    """Создать конфиг со стартовыми значениями. Возвращает (ok, путь)."""
    p = config_path(paths)
    if Path(p).exists() and not overwrite:
        return True, str(p)
    cfg = load(paths)
    cfg["extraPaths"] = {
        "projects": list(DEFAULT_PROJECT_ROOTS),
        "nodeModules": list(DEFAULT_PROJECT_ROOTS),
    }
    # сохраняем имеющийся язык, если он был
    return save(cfg, paths), str(p)


def project_roots(paths, cfg: Optional[Dict[str, object]] = None) -> List[Path]:
    """Корни для поиска проектов: extraPaths + стандартные существующие."""
    cfg = cfg or load(paths)
    roots: List[Path] = []
    ep = cfg.get("extraPaths") or {}
    if isinstance(ep, dict):
        for raw in ep.get("projects") or []:
            p = Path(os.path.expanduser(str(raw)))
            if p not in roots:
                roots.append(p)
    for raw in ("~/Projects", "~/Developer", "~/Code", "~/dev", "~/workspace",
                "~/repos"):
        p = Path(os.path.expanduser(raw))
        if p not in roots:
            roots.append(p)
    return roots
