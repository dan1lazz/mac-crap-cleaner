"""
mactweaker.maintenance — обслуживание macOS вне удаления файлов.

  * flush_dns()       — сброс кэша DNS (dscacheutil + mDNSResponder);
  * purgeable()       — «освободить изменяемое место» (/usr/sbin/purge);
  * rebuild_services()- пересборка базы LaunchServices (пропавшие иконки,
                        «Открыть с помощью»);
  * snapshots         — живёт в osprofile (tmutil listlocalsnapshots).

Все функции не интерактивны: если нужен root, используют «sudo -n» (без
запроса пароля). Вызывающий код сам решает, спрашивать ли пароль заранее
через `sudo -v`.
"""

from __future__ import annotations

from typing import Dict, List, Tuple

from .i18n import tr
from .safety import is_root, run, sudo_ok

#: Абсолютные пути к системным утилитам (не доверяем PATH).
DSCACHEUTIL = "/usr/bin/dscacheutil"
KILLALL = "/usr/bin/killall"
PURGE = "/usr/sbin/purge"
LSREGISTER = ("/System/Library/Frameworks/CoreServices.framework/Frameworks/"
              "LaunchServices.framework/Support/lsregister")

TASKS: Tuple[Tuple[str, str], ...] = (
    ("dns", "Сброс кэша DNS"),
    ("purgeable", "Освободить изменяемое место (purge)"),
    ("launchservices", "Пересобрать базу LaunchServices"),
    ("timemachine", "Удалить локальные снапшоты Time Machine"),
)


def _have_sudo() -> bool:
    return is_root() or sudo_ok(non_interactive=True)


def _run_maybe_sudo(argv: List[str], want_sudo: bool = True) -> Tuple[int, str]:
    """Выполнить команду; при want_sudo и наличии прав — через sudo -n."""
    if want_sudo and not is_root() and sudo_ok(non_interactive=True):
        code, out = run(["sudo", "-n"] + argv, timeout=120)
        if code == 0:
            return code, out
    return run(argv, timeout=120)


def flush_dns(dry_run: bool = False, use_sudo: bool = True) -> Tuple[bool, str]:
    """Сбросить кэш DNS. Возвращает (успех, сообщение)."""
    if dry_run:
        return True, tr("будет выполнен сброс кэша DNS")
    if use_sudo and not _have_sudo():
        return False, tr("нужен root или sudo без пароля (выполните sudo -v)")
    # без root эти две команды обычно возвращают «Operation not permitted»
    c1, o1 = _run_maybe_sudo([DSCACHEUTIL, "-flushcache"])
    c2, o2 = _run_maybe_sudo([KILLALL, "-HUP", "mDNSResponder"])
    if c1 == 0 and c2 == 0:
        return True, tr("кэш DNS сброшен")
    detail = (o1 or o2 or tr("нет прав"))[:120]
    return False, tr("не удалось сбросить DNS: {msg}").format(msg=detail)


def purgeable(dry_run: bool = False, use_sudo: bool = True) -> Tuple[bool, str]:
    """Освободить изменяемое (purgeable) место через /usr/sbin/purge."""
    if dry_run:
        return True, tr("будет вызван purge (освобождение изменяемого места)")
    if use_sudo and not _have_sudo():
        return False, tr("нужен root или sudo без пароля (выполните sudo -v)")
    code, out = _run_maybe_sudo([PURGE], want_sudo=use_sudo)
    if code == 0:
        return True, tr("изменяемое место освобождено")
    return False, tr("purge не выполнен: {msg}").format(msg=(out or tr("нет прав"))[:120])


def rebuild_services(dry_run: bool = False) -> Tuple[bool, str]:
    """Пересобрать базу LaunchServices (иконки, ассоциации файлов)."""
    if dry_run:
        return True, tr("будет пересобрана база LaunchServices")
    code, out = run([LSREGISTER, "-kill", "-r", "-domain", "local",
                     "-domain", "system", "-domain", "user"], timeout=300)
    if code == 0:
        return True, tr("база LaunchServices пересобрана")
    return False, tr("lsregister вернул ошибку: {msg}").format(
        msg=(out or str(code))[:120])


def describe_tasks() -> List[Dict[str, str]]:
    return [{"id": tid, "name": name} for tid, name in TASKS]
