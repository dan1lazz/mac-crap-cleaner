"""
Mac Crap Cleaner (MacCC) — псевдографический инструмент обслуживания macOS.

Модули:
    safety     предохранители, безопасные stat-обёртки, удаление в Корзину, журнал
    osprofile  версионированный профиль macOS: фичи ОС, пути, FDA, APFS-снапшоты
    system     сведения о системе и дисках
    junk       кэши и «раскиданный» хлам
    extras     расширенные категории: temp, downloads, бэкапы iOS, Mail, дубликаты
    reposcan   артефакты проектов: node_modules, target, build, git worktrees
    leftovers  остатки удалённых программ («сироты»)
    uninstall  деинсталлятор: приложение + связанные данные
    config     настройки ~/.mac_tweaker/config.json
    maintenance DNS, purge, LaunchServices
    startup    автозагрузка: LaunchAgents/LaunchDaemons, Login Items, BTM
    schedule   launchd-агент еженедельной автоочистки
    tweaks     обратимые настройки через defaults
    ui         псевдографический движок (ANSI + termios, без curses)
    app        экраны и главный цикл TUI
    cli        субкоманды для запуска без интерфейса
"""

__version__ = "2.3.0"
__all__ = ["safety", "osprofile", "system", "junk", "extras", "reposcan",
           "leftovers", "uninstall", "config", "maintenance", "startup",
           "schedule", "tweaks", "ui", "app", "cli", "__version__"]
