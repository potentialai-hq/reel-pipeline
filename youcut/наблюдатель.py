"""Наблюдатель «1 Съёмка» и карточек: запускается супервизором myos как постоянный демон.

За проход: новые докачанные съёмки -> сборка; изменённые правки в карточках ->
пересборка; кнопка «опубликован» на доске у ролика из «2 Готово» -> ``go``;
папка, перенесённая Михаилом в «3 Опубликовано» -> карточка «опубликован».
Недокачанное из iCloud (файл без данных на диске, растущий размер) не берётся.
"""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

from . import карточка as кт
from . import конвейер as кв
from . import публикация as пуб

SF_DATALESS = 0x40000000      # файл iCloud без данных на диске (не докачан)
ТИШИНА_ФАЙЛА = 20.0           # размер не менялся столько секунд
ПОПЫТОК = 2


def докачан(файл: Path, видели: dict, сейчас: float | None = None) -> bool:
    """Файл целиком на диске и не растёт. ``видели``: путь -> (размер, время первого такого размера)."""
    сейчас = time.time() if сейчас is None else сейчас
    try:
        ст = файл.stat()
    except FileNotFoundError:
        return False
    if getattr(ст, "st_flags", 0) & SF_DATALESS:
        if str(файл) not in видели:
            subprocess.run(["brctl", "download", str(файл)], capture_output=True)
        видели[str(файл)] = (-1, сейчас)
        return False
    прежний = видели.get(str(файл))
    if not прежний or прежний[0] != ст.st_size:
        видели[str(файл)] = (ст.st_size, сейчас)
        return False
    return сейчас - прежний[1] >= ТИШИНА_ФАЙЛА and сейчас - ст.st_mtime >= ТИШИНА_ФАЙЛА


def читается(файл: Path) -> bool:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(файл)],
                       capture_output=True, text=True)
    try:
        return r.returncode == 0 and float(r.stdout.strip()) > 3
    except ValueError:
        return False


def новые_съёмки(п: кв.Пути, видели: dict) -> list[Path]:
    папка = п.завод / кв.СЪЁМКА
    if not папка.is_dir():
        return []
    занятые = {с.get("исходник_в_заводе") for с in кв.все_состояния(п)
               if с.get("готов") or с.get("попыток", 0) >= ПОПЫТОК}
    итог = []
    for ф in sorted(папка.iterdir()):
        имя = ф.name
        if имя.startswith(".") and имя.endswith(".icloud"):
            subprocess.run(["brctl", "download", str(ф)], capture_output=True)
            continue
        if имя.startswith(".") or ф.suffix.lower() not in кв.РАСШИРЕНИЯ or str(ф) in занятые:
            continue
        if докачан(ф, видели) and читается(ф):
            итог.append(ф)
    return итог


def проход(п: кв.Пути, видели: dict, модель=None, публикатор=None) -> list[str]:
    """Один проход наблюдателя. Возвращает список сделанного (для журнала и тестов)."""
    сделано = []
    доп = {"модель": модель} if модель else {}
    for файл in новые_съёмки(п, видели):
        id_ = кв.принять(п, файл)
        кв.карточка_на_монтаж(п, id_)
        try:
            кв.собрать(п, id_, **доп)
            сделано.append(f"собран {id_}")
        except Exception as ошибка:  # noqa: BLE001 — демон не падает из-за одного ролика
            кв.отметить_ошибку(п, id_, ошибка)
            сделано.append(f"ошибка {id_}")
    for с in кв.все_состояния(п):
        id_ = с.get("id")
        путь = п.карточки / f"{id_}.md"
        if not id_ or not путь.is_file() or с.get("статус") != "ждёт go":
            continue
        текст = путь.read_text(encoding="utf-8")
        стадия = кт.поле(текст, "статус")
        источник = кт.поле(текст, "статус_источник")
        if not (п.завод / кв.ГОТОВО / с.get("папка", "")).is_dir() and (п.завод / кв.ОПУБЛИКОВАНО / с.get("папка", "-")).is_dir():
            кв.выложено_вручную(п, id_)
            сделано.append(f"выложен вручную {id_}")
            continue
        if стадия == "опубликован" and источник != "youcut":
            # кнопка «опубликован» на доске пульта = «go» Михаила
            ок, сообщение = пуб.go(п, id_, публикатор=публикатор or пуб.igmcp, подтверждение="go")
            сделано.append(f"go {id_}: {'опубликован' if ок else сообщение}")
            continue
        if кв.хэш_правок(текст) != с.get("правки_хэш"):
            try:
                кв.собрать(п, id_, **доп)
                сделано.append(f"пересобран {id_}")
            except Exception as ошибка:  # noqa: BLE001
                кв.отметить_ошибку(п, id_, ошибка)
                с = кв.прочитать_состояние(п, id_)
                с["правки_хэш"] = кв.хэш_правок(текст)   # не повторять ту же ошибку каждые 20 с
                кв.записать_состояние(п, id_, с)
                сделано.append(f"ошибка правки {id_}")
    return сделано


def наблюдать(интервал: float = 20.0) -> None:
    п = кв.Пути.из_окружения()
    кв.журнал(f"youcut наблюдает {п.завод / кв.СЪЁМКА} и {п.карточки}")
    видели: dict = {}
    while True:
        try:
            for строка in проход(п, видели):
                кв.журнал(строка)
        except Exception as ошибка:  # noqa: BLE001
            кв.журнал(f"проход упал: {ошибка}")
        if os.environ.get("YOUCUT_ОДИН_ПРОХОД"):
            return
        time.sleep(интервал)
