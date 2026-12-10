"""Второй движок монтажа youcut: DaVinci Resolve Studio через DaVinciResolveScript.

Python оставляет транскрипцию, редактора, карточки и выдачу. Сюда приходят готовые
куски в секундах (из ``куски_по_звуку``) и слова с таймингами; Resolve собирает
вертикальный таймлайн 1080x1920, подтягивает субтитры (SRT) и рендерит.
Включается ``YOUCUT_ENGINE=resolve``, по умолчанию работает ffmpeg-движок.
Нужен запущенный Resolve Studio и Preferences > System > General > External scripting using = Local.
"""
from __future__ import annotations

import math
import os
import time
from pathlib import Path

ШИРИНА, ВЫСОТА = 1080, 1920
ДВИЖКИ = ("ffmpeg", "resolve")
# Семантика endFrame в AppendToTimeline не подтверждена на живом Resolve (в README нет,
# сообщество считает границу исключающей). Меняется одной переменной после пробы (#20).
КОНЕЦ_ВКЛЮЧИТЕЛЬНО = os.environ.get("YOUCUT_RESOLVE_END_INCLUSIVE", "1") == "1"


class ResolveНедоступен(RuntimeError):
    pass


def выбрать_движок(env: dict | None = None) -> str:
    """ffmpeg (по умолчанию) или resolve по YOUCUT_ENGINE; прочее значение это ошибка."""
    значение = (env if env is not None else os.environ).get("YOUCUT_ENGINE", "").strip().lower() or "ffmpeg"
    if значение not in ДВИЖКИ:
        raise ValueError(f"YOUCUT_ENGINE={значение!r}: допустимо {' или '.join(ДВИЖКИ)}")
    return значение


def подключиться():
    """Ленивый импорт DaVinciResolveScript; понятная ошибка, если Resolve не запущен."""
    try:
        import DaVinciResolveScript as dvr  # type: ignore
    except ImportError as e:
        raise ResolveНедоступен(
            "Resolve Studio не запущен или модуль DaVinciResolveScript не найден: запусти Resolve, "
            "включи Preferences > System > General > External scripting using = Local, "
            "на macOS задай PYTHON3HOME и PYTHONPATH на Developer/Scripting/Modules") from e
    resolve = dvr.scriptapp("Resolve")
    if resolve is None:
        raise ResolveНедоступен("Resolve Studio не запущен: scriptapp('Resolve') вернул None "
                                "(во free-версии 21.1 внешний скриптинг закрыт)")
    return resolve


def диапазоны_кадров(куски: list[list[float]], fps: float, длина_кадров: int | None = None) -> list[dict]:
    """Куски в секундах -> {startFrame, endFrame} в кадрах исходника."""
    итог = []
    for начало, конец in куски:
        a = int(round(начало * fps))
        b = int(round(конец * fps))
        if длина_кадров is not None:
            b = min(b, длина_кадров)
        end = b - 1 if КОНЕЦ_ВКЛЮЧИТЕЛЬНО else b
        if end <= a:
            continue
        итог.append({"startFrame": a, "endFrame": end})
    if not итог:
        raise ValueError("нет ни одного непустого куска для таймлайна")
    return итог


def _время_srt(t: float) -> str:
    мс = int(round(t * 1000))
    ч, мс = divmod(мс, 3_600_000)
    м, мс = divmod(мс, 60_000)
    с, мс = divmod(мс, 1000)
    return f"{ч:02d}:{м:02d}:{с:02d},{мс:03d}"


def srt_из_слов(слова: list[dict], куски: list[list[float]], на_строку: int = 4) -> str:
    """SRT по словам внутри кусков, времена сдвинуты на позицию в склейке."""
    блоки, сдвиг = [], 0.0
    for начало, конец in куски:
        в_куске = [w for w in слова if float(w["start"]) >= начало - 1e-6 and float(w["end"]) <= конец + 1e-6]
        for i in range(0, len(в_куске), на_строку):
            группа = в_куске[i:i + на_строку]
            t0 = float(группа[0]["start"]) - начало + сдвиг
            t1 = float(группа[-1]["end"]) - начало + сдвиг
            блоки.append((t0, t1, " ".join(w["word"].strip() for w in группа)))
        сдвиг += конец - начало
    return "".join(f"{n}\n{_время_srt(a)} --> {_время_srt(b)}\n{т}\n\n" for n, (a, b, т) in enumerate(блоки, 1))


def собрать(исходник: Path, куски: list[list[float]], fps: float, выход: Path, srt: Path | None = None,
            имя: str = "youcut", resolve=None, ждать: float = 2.0, таймаут: float = 3600.0,
            длина_кадров: int | None = None) -> Path:
    """Проект, импорт, таймлайн 1080x1920 из кусков, SRT, рендер. Возвращает путь итога."""
    resolve = resolve or подключиться()
    менеджер = resolve.GetProjectManager()
    проект = менеджер.CreateProject(имя) or менеджер.LoadProject(имя)
    if проект is None:
        raise RuntimeError(f"Resolve: не удалось создать или открыть проект {имя!r}")
    for ключ, значение in (("timelineResolutionWidth", str(ШИРИНА)), ("timelineResolutionHeight", str(ВЫСОТА)),
                           ("timelineFrameRate", f"{fps:g}")):
        if not проект.SetSetting(ключ, значение):
            raise RuntimeError(f"Resolve: SetSetting({ключ}, {значение}) отклонён")
    пул = проект.GetMediaPool()
    клипы = пул.ImportMedia([str(исходник)])
    if not клипы:
        raise RuntimeError(f"Resolve: не импортирован {исходник}")
    клип = клипы[0]
    элементы = [{"mediaPoolItem": клип, **д} for д in диапазоны_кадров(куски, fps, длина_кадров)]
    if not пул.CreateEmptyTimeline(имя):
        raise RuntimeError("Resolve: не создан таймлайн")
    if not пул.AppendToTimeline(элементы):
        raise RuntimeError("Resolve: AppendToTimeline вернул пустой результат")
    if srt is not None:
        if not пул.ImportMedia([str(srt)]):
            raise RuntimeError(f"Resolve: не импортирован SRT {srt}")
    выход.parent.mkdir(parents=True, exist_ok=True)
    проект.SetRenderSettings({"TargetDir": str(выход.parent), "CustomName": выход.stem,
                              "FormatWidth": ШИРИНА, "FormatHeight": ВЫСОТА, "ExportVideo": True, "ExportAudio": True})
    задание = проект.AddRenderJob()
    if not задание:
        raise RuntimeError("Resolve: AddRenderJob не вернул задание")
    if not проект.StartRendering(задание):
        raise RuntimeError("Resolve: StartRendering не запустил рендер")
    старт = time.time()
    while проект.IsRenderingInProgress():
        if time.time() - старт > таймаут:
            raise TimeoutError(f"Resolve: рендер не закончился за {таймаут:.0f} с")
        time.sleep(ждать)
    итог = выход.parent / f"{выход.stem}.mp4"
    if not итог.is_file():
        итог_любой = sorted(выход.parent.glob(f"{выход.stem}.*"))
        if not итог_любой:
            raise RuntimeError(f"Resolve: рендер завершён, файла нет в {выход.parent}")
        return итог_любой[0]
    return итог
