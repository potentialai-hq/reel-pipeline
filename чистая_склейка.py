#!/usr/bin/env python3
"""Чистая склейка: из живого дубля уходит только тишина, стык не виден и не слышен.

Режется только внутри пауз, найденных по звуку (не по таймингам распознавания: оно
растягивает слова на паузу). Слово потерять нельзя: граница всегда стоит в тишине
с запасом до речи. На стыке:
  * пара кадров выбирается самой похожей внутри паузы (рот закрыт, поза близкая);
  * голова не прыгает: сдвиг кадра гасится плавно за полсекунды;
  * пять кадров перехода строятся по движению точек, а не наложением;
  * звук сводится равномощным наложением, шум моря не щёлкает.

Включается в стиле: ``монтаж.склейка: чистая``. Вызывается из stitch_reel.py.
"""
from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import numpy as np

FPS_ЧИСЛО, FPS_ЗНАМ = 30000, 1001
FPS = FPS_ЧИСЛО / FPS_ЗНАМ
ЗВУК = 48000
НА_КАДР = ЗВУК * FPS_ЗНАМ / FPS_ЧИСЛО          # отсчётов звука на кадр

ПОСЛЕ_РЕЧИ, ДО_РЕЧИ = 0.09, 0.07               # запас тишины у речи, с
ПАУЗА_ВНУТРИ, ПАУЗА_ЗАПЯТАЯ, ПАУЗА_ТОЧКА = 0.17, 0.22, 0.34
МИН_ВЫРЕЗ = 0.20                               # меньше не режем: склейка не окупается
НЕПОХОЖЕ = 21.0                                # кадры по сторонам слишком разные: паузу лучше оставить
ПЕРЕХОД = 5                                    # кадров в переходе
ЗАПАС_КАДРА = 1.07                             # крупность, дающая поле для выравнивания
НАПЛЫВ = 0.04                                  # медленное дыхание крупности
НАХЛЁСТ = 0.03                                 # половина звукового наложения, с


# ---------- звук и паузы ----------

def прочитать_звук(src: str) -> np.ndarray:
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", src, "-vn", "-ac", "2", "-ar", str(ЗВУК),
                        "-f", "f32le", "-"], capture_output=True, check=True)
    return np.frombuffer(r.stdout, np.float32).reshape(-1, 2)


def _уровень(x: np.ndarray, низ: float, верх: float) -> np.ndarray:
    """Уровень полосы в дБ шагом 10 мс, окно 30 мс."""
    from scipy.signal import butter, sosfiltfilt
    y = sosfiltfilt(butter(4, [низ, верх], "band", fs=ЗВУК, output="sos"), x)
    шаг, окно = ЗВУК // 100, ЗВУК * 3 // 100
    сумма = np.cumsum(np.concatenate([[0.0], y ** 2]))
    центры = np.arange(0, len(y), шаг)
    a, b = np.clip(центры - окно // 2, 0, len(y)), np.clip(центры + окно // 2, 0, len(y))
    return 10 * np.log10((сумма[b] - сумма[a]) / np.maximum(b - a, 1) + 1e-12)


def паузы(звук: np.ndarray, начало: float, конец: float, минимум: float = 0.2) -> list[tuple[float, float]]:
    """Тишины внутри отрезка. Две полосы: в верхней слышны «с», «х», «т» на концах слов."""
    а, б = max(0, int((начало - 1) * ЗВУК)), int((конец + 1.5) * ЗВУК)
    моно = звук[а:б].mean(axis=1).astype(float)
    тихо = None
    for низ, верх, доля in ((250, 3400, 0.33), (3600, 9000, 0.42)):
        д = _уровень(моно, низ, верх)
        пол, речь = np.percentile(д, 8), np.percentile(д, 92)
        т = д < пол + доля * (речь - пол)
        тихо = т if тихо is None else тихо & т
    итог, i, сдвиг = [], 0, а / ЗВУК
    while i < len(тихо):
        if not тихо[i]:
            i += 1
            continue
        j = i
        while j < len(тихо) and тихо[j]:
            j += 1
        if (j - i) / 100 >= минимум:
            итог.append((round(сдвиг + i / 100, 3), round(сдвиг + j / 100, 3)))
        i = j
    склеено: list[tuple[float, float]] = []
    for s, e in итог:                          # щелчок до 60 мс паузу не делит
        if склеено and s - склеено[-1][1] <= 0.06:
            склеено[-1] = (склеено[-1][0], e)
        else:
            склеено.append((s, e))
    return [(s, e) for s, e in склеено if e > начало and s < конец]


def без_вдохов(тишины: list[tuple[float, float]], слова: list[dict[str, Any]],
               звук: np.ndarray) -> list[tuple[float, float]]:
    """Тихий вдох между двумя тишинами: слов там нет, значит это одна пауза.

    Всё, что звучит громче половины пути от шума до речи, остаётся: распознавание могло
    не расслышать слово, а потерять слово хуже, чем оставить паузу.

    Слово, начавшееся до паузы, могло прозвучать после неё, поэтому островок без слов
    уходит, только если соседние слова целиком звучат по свою сторону.
    """
    if not тишины:
        return []
    итог: list[tuple[float, float]] = []
    сдвиг = max(0.0, тишины[0][0] - 1)
    д = _уровень(звук[int(сдвиг * ЗВУК): int((тишины[-1][1] + 1) * ЗВУК)].mean(axis=1).astype(float), 250, 3400)
    пол, речь = np.percentile(д, 8), np.percentile(д, 92)
    for s, e in тишины:
        if итог and s - итог[-1][1] <= 0.7:
            a, b = итог[-1][1], s
            занят = any(w["start"] < b - 0.05 and w["end"] > a + 0.05 for w in слова)
            пик = д[int((a - сдвиг) * 100): int((b - сдвиг) * 100) + 1].max()
            if not занят and пик < пол + 0.5 * (речь - пол):
                итог[-1] = (итог[-1][0], e)
                continue
        итог.append((s, e))
    return итог


def прижать_слова(слова: list[dict[str, Any]], тишины: list[tuple[float, float]]) -> list[dict[str, Any]]:
    """Тайминги слов по звуку: распознавание тянет слово через паузу, подпись бежит впереди голоса."""
    итог = []
    for w in слова:
        a, b = float(w["start"]), float(w["end"])
        for s, e in тишины:
            if s <= a < e and s < b <= e:
                continue                       # слово целиком в «тишине»: звуку здесь не верим
            if s <= a < e:
                a = e
            elif s < b <= e:
                b = s
            elif a < s and e < b:
                a, b = (e, b) if b - e > s - a else (a, s)
        итог.append({**w, "start": a, "end": max(b, a + 0.06)})
    for x, y in zip(итог, итог[1:]):
        y["start"] = max(y["start"], x["start"] + 0.04)
        x["end"] = min(x["end"], max(y["start"], x["start"] + 0.04))
    return итог


def сколько_оставить(до: list[dict[str, Any]], s: float) -> float:
    """Пауза после точки длиннее, внутри фразы короче."""
    прошлые = [w for w in до if w["start"] < s]
    знак = str(прошлые[-1]["text"]).strip()[-1:] if прошлые else ""
    return ПАУЗА_ТОЧКА if знак in ".!?…" else ПАУЗА_ЗАПЯТАЯ if знак in ",:;" else ПАУЗА_ВНУТРИ


# ---------- кадры ----------

def _поток(src: str, первый: int, сколько: int, ш: int, в: int, формат: str):
    """Кадры исходника подряд, начиная с номера ``первый`` (сетка 29,97)."""
    байт = ш * в * (3 if формат == "bgr24" else 1)
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-ss", f"{max(первый - 0.5, 0) / FPS:.6f}", "-i", src, "-an",
                          "-vf", f"fps={FPS_ЧИСЛО}/{FPS_ЗНАМ},scale={ш}:{в}:flags=lanczos:in_color_matrix=bt709",
                          "-frames:v", str(сколько), "-pix_fmt", формат, "-f", "rawvideo", "-"],
                         stdout=subprocess.PIPE)
    try:
        for n in range(первый, первый + сколько):
            буфер = p.stdout.read(байт)
            if len(буфер) < байт:
                return
            yield n, np.frombuffer(буфер, np.uint8).reshape((в, ш, 3) if формат == "bgr24" else (в, ш))
    finally:
        p.stdout.close()
        p.terminate()
        p.wait()


def _признаки(к: np.ndarray):
    import cv2
    return cv2.SIFT_create(350).detectAndCompute(к, None)


def _совместить(п: np.ndarray, к: np.ndarray, пп=None, пк=None) -> tuple[float, float, float, float]:
    """Сдвиг и масштаб, которые ставят кадр ``к`` на место кадра ``п``, и остаток различия (0 хорошо)."""
    import cv2
    a, da = пп or _признаки(п)
    b, db = пк or _признаки(к)
    м = None
    if da is not None and db is not None and len(a) > 8 and len(b) > 8:
        пары = [x for x, y in cv2.BFMatcher().knnMatch(db, da, k=2) if x.distance < 0.75 * y.distance]
        if len(пары) >= 8:
            м, _ = cv2.estimateAffinePartial2D(np.float32([b[x.queryIdx].pt for x in пары]),
                                               np.float32([a[x.trainIdx].pt for x in пары]),
                                               ransacReprojThreshold=4)
    if м is None:
        м = np.float32([[1, 0, 0], [0, 1, 0]])
    масштаб = float(np.hypot(м[0, 0], м[1, 0]))
    в, ш = п.shape
    цх, цу = ш / 2, в * 0.42
    dx = м[0, 0] * цх + м[0, 1] * цу + м[0, 2] - цх
    dy = м[1, 0] * цх + м[1, 1] * цу + м[1, 2] - цу
    сдвинут = cv2.warpAffine(к, м, (ш, в), borderMode=cv2.BORDER_REPLICATE)
    окно = (slice(int(в * .12), int(в * .85)), slice(int(ш * .05), int(ш * .95)))
    мутно = lambda z: cv2.GaussianBlur(z, (5, 5), 0)[окно].astype(np.float32)
    остаток = float(np.abs(мутно(п) - мутно(сдвинут)).mean())
    return dx / ш, dy / ш, масштаб, остаток      # сдвиг в долях ширины


def слить_смежные(куски: list[dict[str, Any]], звук: np.ndarray) -> list[dict[str, Any]]:
    """Соседние куски, между которыми в записи только тишина, это одна живая речь.

    Если между ними что-то звучит, значит фразу убрали нарочно: такой стык остаётся.
    """
    итог: list[dict[str, Any]] = []
    for к in куски:
        к = {**к, "words": list(к["words"])}
        if итог and -0.3 <= к["start"] - итог[-1]["end"] <= 1.5:
            a, b = итог[-1]["end"], к["start"]
            тихо = b - a <= 0.05 or any(s <= a + 0.12 and e >= b - 0.12 for s, e in паузы(звук, a - 1, b + 1))
            if тихо:
                было = {(w["text"], round(w["start"], 2)) for w in итог[-1]["words"]}
                итог[-1]["words"] += [w for w in к["words"] if (w["text"], round(w["start"], 2)) not in было]
                итог[-1]["end"] = max(итог[-1]["end"], к["end"])
                continue
        итог.append(к)
    return итог


def спланировать(план: dict[str, Any], звук: np.ndarray) -> tuple[list[tuple[int, int]], list[dict], list[dict]]:
    """Отрезки исходника в номерах кадров [первый, за последним), стыки и слова во времени ролика."""
    отрезки: list[tuple[int, int]] = []
    стыки: list[dict] = []
    слова_ролика: list[dict] = []
    вышло = 0
    for кусок in слить_смежные(план["pieces"], звук):
        нач, кон = float(кусок["start"]), float(кусок["end"])
        все = паузы(звук, нач, кон)
        слова = прижать_слова(кусок["words"], все)
        все = без_вдохов(все, слова, звук)
        # края: первый кадр уже говорит, после последнего слова короткий выдох
        for s, e in все:
            if s <= нач + 0.05 and слова and e <= слова[0]["end"]:
                нач = max(нач, e - ДО_РЕЧИ)
        if слова:
            хвост = next((s for s, e in все if s >= слова[-1]["start"] and e > кон - 0.6), None)
            if хвост is not None:
                кон = max(хвост + 0.42, min(кон, хвост + 0.42))
        первый, последний = round(нач * FPS), round(кон * FPS)
        мелкие = {n: к for n, к in _поток(план["src"], первый, последний - первый, 270, 480, "gray")}
        от = первый
        точки: dict[int, Any] = {}
        признаки = lambda n: точки.setdefault(n, None) or точки.__setitem__(n, _признаки(мелкие[n])) or точки[n]
        for s, e in все:
            if s < нач + 0.15 or e > кон - 0.05:
                continue
            оставить = сколько_оставить(слова, s)
            if (e - s) - оставить < МИН_ВЫРЕЗ:
                continue
            выбор = None
            кадров = round(оставить * FPS)
            a0, b1 = int(np.ceil((s + ПОСЛЕ_РЕЧИ) * FPS)), int(np.floor((e - ДО_РЕЧИ) * FPS))
            s0, e1 = round(s * FPS), round(e * FPS)
            for вых in range(a0, b1, 2):                    # вых: за последним кадром слева
                for лишний in (-1, 1):
                    вх = e1 - (кадров + лишний - (вых - s0))
                    if вх > b1 or вх - вых < ПЕРЕХОД + 1 or вых - 1 not in мелкие or вх not in мелкие:
                        continue
                    dx, dy, м, ост = _совместить(мелкие[вых - 1], мелкие[вх], признаки(вых - 1), признаки(вх))
                    цена = ост + 60 * abs(dx) + 40 * abs(dy) + 60 * abs(м - 1)
                    if выбор is None or цена < выбор["цена"]:
                        выбор = {"вых": вых, "вх": вх, "dx": dx, "dy": dy, "м": м, "остаток": ост, "цена": цена}
            if выбор is None or выбор["остаток"] > НЕПОХОЖЕ or выбор["вых"] <= от + ПЕРЕХОД:
                continue
            отрезки.append((от, выбор["вых"]))
            вышло += выбор["вых"] - от
            стыки.append({**выбор, "кадр": вышло, "пауза": [s, e], "осталось": round(e - s - (выбор["вх"] - выбор["вых"]) / FPS, 3)})
            от = выбор["вх"]
        отрезки.append((от, последний))
        вышло += последний - от
        слова_ролика += слова
    # время слов в ролике
    def во_времени(t: float) -> float:
        было = 0
        for a, b in отрезки:
            if t * FPS < a:
                return было / FPS
            if t * FPS < b:
                return (было + t * FPS - a) / FPS
            было += b - a
        return было / FPS
    слова_ролика = [{**w, "start": во_времени(w["start"]), "end": во_времени(w["end"])} for w in слова_ролика]
    return отрезки, стыки, слова_ролика


def свести_звук(звук: np.ndarray, отрезки: list[tuple[int, int]]) -> np.ndarray:
    """Куски со звуковым наложением на стыках; длина ровно по кадрам, губы не расходятся."""
    всего = sum(b - a for a, b in отрезки)
    итог = np.zeros((round(всего * НА_КАДР), 2), np.float32)
    w, было = int(НАХЛЁСТ * ЗВУК), 0
    дуга = np.sin(np.linspace(0, np.pi / 2, 2 * w, dtype=np.float32))[:, None]
    for i, (a, b) in enumerate(отрезки):
        куда, до = round(было * НА_КАДР), round((было + b - a) * НА_КАДР)
        откуда = round(a * НА_КАДР)
        л = w if i and куда >= w and откуда >= w else 0
        п = w if i + 1 < len(отрезки) else 0
        x = звук[откуда - л: откуда + (до - куда) + п].copy()
        if л:
            x[:2 * w] *= дуга
        if п:
            x[-2 * w:] *= дуга[::-1]
        конец = min(куда - л + len(x), len(итог))
        итог[куда - л: конец] += x[: конец - (куда - л)]
        было += b - a
    край = int(0.02 * ЗВУК)
    итог[:край] *= np.linspace(0, 1, край, dtype=np.float32)[:, None]
    хвост = min(int(0.2 * ЗВУК), len(итог))
    итог[-хвост:] *= np.linspace(1, 0, хвост, dtype=np.float32)[:, None]
    return итог


def _камера(отрезки, стыки, ш: int) -> list[tuple[float, float, float]]:
    """Для каждого кадра ролика: сдвиг (точки) и масштаб, гасящие прыжок головы после стыка."""
    x, v, путь = np.zeros(3), np.zeros(3), []
    жёсткость, dt, номер = 6.5, 1 / FPS, 0
    скачки = {с["кадр"]: np.array([с["dx"] * ш, с["dy"] * ш, np.log(с["м"])]) for с in стыки}
    всего = sum(b - a for a, b in отрезки)
    for номер in range(всего):
        if номер in скачки:
            x = x + скачки[номер]
        путь.append((float(x[0]), float(x[1]), float(np.exp(x[2]))))
        v = v + (-2 * жёсткость * v - жёсткость ** 2 * x) * dt
        x = x + v * dt
    return путь


def _матрица(сдвиг, номер: int, ш: int, в: int) -> np.ndarray:
    """Перевод точек исходника в кадр ролика: крупность, выравнивание, без пустых краёв."""
    dx, dy, м = сдвиг
    крупно = ЗАПАС_КАДРА + НАПЛЫВ / 2 * (1 - np.cos(2 * np.pi * номер / FPS / 14))
    к = max(крупно * м, 1.0)
    цх, цу = ш / 2, в * 0.42
    tx, ty = цх + dx * крупно - к * цх, цу + dy * крупно - к * цу
    tx, ty = float(np.clip(tx, ш - к * ш, 0)), float(np.clip(ty, в - к * в, 0))
    return np.float32([[к, 0, tx], [0, к, ty]])


def _надёжно(туда: np.ndarray, обратно: np.ndarray) -> np.ndarray:
    """Движение только там, где путь туда и обратно сходится.

    У края головы открывается фон, которого в другом кадре нет: движение там выдумано,
    и кожа размазывается по морю. В таких местах точки стоят, кадры просто сменяются.
    """
    import cv2
    в, ш = туда.shape[:2]
    сx, сy = np.meshgrid(np.arange(ш, dtype=np.float32), np.arange(в, dtype=np.float32))
    назад = cv2.remap(обратно, сx + туда[..., 0], сy + туда[..., 1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    промах = np.linalg.norm(туда + назад, axis=2)
    плохо = cv2.dilate((промах > 2.0).astype(np.float32), np.ones((9, 9), np.uint8))
    return туда * (1 - cv2.GaussianBlur(плохо, (0, 0), 4))[..., None]


def _переход(а: np.ndarray, б: np.ndarray, доля: float) -> np.ndarray:
    """Промежуточный кадр по движению точек: оба кадра идут навстречу, двоения нет."""
    import cv2
    в, ш = а.shape[:2]
    м = 3
    ga, gb = (cv2.cvtColor(cv2.resize(z, (ш // м, в // м), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
              for z in (а, б))
    dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
    f, g = dis.calc(ga, gb, None), dis.calc(gb, ga, None)
    f, g = _надёжно(f, g), _надёжно(g, f)
    f, g = (cv2.resize(cv2.GaussianBlur(z, (0, 0), 3), (ш, в)) * м for z in (f, g))
    сx, сy = np.meshgrid(np.arange(ш, dtype=np.float32), np.arange(в, dtype=np.float32))
    а2 = cv2.remap(а, сx - f[..., 0] * доля, сy - f[..., 1] * доля, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    б2 = cv2.remap(б, сx - g[..., 0] * (1 - доля), сy - g[..., 1] * (1 - доля), cv2.INTER_LINEAR,
                   borderMode=cv2.BORDER_REPLICATE)
    return cv2.addWeighted(а2, 1 - доля, б2, доля, 0)


# ---------- подписи ----------

def чистый_текст(слова: list[dict]) -> list[dict]:
    """«что -то» в «что-то», первая буква заглавная, в конце точка, а не запятая."""
    итог: list[dict] = []
    for w in слова:
        т = str(w["text"]).strip()
        if итог and т.startswith("-") and len(т) > 1:
            итог[-1] = {**итог[-1], "text": итог[-1]["text"] + т, "end": w["end"]}
        elif т:
            итог.append({**w, "text": т})
    if итог:
        итог[0]["text"] = итог[0]["text"][:1].upper() + итог[0]["text"][1:]
        итог[-1]["text"] = итог[-1]["text"].rstrip(",;:- ")
    return итог


def подписи(слова: list[dict], стиль: dict[str, Any], tmp: Path, всего: float) -> list[tuple[float, float, Path]]:
    from cut_reel import group_phrases, отрисовщик_субтитров
    render, параметры = отрисовщик_субтитров(стиль)
    from субтитры_нарезка import план_по_смыслу
    from cut_reel import make_font
    слова = чистый_текст(слова)
    фразы = group_phrases(слова, параметры, план=план_по_смыслу(слова, параметры, make_font(параметры, 600)))
    тихо_до = float(стиль["обложка"].get("длительность", 0)) - 0.25 if стиль["монтаж"].get("подписи_после_обложки") else 0
    итог = []
    for i, ф in enumerate(фразы):
        дальше = фразы[i + 1][0]["start"] if i + 1 < len(фразы) else всего
        конец = дальше if дальше - ф[-1]["end"] < 0.6 else ф[-1]["end"] + 0.25
        for j, w in enumerate(ф):
            a = w["start"]
            b = ф[j + 1]["start"] if j + 1 < len(ф) else конец
            if b <= тихо_до:
                continue
            png = tmp / f"п{i:02d}_{j:02d}.png"
            render(ф, j, png, параметры)
            итог.append((max(a, тихо_до), b, png))
    return итог


# ---------- сборка ----------

def собрать(план: dict[str, Any], стиль: dict[str, Any], разметка=None) -> dict[str, Any]:
    import cv2
    from PIL import Image
    ш, в = int(стиль["формат"]["ширина"]), int(стиль["формат"]["высота"])
    out = Path(план["out"])
    out.parent.mkdir(parents=True, exist_ok=True)
    звук = прочитать_звук(план["src"])
    отрезки, стыки, слова = разметка or спланировать(план, звук)
    всего = sum(b - a for a, b in отрезки)
    камера = _камера(отрезки, стыки, ш)

    # какие кадры исходника нужны каждому кадру ролика: (а, матрица_а, б, матрица_б, доля)
    кадры: list[tuple[int, int, int | None, int, float]] = []
    for a, b in отрезки:
        кадры += [(n, len(кадры) + i, None, 0, 0.0) for i, n in enumerate(range(a, b))]
    for с in стыки:
        for i in range(ПЕРЕХОД):
            j = i - ПЕРЕХОД // 2
            к = с["кадр"] + j
            if 0 <= к < всего:
                доля = (i + 1) / (ПЕРЕХОД + 1)
                кадры[к] = (с["вых"] + j, min(к, с["кадр"] - 1), с["вх"] + j, max(к, с["кадр"]), доля * доля * (3 - 2 * доля))
    нужен: dict[int, int] = {}
    for к, (n, _, m, _, _) in enumerate(кадры):
        нужен[n] = к
        if m is not None:
            нужен[m] = к

    with tempfile.TemporaryDirectory(prefix="chisto_") as папка:
        tmp = Path(папка)
        титры = подписи(слова, стиль, tmp, всего / FPS)
        свод = свести_звук(звук, отрезки)
        (tmp / "a.f32").write_bytes(свод.tobytes())
        enc = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{ш}x{в}",
                                "-r", f"{FPS_ЧИСЛО}/{FPS_ЗНАМ}", "-i", "-", "-f", "f32le", "-ar", str(ЗВУК), "-ac", "2",
                                "-i", str(tmp / "a.f32"), "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
                                "-c:v", "libx264", "-threads", "4", "-preset", "medium", "-crf", "16",
                                "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
                                "-c:a", "aac", "-b:a", "256k", str(out)], stdin=subprocess.PIPE)
        последний = max(нужен)
        читаю = {"поток": iter(()), "дальше": None}
        запас: dict[int, np.ndarray] = {}
        слой: tuple[Path, np.ndarray, np.ndarray] | None = None
        номер_титра = 0

        def взять(n: int, сейчас: int) -> np.ndarray:
            # куски могут идти не по порядку съёмки или далеко друг от друга: тогда чтение начинается заново
            if n not in запас and (читаю["дальше"] is None or not 0 <= n - читаю["дальше"] <= 150):
                читаю["поток"].close() if hasattr(читаю["поток"], "close") else None
                читаю["поток"] = _поток(план["src"], n, последний - n + 1, ш, в, "bgr24")
            while n not in запас:
                k, кадр = next(читаю["поток"])
                читаю["дальше"] = k + 1
                if нужен.get(k, -1) >= сейчас:
                    запас[k] = кадр
            return запас[n]

        for к, (n, кам_а, m, кам_б, доля) in enumerate(кадры):
            кадр = cv2.warpAffine(взять(n, к), _матрица(камера[кам_а], к, ш, в), (ш, в), flags=cv2.INTER_CUBIC,
                                  borderMode=cv2.BORDER_REPLICATE)
            if m is not None:
                другой = cv2.warpAffine(взять(m, к), _матрица(камера[кам_б], к, ш, в), (ш, в), flags=cv2.INTER_CUBIC,
                                        borderMode=cv2.BORDER_REPLICATE)
                кадр = _переход(кадр, другой, доля)
            t = к / FPS
            while номер_титра < len(титры) and титры[номер_титра][1] <= t:
                номер_титра += 1
            if номер_титра < len(титры) and титры[номер_титра][0] <= t:
                png = титры[номер_титра][2]
                if слой is None or слой[0] != png:
                    z = np.asarray(Image.open(png).convert("RGBA")).astype(np.float32)
                    ys = np.where(z[..., 3].any(axis=1))[0]
                    полоса = slice(int(ys.min()), int(ys.max()) + 1) if len(ys) else slice(0, 1)
                    слой = (png, z[полоса], полоса)
                _, z, полоса = слой
                альфа = z[..., 3:] / 255
                кадр = кадр.copy()
                кадр[полоса] = (кадр[полоса] * (1 - альфа) + z[..., 2::-1] * альфа + 0.5).astype(np.uint8)
            enc.stdin.write(кадр.tobytes())
            for старый in [q for q in запас if нужен[q] <= к]:
                del запас[старый]
        enc.stdin.close()
        if enc.wait() != 0:
            raise RuntimeError("сборка: ffmpeg не записал ролик")
    было = sum(p["end"] - p["start"] for p in план["pieces"])
    отчёт = {"было_с": round(было, 2), "стало_с": round(всего / FPS, 2), "стыков": len(стыки),
             "стыки": [{"на_секунде": round(с["кадр"] / FPS, 2), "пауза": с["пауза"], "осталось_с": с["осталось"],
                        "сдвиг_точек": [round(с["dx"] * ш), round(с["dy"] * ш)], "масштаб": round(с["м"], 3),
                        "остаток": round(с["остаток"], 1)} for с in стыки], "слова": слова}
    out.with_name(out.stem + "_стыки.json").write_text(json.dumps(отчёт, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"OK {out} ({отчёт['было_с']} -> {отчёт['стало_с']} с, стыков {len(стыки)})")
    return отчёт
