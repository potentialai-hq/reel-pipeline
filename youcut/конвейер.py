"""Сквозной конвейер youcut: съёмка -> план -> сборка движком -> выдача -> карточка.

Состояние ролика: ``<корень>/plan/<id>.youcut.json`` (папка plan/ движка, вне git).
Видео: исходник клоном APFS в ``<корень>/raw`` (как у движка), готовое в iCloud
«05 Контент-завод». Ничего не публикуется, кроме команды ``go`` (публикация.py).
"""
from __future__ import annotations

import datetime as dt
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import yaml

from . import карточка as кт
from . import редактор as ред
from .план import Фраза, автоплан, длина, слова_из_шлюза, строки_сценария, уложить_в_потолок
from .правки import собрать_правки, применить_к_фразам, стиль_ролика, строки_правок, вычеркнутое

КОРЕНЬ_ДВИЖКА = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(КОРЕНЬ_ДВИЖКА))
from стиль import загрузить_стиль  # noqa: E402
from выдать import ПАМЯТКА  # noqa: E402

СЪЁМКА = "1 Съёмка (сюда класть новое)"
ГОТОВО = "2 Готово к публикации"
ОПУБЛИКОВАНО = "3 Опубликовано"
ОРИГИНАЛЫ = "4 Оригиналы"
ВИДЕО = "ВИДЕО для Instagram.mp4"
ПОДПИСЬ = "ПОДПИСЬ (скопировать в Instagram).txt"
ОБЛОЖКА = "ОБЛОЖКА.jpg"
РАСШИРЕНИЯ = {".mov", ".mp4", ".m4v"}
ДОВОДКА_ЗВУКА = "highpass=f=70,afftdn=nf=-25,loudnorm=I=-14:TP=-1.5:LRA=11"
ФАБРИКА = Path.home() / "Develop/potential-ai/potential-ai-vault/Маркетинг/Фабрика контента"


@dataclass
class Пути:
    завод: Path
    корень: Path
    карточки: Path
    стиль: Path

    @classmethod
    def из_окружения(cls) -> "Пути":
        e = os.environ.get
        return cls(
            завод=Path(e("YOUCUT_FACTORY", Path.home() / "Library/Mobile Documents/com~apple~CloudDocs/05 Контент-завод")),
            корень=Path(e("YOUCUT_ROOT", Path.home() / "Develop/potential-ai/reel-pipeline")),
            карточки=Path(e("YOUCUT_CARDS", ФАБРИКА / "Конвейер")),
            стиль=Path(e("YOUCUT_STYLE", КОРЕНЬ_ДВИЖКА / "Фирменный стиль личный.md")),
        )


def журнал(сообщение: str) -> None:
    print(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {сообщение}", flush=True)


def сейчас() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


# ---------- состояние ----------

def путь_состояния(п: Пути, id_: str) -> Path:
    return п.корень / "plan" / f"{id_}.youcut.json"


def прочитать_состояние(п: Пути, id_: str) -> dict:
    ф = путь_состояния(п, id_)
    return json.loads(ф.read_text(encoding="utf-8")) if ф.is_file() else {}


def записать_состояние(п: Пути, id_: str, с: dict) -> None:
    ф = путь_состояния(п, id_)
    ф.parent.mkdir(parents=True, exist_ok=True)
    врем = ф.with_suffix(".tmp")
    врем.write_text(json.dumps(с, ensure_ascii=False, indent=1), encoding="utf-8")
    врем.replace(ф)


def все_состояния(п: Пути) -> list[dict]:
    папка = п.корень / "plan"
    return [json.loads(ф.read_text(encoding="utf-8")) for ф in sorted(папка.glob("*.youcut.json"))] if папка.is_dir() else []


# ---------- вход ----------

ТРАНСЛИТ = dict(zip("абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
                    ["a", "b", "v", "g", "d", "e", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s", "t",
                     "u", "f", "h", "ts", "ch", "sh", "sch", "", "y", "", "e", "yu", "ya"]))


def id_для(файл: Path) -> str:
    в_имени = re.match(r"^(\d{4}-\d{2}-\d{2})", файл.stem)   # дата съёмки в имени точнее времени файла
    дата = в_имени.group(1) if в_имени else dt.date.fromtimestamp(файл.stat().st_mtime).isoformat()
    латиница = "".join(ТРАНСЛИТ.get(б, б) for б in файл.stem.lower())
    латиница = re.sub(r"^\d{4}-\d{2}-\d{2}\s*", "", латиница)   # дата уже есть в id
    основа = re.sub(r"[^a-z0-9]+", "-", латиница).strip("-")[:24].strip("-")
    if not основа:
        основа = hashlib.sha1(файл.name.encode()).hexdigest()[:8]
    return f"yc-{дата}-{основа}"


def принять(п: Пути, файл: Path) -> str:
    """Берёт файл из «1 Съёмка»: клон в raw/, карточка на «монтаж», состояние."""
    id_ = id_для(файл)
    с = прочитать_состояние(п, id_)
    if с.get("статус") in ("ждёт go", "опубликован"):
        return id_
    raw = п.корень / "raw" / f"{id_}{файл.suffix}"
    raw.parent.mkdir(parents=True, exist_ok=True)
    if not raw.exists():
        subprocess.run(["cp", "-c", str(файл), str(raw)], check=True)
    откуда = СЪЁМКА if файл.parent == п.завод / СЪЁМКА else str(файл.parent).replace(str(Path.home()), "~")
    с.update({"id": id_, "исходник_в_заводе": str(файл), "исходник": raw.name, "статус": "монтаж",
              "принят": с.get("принят") or сейчас(), "размер": файл.stat().st_size,
              "история": с.get("история") or [f"{сейчас()} принят из «{откуда}»: {файл.name}"],
              "попыток": с.get("попыток", 0)})
    записать_состояние(п, id_, с)
    return id_


# ---------- расшифровка ----------

def извлечь_звук(видео: Path, wav: Path) -> None:
    if wav.is_file():
        return
    wav.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(видео), "-ac", "1", "-ar", "16000", "-vn", str(wav)],
                   check=True)


def расшифровать(wav: Path, выход: Path) -> dict:
    """Шлюз myos-transcribe, только локальный движок (бесплатно, без облака)."""
    if выход.is_file():
        return json.loads(выход.read_text(encoding="utf-8"))
    шлюз = os.environ.get("YOUCUT_TRANSCRIBE",
                          str(Path.home() / "Develop/myos-services/transcribe/.venv/bin/myos-transcribe"))
    r = subprocess.run([шлюз, "transcribe", str(wav), "--profile", "local_private", "--language", "ru", "--format", "json",
                        "--require-words", "--no-cloud"], capture_output=True, text=True, timeout=3600)
    if r.returncode == 0:
        данные = json.loads(r.stdout[r.stdout.find("{"):])
    elif "words_required" in r.stderr:
        # локальный провайдер шлюза пока без слов: тот же faster-whisper из его окружения, со словами
        питон = Path(шлюз).with_name("python")
        r2 = subprocess.run([str(питон), str(Path(__file__).with_name("слова_локально.py")), str(wav), str(выход),
                             os.environ.get("YOUCUT_WHISPER_MODEL", "medium")],
                            capture_output=True, text=True, timeout=3600)
        if r2.returncode != 0:
            raise RuntimeError(f"faster-whisper: {r2.stderr.strip()[-400:]}")
        return json.loads(выход.read_text(encoding="utf-8"))
    else:
        raise RuntimeError(f"myos-transcribe: {r.stderr.strip()[-400:]}")
    выход.write_text(json.dumps(данные, ensure_ascii=False), encoding="utf-8")
    return данные


# ---------- план ----------

def хэш_правок(текст_карточки: str) -> str:
    целиком, слова = вычеркнутое(текст_карточки)
    ключ = json.dumps([строки_правок(текст_карточки), sorted(целиком), {k: sorted(v) for k, v in слова.items()}],
                      ensure_ascii=False)
    return hashlib.sha1(ключ.encode()).hexdigest()[:12]


def спланировать(слова: list[dict], правки_текст: str, с: dict, модель=ред.спросить_модель) -> tuple[list[Фраза], ред.Решение, list[str]]:
    """Автоплан + решения редактора + правки Михаила. Редактор зовётся заново,
    только если появились правки, которые правила не поняли (иначе решение из состояния)."""
    фразы = автоплан(слова)
    п = собрать_правки(правки_текст)
    заметки = применить_к_фразам(п, фразы) if п.дубли else []
    пожелания = "\n".join(п.непонятые + ([с["пожелания"]] if с.get("пожелания") else []))
    ключ_редактора = hashlib.sha1(пожелания.encode()).hexdigest()[:8]
    if (с.get("решение") and с.get("ключ_редактора") == ключ_редактора
            and not str(с["решение"].get("редактор", "")).startswith("запасной")):
        решение = ред.Решение(**{**с["решение"], "обложка": tuple(с["решение"]["обложка"])})
    else:
        решение = ред.решить(фразы, пожелания, модель=модель)
        с["решение"] = {**решение.__dict__, "обложка": list(решение.обложка)}
        с["ключ_редактора"] = ключ_редактора
        if п.непонятые:
            заметки.append("редактору ушли пожелания: " + "; ".join(п.непонятые))
    if п.начало:
        решение.начало = п.начало
    if п.конец:
        решение.конец = п.конец
    ред.применить(решение, фразы)
    п.дубли = []  # уже применены до редактора
    заметки += применить_к_фразам(п, фразы)
    снято = уложить_в_потолок(фразы)
    if снято:
        заметки.append(f"сверх 180 с сняты фразы {', '.join(map(str, снято))}")
    if п.обложка:
        решение.обложка = п.обложка
    if п.название:
        решение.название = п.название
    if п.подпись:
        решение.подпись = п.подпись
    решение.чек_лист = [
        ({"пункт": 7, "ок": длина(фразы) <= 180, "почему": f"{длина(фразы):.0f} с по мысли"} if пн["пункт"] == 7 else пн)
        for пн in решение.чек_лист
    ]
    return фразы, решение, заметки


def подпись_целиком(решение: ред.Решение) -> str:
    текст = решение.подпись.strip()
    строки = текст.splitlines()
    if строки and re.fullmatch(r"(\s*#\w+)+\s*", строки[-1]):
        текст = "\n".join(строки[:-1]).strip()
    return f"{текст}\n\n{' '.join(решение.хэштеги[:5])}\n"


def записать_описание(п: Пути, id_: str, с: dict, решение: ред.Решение, куски: list, фразы: list[Фраза],
                      переопределения: dict, вырезать: list[dict] | None = None) -> tuple[Path, Path]:
    """Рилсы/<id>.md для собрать_рилс.py и стиль ролика Рилсы/<id>.стиль.md."""
    папка = с["папка"]
    шапка = {
        "ролик": id_, "выдача": {"папка": папка}, "исходник": с["исходник"], "куски": куски,
        "без_субтитров": [], "правки": {"всегда": {}, "по_времени": []},
        "финал": {"исходник": "", "куски": []},
        "обложка": {"строка1": решение.обложка[0], "строка2": решение.обложка[1], "стикер": ""},
        "затемнение": {"с": round(куски[-1][1] - 0.32, 2), "до": куски[-1][1]},
    }
    if вырезать:
        шапка["вырезать"] = вырезать
    описание = п.корень / "Рилсы" / f"{id_}.md"
    описание.parent.mkdir(parents=True, exist_ok=True)
    чек = "\n".join(f"{пн['пункт']}. {({True: 'да', False: 'нет', None: '?'})[пн.get('ок')]}: {пн.get('почему', '')}"
                    for пн in решение.чек_лист)
    поля = "\n".join(f"- {k}: {v}" for k, v in (решение.поля or {}).items())
    тело = (f"# {решение.название}\n\nСобрано youcut из `{с['исходник']}` (карточка `Конвейер/{id_}.md`). "
            f"Фраз {sum(ф.оставить for ф in фразы)}, длина {длина(фразы):.0f} с, редактор: {решение.редактор}.\n\n"
            f"## Разбор по исследованию Reels 2026: {решение.итог_чек_листа}\n\n{поля}\n\n{чек}\n\n"
            f"## Подпись\n\n```text\n{подпись_целиком(решение)}```\n")
    описание.write_text("---\n" + yaml.safe_dump(шапка, allow_unicode=True, sort_keys=False, width=200)
                        + "---\n\n" + тело, encoding="utf-8")
    стиль = п.корень / "Рилсы" / f"{id_}.стиль.md"
    база = загрузить_стиль(п.стиль)
    итог = json.loads(json.dumps(база))
    for k, v in переопределения.items():
        итог[k] = {**итог.get(k, {}), **v}
    стиль.write_text(f"# Стиль ролика {id_} (youcut: «{п.стиль.name}» + правки)\n\n```yaml\n"
                     + yaml.safe_dump(итог, allow_unicode=True, sort_keys=False) + "```\n", encoding="utf-8")
    return описание, стиль


# ---------- сборка ----------

def движок(скрипт: str, *аргументы: str, корень: Path, **kw) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(КОРЕНЬ_ДВИЖКА / скрипт), *аргументы], cwd=корень,
                          capture_output=True, text=True, **kw)


def куски_по_звуку(п: Пути, id_: str, строки: list[str]) -> tuple[list[list[float]], list[str]]:
    """Куски для движка и замечания по склейкам (разрез по речи, потерянная речь)."""
    сценарий = п.корень / "Рилсы" / f"{id_}.сценарий.txt"
    сценарий.parent.mkdir(parents=True, exist_ok=True)
    сценарий.write_text(f"# youcut: оставленные фразы {id_}\n" + "\n".join(строки) + "\n", encoding="utf-8")
    t = п.корень / "transcripts"
    r = движок("куски_из_текста.py", str(сценарий), str(t / f"{id_}.черновик.json"), str(t / f"{id_}.wav"),
               "--слова", str(t / f"{id_}.json"), "--пауза", "1.6", "--слитно", корень=п.корень)
    if r.returncode != 0:
        raise RuntimeError(f"куски_из_текста: {r.stderr.strip()[-600:]}")
    ответ = yaml.safe_load(r.stdout)
    return [list(map(float, к)) for к in ответ["куски"]], list(ответ.get("проверка") or [])


def довести(сырой: Path, итог: Path) -> None:
    """Шумодав, громкость -14 LUFS, SDR-теги bt709 (доводка для выкладки)."""
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(сырой), "-c:v", "copy",
                    "-bsf:v", "h264_metadata=colour_primaries=1:transfer_characteristics=1:matrix_coefficients=1",
                    "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
                    "-af", ДОВОДКА_ЗВУКА, "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                    "-movflags", "+faststart", str(итог)], check=True)


def проверить_файл(путь: Path) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height,color_primaries,color_transfer,color_space:format=duration",
                        "-of", "json", str(путь)], capture_output=True, text=True, check=True)
    д = json.loads(r.stdout)
    поток, формат = д["streams"][0], д["format"]
    итог = {"ширина": поток["width"], "высота": поток["height"], "цвет": поток.get("color_primaries"),
            "передача": поток.get("color_transfer"), "длина": round(float(формат["duration"]), 1)}
    if (итог["ширина"], итог["высота"]) != (1080, 1920) or итог["цвет"] != "bt709" or итог["передача"] != "bt709":
        raise RuntimeError(f"готовый файл не 1080x1920 SDR bt709: {итог}")
    return итог


def выдать(п: Пути, с: dict, видео: Path, подпись: str) -> Path:
    """Папка ролика в «2 Готово к публикации»: видео, подпись, обложка."""
    готово = п.завод / ГОТОВО
    цель = готово / с["папка"]
    прежняя = с.get("папка_выдачи")
    if прежняя and прежняя != с["папка"] and (готово / прежняя).is_dir() and not цель.exists():
        (готово / прежняя).rename(цель)
    цель.mkdir(parents=True, exist_ok=True)
    памятка = п.завод / "КАК ЭТО УСТРОЕНО.txt"
    if not памятка.is_file() or памятка.read_text(encoding="utf-8") != ПАМЯТКА:
        памятка.write_text(ПАМЯТКА, encoding="utf-8")
    (цель / ПОДПИСЬ).write_text(подпись, encoding="utf-8")
    врем = цель / f".{ВИДЕО}.tmp"
    subprocess.run(["cp", "-c", str(видео), str(врем)], check=True)
    врем.replace(цель / ВИДЕО)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "0.9", "-i", str(видео), "-frames:v", "1", "-q:v", "3",
                    str(цель / ОБЛОЖКА)], check=True)
    с["папка_выдачи"] = с["папка"]
    return цель


def убрать_исходник_из_съёмки(п: Пути, с: dict) -> None:
    """Исходник переезжает из «1 Съёмка» в «4 Оригиналы» под именем папки ролика."""
    исходный = Path(с.get("исходник_в_заводе", ""))
    if not исходный.is_file() or исходный.parent != п.завод / СЪЁМКА:
        return
    цель = п.завод / ОРИГИНАЛЫ / f"{с['папка']}{исходный.suffix}"
    цель.parent.mkdir(parents=True, exist_ok=True)
    if not цель.exists():
        исходный.rename(цель)
        с["исходник_в_заводе"] = str(цель)


def уникальная_папка(п: Пути, дата: str, название: str, id_: str, своя: str | None = None) -> str:
    папка = f"{дата} {название}"
    занятые = {x.name for x in (п.завод / ГОТОВО).glob("*")} | {x.name for x in (п.завод / ОПУБЛИКОВАНО).glob("*")}
    if папка in занятые and папка != своя:
        папка = f"{папка} {id_[-4:]}"
    return папка


def услышать(готовый: Path, секунд: float) -> str:
    """Что слышно в первых секундах готового ролика. Отдельно от остального: с продолжением модель
    додумывает начало по смыслу и съеденного слова не показывает. Локальный движок, бесплатно."""
    шлюз = os.environ.get("YOUCUT_TRANSCRIBE",
                          str(Path.home() / "Develop/myos-services/transcribe/.venv/bin/myos-transcribe"))
    with tempfile.TemporaryDirectory() as папка:
        wav, выход = Path(папка) / "начало.wav", Path(папка) / "начало.json"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-t", f"{секунд}", "-i", str(готовый), "-ac", "1", "-ar", "16000",
                        "-vn", str(wav)], check=True)
        subprocess.run([str(Path(шлюз).with_name("python")), str(Path(__file__).with_name("слова_локально.py")),
                        str(wav), str(выход), os.environ.get("YOUCUT_WHISPER_MODEL", "medium")],
                       capture_output=True, check=True, timeout=900)
        return " ".join(с["text"] for с in json.loads(выход.read_text(encoding="utf-8"))["segments"])


def проверить_начало(готовый: Path, слова: list[str], слушать=None) -> list[str]:
    """Первые слова на слух те же, что в титрах? 28.12.2026: титр «мы посеяли», а слышно «басея»."""
    буквы = lambda т: re.sub(r"[^а-яa-z0-9]", "", т.lower().replace("ё", "е"))
    ждём = буквы("".join(слова[:2]))
    if not ждём:
        return []
    слышно = ""
    for секунд in (2.5, 4.0):          # короткий отрывок мог оборваться на полуслове: переспросить подлиннее
        слышно = (слушать or услышать)(готовый, секунд)
        if difflib.SequenceMatcher(None, ждём, буквы(слышно)[:len(ждём)], autojunk=False).ratio() >= 0.8:
            return []
    return [f"0.00: в титрах «{' '.join(слова[:2])}», а слышно «{' '.join(слышно.split()[:4])}»"]


def заметка_о_стыках(п: Пути, id_: str, не_раньше: float) -> list[str]:
    """Сколько стыков поставила чистая склейка в этой сборке: «склеек» выше считает только куски по плану."""
    ф = п.корень / "cut" / f"{id_}_стыки.json"
    if not ф.is_file() or ф.stat().st_mtime < не_раньше:
        return []
    д = json.loads(ф.read_text(encoding="utf-8"))
    вырезано = sum("вырезано" in с for с in д["стыки"])
    return [f"чистая склейка: было {д['было_с']:.0f} с, стало {д['стало_с']:.0f} с, стыков {д['стыков']}"
            + (f", из них по вырезам {вырезано}" if вырезано else "")]


def собрать(п: Пути, id_: str, модель=ред.спросить_модель, сборщик=None) -> dict:
    """Полный проход ролика (первый или после правок). Возвращает состояние."""
    с = прочитать_состояние(п, id_)
    старт = time.time()
    raw = п.корень / "raw" / с["исходник"]
    t = п.корень / "transcripts"
    wav = t / f"{id_}.wav"
    извлечь_звук(raw, wav)
    шлюз = расшифровать(wav, t / f"{id_}.шлюз.json")
    слова = слова_из_шлюза(шлюз)
    if not слова:
        raise RuntimeError("в записи не распознано ни одного слова")
    черновик = t / f"{id_}.черновик.json"
    черновик.write_text(json.dumps({"segments": [{"start": слова[0]["start"], "end": слова[-1]["end"],
                                                   "words": слова}]}, ensure_ascii=False), encoding="utf-8")
    путь_карточки = п.карточки / f"{id_}.md"
    текст_карточки = путь_карточки.read_text(encoding="utf-8") if путь_карточки.is_file() else ""
    правки_строки = кт.строки_пользователя(текст_карточки)
    # вычеркнутое в «Тексте монтажа» превращается в строки правок (накопительно и прозрачно)
    целиком, частично = вычеркнутое(текст_карточки) if текст_карточки else (set(), {})
    if целиком or частично:
        # зачёркивали по тексту прошлой сборки: «верни слова» берём оттуда, иначе счёт слов съедет
        прежние = [х for х in правки_строки if not собрать_правки("## Правки\n" + х + "\n").вернуть_слова]
        if с.get("верни_слова"):
            прежние.append("- верни слова во фразах " + ", ".join(map(str, с["верни_слова"])))
        фразы_до, _, _ = спланировать(слова, "## Правки\n" + "\n".join(прежние) + "\n", с, модель=модель)
        по_номеру = {ф.номер: ф for ф in фразы_до}
        for н in sorted(целиком):
            правки_строки.append(f"- убери фразу {н} (вычеркнуто)")
        for н, индексы in частично.items():
            ф = по_номеру.get(н)
            if ф:
                живые = [i for i in range(len(ф.слова)) if i not in ф.вырезано_слов]
                абс = sorted(живые[i] for i in индексы if i < len(живые))
                правки_строки.append(f"- вычеркнуто во фразе {н}: слова {', '.join(map(str, абс))}")
    правки_текст = "## Правки\n" + "\n".join(правки_строки) + "\n"
    фразы, решение, заметки = спланировать(слова, правки_текст, с, модель=модель)
    записать_состояние(п, id_, с)   # решение редактора не теряется, если сборка упадёт
    п_правки = собрать_правки(правки_текст)
    переопределения, заметки_стиля = стиль_ролика(загрузить_стиль(п.стиль), п_правки)
    заметки += заметки_стиля
    if not с.get("папка") or п_правки.название:
        дата = dt.date.fromisoformat(id_[3:13]).isoformat()
        с["папка"] = уникальная_папка(п, дата, решение.название, id_, с.get("папка_выдачи"))
    строки = строки_сценария(фразы, слова)
    куски, брак = куски_по_звуку(п, id_, строки)
    заметки.append(f"склеек {len(куски) - 1}")
    # принимается конкретная склейка по её секунде: новый перемонтаж старым «принял» не прикрыть
    брак = [з for з in брак if not any(abs(float(т) - с_) <= 0.3 for т in re.findall(r"\d+\.\d+", з)
                                       for с_ in п_правки.склейки_приняты)]
    с["брак"] = брак
    с["верни_слова"] = sorted(п_правки.вернуть_слова)
    if брак:
        заметки.append("⚠ рваный монтаж, на «ждёт go» не ставлю: " + "; ".join(брак))
    описание, стиль = записать_описание(п, id_, с, решение, куски, фразы, переопределения, п_правки.вырезать)
    подпись = подпись_целиком(решение)
    ассеты = п.корень / "assets"      # gen_cover.py ищет шрифты от рабочей папки
    if not ассеты.exists():
        ассеты.symlink_to(КОРЕНЬ_ДВИЖКА / "assets")
    if сборщик is None:
        r = движок("собрать_рилс.py", str(описание), "--стиль", str(стиль), "--корень", str(п.корень),
                   корень=п.корень)
        if r.returncode != 0:
            raise RuntimeError(f"собрать_рилс: {(r.stderr or r.stdout).strip()[-600:]}")
        тело = п.корень / "cut" / f"{id_}.mp4"
    else:
        тело = сборщик(описание, стиль)
    итог = п.корень / "cut" / f"{id_}_instagram.mp4"
    довести(тело, итог)
    факты = проверить_файл(итог)
    заметки += заметка_о_стыках(п, id_, старт)
    try:
        сказано = json.loads((t / f"{id_}.json").read_text(encoding="utf-8"))["segments"][0]["words"]
        глухо = проверить_начало(итог, [w["word"].strip() for w in сказано])
    except (OSError, KeyError, IndexError, subprocess.SubprocessError) as ошибка:
        глухо = []
        заметки.append(f"⚠ начало на слух не проверено: {type(ошибка).__name__}")
    if глухо and not any(abs(с_) <= 0.3 for с_ in п_правки.склейки_приняты):
        брак = с["брак"] = брак + глухо
        заметки.append("⚠ начало неразборчиво, на «ждёт go» не ставлю: " + "; ".join(глухо))
    цель = выдать(п, с, итог, подпись)
    убрать_исходник_из_съёмки(п, с)
    секунд = time.time() - старт
    первый_раз = not с.get("готов")
    с["готов"] = с.get("готов") or сейчас()
    с["правок"] = len(правки_строки)
    с["правки_хэш"] = хэш_правок(путь_карточки.read_text(encoding="utf-8")) if путь_карточки.is_file() else ""
    запись = (f"{сейчас()} {'собран' if первый_раз else 'пересобран по правкам'}: {факты['длина']} с, "
              f"{факты['ширина']}x{факты['высота']} SDR {факты['цвет']}, сборка {секунд / 60:.1f} мин"
              + (f"; {'; '.join(заметки)}" if заметки else ""))
    с.setdefault("история", []).append(запись)
    с["сборки"] = с.get("сборки", []) + [round(секунд)]
    с["длина"] = факты["длина"]
    принят = dt.datetime.fromisoformat(с["принят"])
    готов = dt.datetime.fromisoformat(с["готов"])
    учёт = [f"от загрузки до предпросмотра: {(готов - принят).total_seconds() / 60:.1f} мин",
            f"сборок: {len(с['сборки'])}, последняя {секунд / 60:.1f} мин",
            f"правок: {с['правок']}",
            "затраты: расшифровка локальным whisper шлюза 0 ₽; редактор claude -p на подписке, отдельной оплаты нет"]
    с["статус"] = "ждёт go"
    видео_поле = f"iCloud/05 Контент-завод/{ГОТОВО}/{с['папка']}"
    путь_карточки.parent.mkdir(parents=True, exist_ok=True)
    новая = not путь_карточки.is_file()
    путь_карточки.write_text(кт.отрисовать({
        "id": id_, "статус": "монтаж" if новая else кт.поле(текст_карточки, "статус") or "монтаж",
        "монтаж": f"reel-pipeline/Рилсы/{id_}.md", "видео": видео_поле,
        "исходник": (f"iCloud/05 Контент-завод/{ОРИГИНАЛЫ}/{Path(с['исходник_в_заводе']).name}"
                     if str(п.завод) in с["исходник_в_заводе"] else с["исходник_в_заводе"]),
        "фразы": фразы, "решение": решение, "правки": правки_строки, "история": с["история"],
        "учёт": учёт, "подпись": подпись, "заметки": ([с["заметка"]] if с.get("заметка") else []) + заметки,
        "длина": факты["длина"],                       # длина файла: паузы и вырезы уже ушли
        "сегодня": dt.date.today().isoformat(),
    }), encoding="utf-8")
    # с рваными склейками ролик остаётся на «монтаж»: go на нём откажет; снять отказ: правка «склейки принял <секунда>»
    кт.поставить_стадию(п.карточки, id_, "монтаж" if брак else "ждёт go")
    с["правки_хэш"] = хэш_правок(путь_карточки.read_text(encoding="utf-8"))
    с["цель"] = str(цель)
    записать_состояние(п, id_, с)
    журнал(f"{id_}: готово, {факты['длина']} с -> {цель}")
    return с


def карточка_на_монтаж(п: Пути, id_: str) -> None:
    """Пустая карточка сразу при приёме: доска видит ролик на «монтаже»."""
    путь = п.карточки / f"{id_}.md"
    if путь.is_file():
        return
    с = прочитать_состояние(п, id_)
    путь.parent.mkdir(parents=True, exist_ok=True)
    путь.write_text("\n".join([
        "---", f"id: {id_}", "формат: рилс", "канал: instagram", "статус: монтаж", "статус_источник: youcut",
        "источник: съёмка Михаила (youcut)", f"монтаж: reel-pipeline/Рилсы/{id_}.md",
        f"исходник: iCloud/05 Контент-завод/{СЪЁМКА}/{Path(с.get('исходник_в_заводе', '')).name}",
        "опубликовано:", "ссылка:", "метрики: {просмотры: , сохранения: , переходы_в_канал: }",
        f"обновлено: {dt.date.today().isoformat()}", "---",
        f"# Монтаж идёт", "", "youcut собирает ролик, карточка обновится сама.", "",
        "## Правки", "", "- ", ""]), encoding="utf-8")


def отметить_ошибку(п: Пути, id_: str, ошибка: Exception) -> None:
    с = прочитать_состояние(п, id_)
    с["попыток"] = с.get("попыток", 0) + 1
    с.setdefault("история", []).append(f"{сейчас()} ошибка сборки: {str(ошибка)[:300]}")
    с["ошибка"] = str(ошибка)[:600]
    записать_состояние(п, id_, с)
    журнал(f"{id_}: ошибка: {ошибка}")


def выложено_вручную(п: Пути, id_: str) -> None:
    """Михаил выложил сам: папка в «3 Опубликовано», карточка «опубликован»."""
    с = прочитать_состояние(п, id_)
    источник = п.завод / ГОТОВО / с["папка"]
    if источник.is_dir():
        (п.завод / ОПУБЛИКОВАНО).mkdir(parents=True, exist_ok=True)
        источник.rename(п.завод / ОПУБЛИКОВАНО / с["папка"])
    с["статус"] = "опубликован"
    с.setdefault("история", []).append(f"{сейчас()} выложен вручную")
    записать_состояние(п, id_, с)
    кт.поставить_стадию(п.карточки, id_, "опубликован")


def удалить_пробное(путь: Path) -> None:
    """Пробные файлы только в Корзину (правило уборки)."""
    if путь.exists():
        shutil.move(str(путь), str(Path.home() / ".Trash" / f"{путь.name}.{int(time.time())}"))
