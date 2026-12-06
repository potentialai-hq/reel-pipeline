"""Команды youcut.

    python3 -m youcut наблюдать              демон под супервизором (1 Съёмка, правки, go)
    python3 -m youcut собрать <файл|id> [--заметка текст]   собрать ролик или пересобрать по id
    python3 -m youcut go <id>                опубликовать (только это публикует)
    python3 -m youcut выложил <id>           выложено вручную: папка в «3 Опубликовано»
    python3 -m youcut очередь                разбор карточек на «монтаже»: у каких есть исходник
"""
from __future__ import annotations

import sys
from pathlib import Path

from . import конвейер as кв
from . import публикация as пуб
from .очередь import разбор_очереди


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 1
    команда, *аргументы = argv
    п = кв.Пути.из_окружения()
    if команда == "наблюдать":
        from .наблюдатель import наблюдать
        наблюдать()
        return 0
    if команда == "собрать" and аргументы:
        цель = Path(аргументы[0]).expanduser()
        id_ = кв.принять(п, цель) if цель.is_file() else аргументы[0]
        if "--заметка" in аргументы:
            с = кв.прочитать_состояние(п, id_)
            с["заметка"] = аргументы[аргументы.index("--заметка") + 1]
            кв.записать_состояние(п, id_, с)
        кв.карточка_на_монтаж(п, id_)
        с = кв.собрать(п, id_)
        print(f"{id_}: {с['цель']}")
        return 0
    if команда == "go" and аргументы:
        try:
            ок, сообщение = пуб.go(п, аргументы[0], подтверждение="go")
        except пуб.ОтказБезGo as отказ:
            print(f"отказ: {отказ}", file=sys.stderr)
            return 2
        print(сообщение)
        return 0 if ок else 3
    if команда == "выложил" and аргументы:
        кв.выложено_вручную(п, аргументы[0])
        return 0
    if команда == "очередь":
        print(разбор_очереди(п))
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
