"""Разбор очереди «монтаж»: у каких карточек исходник реально есть на этом маке."""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

import yaml

from . import карточка as кт
from .конвейер import Пути


def _шапка(путь: Path) -> dict:
    текст = путь.read_text(encoding="utf-8")
    m = re.match(r"---\n(.*?)\n---", текст, re.S)
    return yaml.safe_load(m.group(1)) or {} if m else {}


def разбор(п: Пути) -> list[dict]:
    итог = []
    for карточка in sorted(п.карточки.glob("*.md")):
        текст = карточка.read_text(encoding="utf-8")
        if кт.поле(текст, "статус") != "монтаж":
            continue
        монтаж = кт.поле(текст, "монтаж").replace("reel-pipeline/", "", 1)
        описание = п.корень / монтаж if монтаж else None
        строка = {"id": карточка.stem, "описание": bool(описание and описание.is_file()), "исходник": "",
                  "сырьё": False, "sdr": False, "готовый_cut": False}
        if строка["описание"]:
            ш = _шапка(описание)
            исх = str(ш.get("исходник") or "")
            строка["исходник"] = исх
            строка["сырьё"] = bool(исх) and (п.корень / "raw" / исх).is_file()
            строка["sdr"] = bool(исх) and (п.корень / "raw_sdr" / Path(исх).with_suffix(".mov")).is_file()
            строка["готовый_cut"] = (п.корень / "cut" / f"{ш.get('ролик', '')}_instagram.mp4").is_file() or \
                                    (п.корень / "cut" / f"{ш.get('ролик', '')}.mp4").is_file()
        итог.append(строка)
    return итог


def разбор_очереди(п: Пути) -> str:
    строки = разбор(п)
    счёт = Counter("сырьё есть" if с["сырьё"] or с["sdr"] else ("описание без сырья" if с["описание"] else "нет описания")
                   for с in строки)
    т = [f"Карточек на «монтаже»: {len(строки)}; " + ", ".join(f"{k}: {v}" for k, v in счёт.items()), "",
         "| id | описание | исходник | raw | raw_sdr | cut |", "|---|---|---|---|---|---|"]
    да = {True: "да", False: "нет"}
    for с in строки:
        т.append(f"| {с['id']} | {да[с['описание']]} | {с['исходник'] or '-'} | {да[с['сырьё']]} | "
                 f"{да[с['sdr']]} | {да[с['готовый_cut']]} |")
    return "\n".join(т)
