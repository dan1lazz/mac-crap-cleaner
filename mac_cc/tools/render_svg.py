#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Рисует экраны TUI в SVG-скриншоты для README и GitHub Pages.

Настоящий рендер интерфейса (тот же app.frame) → разбор ANSI-кодов → SVG:
каждый символ ставится моноширинным шрифтом в своей колонке, поэтому
псевдографика и таблицы выглядят ровно как в терминале.

    python3 tools/render_svg.py docs/assets            # RU, тёмная тема
    PREVIEW_LANG=en python3 tools/render_svg.py docs/assets
    python3 tools/render_svg.py docs/assets --all-themes

Без сторонних зависимостей: только стандартная библиотека.
"""

from __future__ import annotations

import html
import os
import sys
import unicodedata
from pathlib import Path
from typing import List, Sequence, Tuple

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))

from mactweaker import app as appmod, system                    # noqa: E402
from mactweaker.i18n import set_lang                             # noqa: E402
from mactweaker.safety import Paths                              # noqa: E402
from mactweaker.ui import RenderContext, Theme                   # noqa: E402

W, H = 112, 34
FONT = ('"SF Mono", Menlo, Consolas, "DejaVu Sans Mono", '
        '"Liberation Mono", monospace')


# --------------------------------------------------------------------------- #
#  Цветовые схемы
# --------------------------------------------------------------------------- #

THEMES = {
    "dark": {
        "bg": "#0d1117",
        "bg2": "#161b22",
        "border": "#30363d",
        "fg": "#c9d1d9",
        "dim": "#8b949e",
        "bold": "#ffffff",
        "red": "#ff7b72",
        "green": "#3fb950",
        "yellow": "#d29922",
        "blue": "#58a6ff",
        "magenta": "#bc8cff",
        "cyan": "#39c5cf",
        "white": "#f0f6fc",
        "b_red": "#ffa198",
        "b_green": "#56d364",
        "b_yellow": "#e3b341",
        "b_blue": "#79c0ff",
        "b_magenta": "#d2a8ff",
        "b_cyan": "#56d4dd",
        "titlebar": "#161b22",
        "dots": ("#ff5f56", "#ffbd2e", "#27c93f"),
        "rev_bg": "#1f6feb",
        "rev_fg": "#ffffff",
    },
    "light": {
        "bg": "#ffffff",
        "bg2": "#f6f8fa",
        "border": "#d0d7de",
        "fg": "#1f2328",
        "dim": "#59636e",
        "bold": "#000000",
        "red": "#cf222e",
        "green": "#1a7f37",
        "yellow": "#9a6700",
        "blue": "#0969da",
        "magenta": "#8250df",
        "cyan": "#1b7c83",
        "white": "#24292f",
        "b_red": "#a40e26",
        "b_green": "#116329",
        "b_yellow": "#7d4e00",
        "b_blue": "#0550ae",
        "b_magenta": "#6639ba",
        "b_cyan": "#0f6f75",
        "titlebar": "#f6f8fa",
        "dots": ("#ff5f56", "#ffbd2e", "#27c93f"),
        "rev_bg": "#0969da",
        "rev_fg": "#ffffff",
    },
}

SGR_TO_KEY = {
    "31": "red", "32": "green", "33": "yellow", "34": "blue",
    "35": "magenta", "36": "cyan", "37": "white",
    "91": "b_red", "92": "b_green", "93": "b_yellow", "94": "b_blue",
    "95": "b_magenta", "96": "b_cyan",
}


# --------------------------------------------------------------------------- #
#  ANSI → список ячеек
# --------------------------------------------------------------------------- #

class Cell:
    __slots__ = ("ch", "bold", "dim", "rev", "color")

    def __init__(self, ch: str = " ", bold: bool = False, dim: bool = False,
                 rev: bool = False, color: str = "fg"):
        self.ch, self.bold, self.dim, self.rev, self.color = ch, bold, dim, rev, color


def _cells(line: str) -> List[Cell]:
    """Разобрать строку с ANSI-кодами в последовательность ячеек."""
    out: List[Cell] = []
    bold = dim = rev = False
    color = "fg"
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "\x1b":
            j = line.find("m", i)
            if j == -1:
                break
            codes = (line[i + 2:j] or "0").split(";")
            for c in codes:
                if c in ("0", ""):
                    bold = dim = rev = False
                    color = "fg"
                elif c == "1":
                    bold = True
                elif c == "2":
                    dim = True
                elif c == "7":
                    rev = True
                elif c == "22":
                    bold = dim = False
                elif c in SGR_TO_KEY:
                    color = SGR_TO_KEY[c]
            i = j + 1
            continue
        width = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if unicodedata.combining(ch):
            if out:
                out[-1].ch += ch
            i += 1
            continue
        out.append(Cell(ch, bold, dim, rev, color))
        if width == 2:
            out.append(Cell("", bold, dim, rev, color))   # вторая половина широкого
        i += 1
    return out


def _rows(lines: Sequence[str]) -> List[List[Cell]]:
    rows = [_cells(ln) for ln in lines]
    cols = max((len(r) for r in rows), default=0)
    for r in rows:
        while len(r) < cols:
            r.append(Cell(" "))
    return rows


# --------------------------------------------------------------------------- #
#  SVG
# --------------------------------------------------------------------------- #

def render_svg(lines: Sequence[str], theme_name: str = "dark",
               cols: int = W, title: str = "Mac Crap Cleaner") -> str:
    th = THEMES[theme_name]
    rows = _rows(lines)
    cw = 7.6                      # ширина ячейки при 11.6px
    ch_h = 17.0                   # высота строки
    pad_x = 22
    pad_y = 14
    title_h = 30
    w_px = int(pad_x * 2 + cols * cw)
    h_px = int(title_h + pad_y * 2 + len(rows) * ch_h)

    parts: List[str] = []
    parts.append(
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w_px}" height="{h_px}" '
        f'viewBox="0 0 {w_px} {h_px}" role="img" '
        f'aria-label="{html.escape(title)} screenshot">')
    parts.append(f'<rect width="{w_px}" height="{h_px}" rx="12" fill="{th["bg"]}"/>')
    parts.append(
        f'<path d="M0 12a12 12 0 0 1 12-12h{w_px - 24}a12 12 0 0 1 12 12v{title_h - 12}'
        f'H0z" fill="{th["titlebar"]}"/>')
    # «светофор» и заголовок окна
    for i, c in enumerate(th["dots"]):
        parts.append(f'<circle cx="{22 + i * 18}" cy="15" r="5.5" fill="{c}"/>')
    parts.append(
        f'<text x="{w_px / 2:.0f}" y="19.5" text-anchor="middle" '
        f'font-family=\'{FONT}\' font-size="11.5" fill="{th["dim"]}">'
        f'{html.escape(title)}</text>')
    parts.append(
        f'<rect x="0.5" y="0.5" width="{w_px - 1}" height="{h_px - 1}" rx="12" '
        f'fill="none" stroke="{th["border"]}" stroke-width="1"/>')

    y0 = title_h + pad_y
    for r_idx, row in enumerate(rows):
        y = y0 + r_idx * ch_h + 12.5
        # группируем подряд идущие ячейки с одинаковым стилем
        runs: List[Tuple[int, List[Cell]]] = []
        start = 0
        for i, c in enumerate(row):
            if i == 0:
                runs.append((0, [c]))
                continue
            prev = runs[-1][1][0]
            if (c.bold, c.dim, c.rev, c.color) == (prev.bold, prev.dim, prev.rev, prev.color):
                runs[-1][1].append(c)
            else:
                runs.append((i, [c]))

        for start, run_cells in runs:
            c0 = run_cells[0]
            txt = "".join(c.ch for c in run_cells)
            if not txt.strip():
                continue
            x = pad_x + start * cw
            if c0.rev:
                # инверсия: сначала подложка, потом текст поверх неё
                parts.append(
                    f'<rect x="{x:.1f}" y="{y - 12.5:.1f}" '
                    f'width="{len(run_cells) * cw:.1f}" height="{ch_h:.1f}" '
                    f'fill="{th["rev_bg"]}" rx="2"/>')
            fill = th["rev_fg"] if c0.rev else th.get(c0.color, th["fg"])
            attrs = [f'x="{x:.1f}"', f'y="{y:.1f}"', f'fill="{fill}"',
                     f'font-weight="{"700" if c0.bold else "400"}"']
            if c0.dim and not c0.rev:
                attrs.append('opacity="0.62"')
            parts.append(
                f'<text {" ".join(attrs)} xml:space="preserve">{html.escape(txt)}</text>')

    parts.append("</svg>")
    return "\n".join(parts)


# --------------------------------------------------------------------------- #
#  Экраны
# --------------------------------------------------------------------------- #

def _build_demo_tree() -> Tuple[Path, Path]:
    """Временное демо-дерево для скриншотов (не трогает реальный дом)."""
    import os as _os
    import tempfile
    import time as _time
    root = Path(tempfile.mkdtemp(prefix="maccc_shot_"))
    home = root / "home"
    sysroot = root / "sys"
    old = _time.time() - 40 * 86400

    # --- приложения (.app с Info.plist) ---
    apps = [
        ("Telegram", "org.telegram.desktop", 24),
        ("Visual Studio Code", "com.microsoft.VSCode", 310),
        ("Spotify", "com.spotify.client", 82),
        ("Notion", "notion.id", 47),
        ("Postman", "com.postmanlabs.mac", 23),
    ]
    for name, bid, mb in apps:
        app = sysroot / "Applications" / f"{name}.app"
        (app / "Contents" / "MacOS").mkdir(parents=True)
        (app / "Contents" / "Info.plist").write_text(
            "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n"
            "<!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" "
            "\"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">\n"
            "<plist version=\"1.0\"><dict>"
            f"<key>CFBundleIdentifier</key><string>{bid}</string>"
            f"<key>CFBundleName</key><string>{name}</string>"
            "</dict></plist>\n", encoding="utf-8")
        with open(app / "Contents" / "MacOS" / name, "wb") as fh:
            fh.write(b"0" * 200_000)
        (home / "Library" / "Application Support" / name).mkdir(parents=True)
        with open(home / "Library" / "Application Support" / name / "data.bin",
                  "wb") as fh:
            fh.write(b"1" * (mb * 200_000))
        cdir = home / "Library" / "Caches" / bid
        cdir.mkdir(parents=True)
        with open(cdir / "cache.bin", "wb") as fh:
            fh.write(b"2" * (mb * 70_000))

    # --- расширенные категории ---
    trash = home / ".Trash"
    trash.mkdir(parents=True)
    for nm, kb in (("OldBackup.dmg", 4800), ("screenshot 2024.png", 320),
                   ("draft.pdf", 96)):
        with open(trash / nm, "wb") as fh:
            fh.write(b"3" * (kb * 1024))

    downloads = home / "Downloads"
    downloads.mkdir(parents=True)
    for nm, mb in (("Xcode_16_beta.dmg", 12_000), ("node-v22.pkg", 28_000),
                   ("project.zip", 640), ("cat.png", 2)):
        p = downloads / nm
        with open(p, "wb") as fh:
            fh.write(b"4" * (mb * 1024))
        _os.utime(p, (old, old))

    backups = home / "Library" / "Application Support" / "MobileSync" / "Backup"
    for dev, mb in (("00008110-001A2B3C4D5E6F70", 4200),
                    ("00008120-00FFEEDDCCBBAA98", 2100)):
        d = backups / dev
        d.mkdir(parents=True)
        with open(d / "Manifest.db", "wb") as fh:
            fh.write(b"5" * (mb * 1024))

    bc = home / "Library" / "Caches" / "Google" / "Chrome"
    bc.mkdir(parents=True)
    with open(bc / "data.bin", "wb") as fh:
        fh.write(b"6" * (180 * 1024 * 1024))

    tmp = sysroot / "private" / "var" / "folders" / "ab" / "cd" / "T"
    tmp.mkdir(parents=True)
    with open(tmp / "build-cache.tmp", "wb") as fh:
        fh.write(b"7" * (260 * 1024))
    _os.utime(tmp / "build-cache.tmp", (old, old))
    _os.utime(tmp, (old, old))

    # --- артефакты проектов ---
    proj = home / "Projects"
    demo = proj / "shop-web"
    (demo / "node_modules" / "react" / "dist").mkdir(parents=True)
    (demo / "package.json").write_text('{"name": "shop-web"}')
    with open(demo / "node_modules" / "react" / "dist" / "bundle.js",
              "wb") as fh:
        fh.write(b"8" * (310 * 1024 * 1024))
    (demo / ".next" / "cache").mkdir(parents=True)
    with open(demo / ".next" / "cache" / "webpack.pack", "wb") as fh:
        fh.write(b"9" * (140 * 1024 * 1024))

    rust = proj / "metrics-agent"
    (rust / "target" / "debug").mkdir(parents=True)
    (rust / "Cargo.toml").write_text('[package]\nname = "metrics-agent"\n')
    with open(rust / "target" / "debug" / "agent", "wb") as fh:
        fh.write(b"0" * (96 * 1024 * 1024))

    node = proj / "api-gateway"
    (node / "node_modules" / "fastify").mkdir(parents=True)
    (node / "package.json").write_text('{"name": "api-gateway"}')
    with open(node / "node_modules" / "fastify" / "index.js",
              "wb") as fh:
        fh.write(b"1" * (48 * 1024 * 1024))

    # состарим артефакты целиком (возрастная проверка смотрит самый свежий
    # файл в дереве — поэтому utime нужен и файлам, и каталогам, и родителю:
    # node_modules считается старым по максимуму из mtime проекта и его содержимого)
    for dirpath in (demo / "node_modules", rust / "target",
                    node / "node_modules", demo / ".next", demo, rust, node):
        for r, dirs, files in _os.walk(dirpath, topdown=False):
            for fn in files + dirs:
                try:
                    _os.utime(_os.path.join(r, fn), (old, old))
                except OSError:
                    pass
        _os.utime(dirpath, (old, old))

    return home, sysroot


def _fake_app(color: bool, home: Path = None,
              sysroot: Path = None) -> appmod.App:
    paths = Paths.detect(home=home, sysroot=sysroot)
    set_lang(os.environ.get("PREVIEW_LANG", "ru"), persist=False, paths=paths)
    a = appmod.App(Theme(enabled=color, ascii_only=False), paths)
    d = system.disk_usage(str(paths.home))
    d.path = "/"
    d.total = 500 * 1024 ** 3
    d.used = 447 * 1024 ** 3
    d.free = 53 * 1024 ** 3
    a.sysinfo = system.SystemInfo(
        hostname="MacBook-Air.local", user="air", os_name="macOS",
        os_version="15.1", build="24B83", kernel="24.1.0", arch="arm64",
        model="MacBookAir10,1", cpu="Apple M2", cores=8,
        ram_total=16 * 1024 ** 3, ram_free=6 * 1024 ** 3, uptime=93600,
        python="3.9.6", is_darwin=True, has_sudo=False, homebrew=True,
        xcode_cli=True, disks=[d])
    # главное меню в каждом кадре перечитывает диск — для скриншота держим
    # синтетические данные (иначе в шапке появится реальный путь из песочницы)
    a.refresh_sysinfo = lambda: a.sysinfo  # type: ignore[method-assign]
    return a


# (файл, русский заголовок окна, английский заголовок, фабрика экрана)
SCREENS = (
    ("main-menu", "Главное меню", "Main menu", lambda a: appmod.MainMenu(a)),
    ("extras", "Расширенная очистка", "Extended cleanup", lambda a: _extras(a)),
    ("repo", "Артефакты проектов", "Project artifacts", lambda a: _repo(a)),
    ("uninstall", "Удаление приложений", "Uninstall apps", lambda a: _uninstall(a)),
)


def _extras(a: appmod.App):
    s = appmod.ExtrasScreen(a)
    s.do_scan()
    # в демо-дереве sysroot — временный каталог; для скриншота показываем
    # пути так, как их видит пользователь на настоящем Mac
    sr = str(a.paths.sysroot)
    if sr and sr != "/":
        for t in s.targets:
            if str(t.path).startswith(sr + "/"):
                t.path = Path(str(t.path)[len(sr):])
        s.rebuild_rows()
    return s


def _repo(a: appmod.App):
    s = appmod.RepoScreen(a)
    s.do_scan()
    return s


def _uninstall(a: appmod.App):
    s = appmod.UninstallScreen(a)
    s.do_scan()
    return s


def main() -> int:
    import shutil as _shutil
    outdir = Path(sys.argv[1] if len(sys.argv) > 1 else "docs/assets")
    outdir.mkdir(parents=True, exist_ok=True)
    lang_tag = "-en" if os.environ.get("PREVIEW_LANG") == "en" else ""
    theme_arg = sys.argv[2] if len(sys.argv) > 2 else "dark"
    themes = ["dark", "light"] if theme_arg == "--all-themes" else [theme_arg]

    home, sysroot = _build_demo_tree()
    try:
        for theme_name in themes:
            a = _fake_app(color=True, home=home, sysroot=sysroot)
            ctx = RenderContext(app=a, painter=a.p, width=W, height=H)
            for name, title_ru, title_en, factory in SCREENS:
                scr = factory(a)
                scr.on_enter(ctx)
                lines = a.frame(scr, ctx)
                suffix = "" if theme_name == "dark" else f"-{theme_name}"
                path = outdir / f"{name}{lang_tag}{suffix}.svg"
                title = title_en if lang_tag else title_ru
                path.write_text(render_svg(lines, theme_name, cols=W,
                                           title=title), encoding="utf-8")
                print(f"  {path}")
    finally:
        _shutil.rmtree(home.parent, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
