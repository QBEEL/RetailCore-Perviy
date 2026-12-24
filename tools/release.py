"""Выпуск версии одной командой: версия в коде, коммит, тег.

Дальше всё делает CI: собирает Windows и macOS, считает контрольную сумму,
кладёт `version.json` рядом с exe и публикует релиз. Приложение подхватывает
его само при следующем запуске.

Проверки здесь не ради строгости. Тег, поставленный на грязное дерево, укажет
не на то, что собрано; версия, не совпавшая с тегом, заставит клиентов
обновляться по кругу; релиз без раздела в CHANGELOG.md оставит людей без
объяснения, что изменилось. Каждую из этих ошибок дешевле поймать до пуша, чем
разбирать по жалобам.

Запуск:  release.bat или python tools/release.py
Из командной строки: python tools/release.py 3.3.0 [--note "коротко о главном"] [--push]
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.make_version_json import (  # noqa: E402
    app_version,
    changelog_for,
    use_utf8_output,
)

ROOT = Path(__file__).resolve().parents[1]
VERSION_FILE = ROOT / "app" / "__init__.py"
CHANGELOG = ROOT / "CHANGELOG.md"
_VERSION_FORMAT = re.compile(r"^\d+\.\d+\.\d+$")


def git(*arguments: str, capture: bool = True) -> str:
    result = subprocess.run(("git", *arguments), cwd=ROOT, encoding="utf-8",
                            errors="replace", capture_output=capture, check=True)
    return (result.stdout or "").strip()


def fail(message: str) -> None:
    raise SystemExit(f"Выпуск остановлен: {message}")


def check_clean() -> None:
    if git("status", "--porcelain"):
        fail("в рабочем дереве есть незакоммиченные изменения — тег указал бы "
             "не на то, что уйдёт в сборку.\nЗакоммитьте их или уберите в stash.")


def check_version(version: str) -> None:
    if not _VERSION_FORMAT.match(version):
        fail(f"версия «{version}» не вида 3.3.0")
    current = app_version(ROOT)
    if _parts(version) <= _parts(current):
        fail(f"версия {version} не новее текущей {current} — "
             "клиенты такое обновление не увидят")
    if git("tag", "--list", f"v{version}"):
        fail(f"тег v{version} уже существует")


def _parts(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def suggested_version() -> str:
    tagged = (tag[1:] for tag in git("tag", "--list", "v*").splitlines())
    versions = [_parts(app_version(ROOT))]
    versions.extend(_parts(version) for version in tagged if _VERSION_FORMAT.fullmatch(version))
    major, minor, patch = max(versions)
    return f"{major}.{minor}.{patch + 1}"


def check_changelog(version: str) -> list[str]:
    lines = changelog_for(version, CHANGELOG)
    if not lines:
        fail(f"в {CHANGELOG.name} нет раздела «## {version}» — "
             "людям в окне обновления будет нечего прочитать")
    return lines


def write_version(version: str) -> None:
    source = VERSION_FILE.read_text("utf-8")
    VERSION_FILE.write_text(
        re.sub(r'__version__ = "[^"]+"', f'__version__ = "{version}"', source),
        "utf-8")


def read_changes(version: str) -> list[str]:
    print("Введите изменения, по одному пункту на строку. Пустая строка завершает список.")
    changes = []
    while line := input("> ").strip():
        if text := line.removeprefix("- ").removeprefix("* ").strip():
            changes.append(text)
    if not changes:
        fail(f"для версии {version} нужен хотя бы один пункт списка изменений")
    return changes


def write_changelog(version: str, changes: list[str]) -> None:
    source = CHANGELOG.read_text("utf-8")
    heading = re.search(r"^## ", source, re.MULTILINE)
    position = heading.start() if heading else len(source)
    section = "\n".join((f"## {version}", "", *(f"- {line}" for line in changes)))
    CHANGELOG.write_text(f"{source[:position].rstrip()}\n\n{section}\n\n{source[position:]}",
                         "utf-8")


def main() -> int:
    # Сообщения здесь русские, а cmd.exe печатает в cp866: без этого скрипт
    # падал бы на выводе, успев поставить тег.
    use_utf8_output()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version", nargs="?", help="например 3.3.0")
    parser.add_argument("--note", default="", help="короткое описание для коммита")
    parser.add_argument("--push", action="store_true",
                        help="сразу отправить коммит и тег — сборка начнётся сама")
    options = parser.parse_args()
    if not shutil.which("git"):
        fail("Git не найден. Установите Git for Windows и снова откройте release.bat.")

    stash = ""
    if options.version is None and (status := git("status", "--short")):
        print(status)
        if git("status", "--porcelain", "--", "CHANGELOG.md", "app/__init__.py"):
            fail("закоммитьте изменения в CHANGELOG.md и app/__init__.py. "
                 "Скрипт обновляет эти файлы при выпуске, и их восстановление из stash "
                 "может вызвать конфликт.")
        print("Эти изменения будут временно убраны из рабочей копии и не попадут в релиз.")
        if input("Убрать изменения в Git stash? [да/НЕТ]: ").strip().casefold() not in ("да", "yes"):
            print("Выпуск отменён.")
            return 0
        git("stash", "push", "--include-untracked", "-m", "RetailCore release")
        stash = git("rev-parse", "refs/stash")
    try:
        result = release(options)
    finally:
        if stash:
            restored = restore_stash(stash)
    if stash and not restored:
        return 1
    return result


def restore_stash(stash: str) -> bool:
    try:
        if git("rev-parse", "--verify", "refs/stash") == stash:
            git("stash", "pop", "--index", "stash@{0}", capture=False)
        else:
            git("stash", "apply", "--index", stash, capture=False)
    except subprocess.CalledProcessError:
        print(f"Не удалось автоматически вернуть изменения. Они сохранены в Git stash ({stash}).",
              file=sys.stderr)
        return False
    print("Изменения из Git stash возвращены.")
    return True


def release(options: argparse.Namespace) -> int:
    check_clean()
    branch = git("branch", "--show-current")
    if not branch:
        fail("переключитесь на ветку, которую нужно выпустить")
    interactive = options.version is None
    version = options.version
    if interactive:
        suggested = suggested_version()
        version = input(f"Версия релиза [{suggested}]: ").strip() or suggested
    version = version.lstrip("vV")
    check_version(version)
    changes = changelog_for(version, CHANGELOG)
    write_notes = interactive and not changes
    changes = read_changes(version) if write_notes else check_changelog(version)

    print(f"RetailCore {version} · пунктов в описании: {len(changes)}")
    for line in changes:
        print(f"  · {line}")

    push = options.push or interactive
    tag = f"v{version}"
    branch_ref, tag_ref = f"refs/heads/{branch}", f"refs/tags/{tag}"
    push_args = ("push", "--atomic", "origin", branch_ref, tag_ref)
    if push:
        # Не выводим URL: в конфигурации Git он может содержать учётные данные.
        git("remote", "get-url", "--push", "origin")
        if interactive:
            print(f"Ветка {branch} и тег {tag} будут отправлены в origin.")
            if input("Введите ДА, чтобы отправить релиз: ").strip().casefold() not in ("да", "yes"):
                print("Выпуск отменён.")
                return 0
        if git("ls-remote", "--refs", "origin", tag_ref):
            fail(f"тег {tag} уже существует в origin")
        try:
            git("push", "--dry-run", "origin", branch_ref, capture=False)
        except subprocess.CalledProcessError:
            fail("проверка отправки ветки в origin не прошла. Причина указана выше.")
    check_clean()

    paths = [str(VERSION_FILE.relative_to(ROOT))]
    if write_notes:
        write_changelog(version, changes)
        paths.append(str(CHANGELOG.relative_to(ROOT)))
    write_version(version)
    title = f"RetailCore {version}" + (f": {options.note}" if options.note else "")
    git("add", "--", *paths)
    git("commit", "-m", title, "--", *paths)
    git("tag", tag)
    print(f"\nкоммит и тег v{version} готовы")

    if push:
        try:
            git(*push_args, capture=False)
        except subprocess.CalledProcessError:
            fail("коммит и тег сохранены локально. После устранения ошибки повторите отправку:\n"
                 f"  git {' '.join(push_args)}")
        print("отправлено — сборка идёт: "
              "https://github.com/QBEEL/RetailCore-Perviy/actions")
        return 0

    print("осталось отправить — и сборка начнётся сама:\n"
          f"  git {' '.join(push_args)}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (EOFError, KeyboardInterrupt):
        raise SystemExit("\nВыпуск прерван.")
    except subprocess.CalledProcessError as error:
        raise SystemExit(error.stderr.strip() if error.stderr else str(error)) from None
