"""Резчик не теряет слова после паузы и не рвёт живую речь (разбор 12.12.2026: «плохие привычки легко… получить»)."""
import json
import math
import struct
import subprocess
import sys
import wave
from pathlib import Path

import yaml

КОРЕНЬ = Path(__file__).resolve().parent.parent


def резать(tmp_path, речь, слова, сценарий, *флаги):
    """речь: отрезки, где звучит тон; остальное тихий шум."""
    частота, длина = 16000, max(b for _, b in речь) + 1.5
    with wave.open(str(tmp_path / "з.wav"), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(частота)
        w.writeframes(b"".join(struct.pack("<h", int(
            (9000 if any(a <= i / частота < b for a, b in речь) else 60) * math.sin(i * 2 * math.pi * 700 / частота)))
            for i in range(int(длина * частота))))
    (tmp_path / "ч.json").write_text(json.dumps({"segments": [{"words": [
        {"word": с, "start": a, "end": b} for с, a, b in слова]}]}), encoding="utf-8")
    (tmp_path / "с.txt").write_text(сценарий, encoding="utf-8")
    r = subprocess.run([sys.executable, str(КОРЕНЬ / "куски_из_текста.py"), str(tmp_path / "с.txt"),
                        str(tmp_path / "ч.json"), str(tmp_path / "з.wav"), "--слова", str(tmp_path / "и.json"), *флаги],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    готово = json.loads((tmp_path / "и.json").read_text(encoding="utf-8"))["segments"][0]["words"]
    return yaml.safe_load(r.stdout), [w["word"].strip() for w in готово]


def покрыто(куски, a, b):
    return any(x <= a and b <= y for x, y in куски)


def test_слово_после_паузы_не_теряется(tmp_path):
    # распознавание поставило начало «получить» до паузы, звучит оно после неё
    речь = [(1.0, 2.0), (3.0, 3.6)]
    слова = [("легко", 1.0, 1.6), ("получить,", 1.8, 3.6)]
    ответ, _ = резать(tmp_path, речь, слова, "1.00 1.80 | легко получить,\n", "--пауза", "0.8")
    assert покрыто(ответ["куски"], 3.0, 3.6) and len(ответ["куски"]) == 1


def test_слитно_фразы_подряд_без_склейки(tmp_path):
    речь = [(1.0, 2.0), (2.5, 3.5)]
    слова = [("раз", 1.0, 2.0), ("два", 2.5, 3.5)]
    ответ, _ = резать(tmp_path, речь, слова, "1.00 1.00 | раз\n2.50 2.50 | два\n", "--пауза", "1.6", "--слитно")
    assert len(ответ["куски"]) == 1 and ответ["проверка"] == []


def test_слитно_короткое_слово_уходит_только_из_субтитров(tmp_path):
    речь = [(1.0, 3.0)]
    слова = [("мы", 1.0, 1.8), ("ну", 1.8, 2.1), ("идём", 2.1, 3.0)]
    ответ, субтитры = резать(tmp_path, речь, слова, "1.00 1.00 | мы\n2.10 2.10 авто=1 | идём\n", "--пауза", "1.6", "--слитно")
    assert len(ответ["куски"]) == 1 and субтитры == ["мы", "идём"]


def test_разрез_по_живой_речи_виден_в_проверке(tmp_path):
    речь = [(1.0, 6.0)]
    слова = [("начало", 1.0, 2.0), ("долгий", 2.0, 3.5), ("хвост", 3.5, 5.0), ("конец", 5.0, 6.0)]
    ответ, _ = резать(tmp_path, речь, слова, "1.00 1.00 | начало\n5.00 5.00 | конец\n", "--пауза", "1.6", "--слитно")
    assert len(ответ["куски"]) == 2
    assert any("по живой речи" in з for з in ответ["проверка"])


def test_вычеркнутое_человеком_вырезается(tmp_path):
    речь = [(1.0, 1.8), (2.1, 2.5), (2.8, 3.6)]
    слова = [("так", 1.0, 1.8), ("не", 2.1, 2.5), ("надо", 2.8, 3.6)]
    ответ, _ = резать(tmp_path, речь, слова, "1.00 1.00 | так\n2.80 2.80 | надо\n", "--пауза", "1.6", "--слитно")
    assert len(ответ["куски"]) == 2 and not покрыто(ответ["куски"], 2.1, 2.5)


def test_строка_помечена_авто_только_для_паразитов():
    from youcut.план import автоплан, строки_сценария
    слова = [{"word": с, "start": i * 0.4, "end": i * 0.4 + 0.35} for i, с in enumerate("мы ээ идём не туда".split())]
    фразы = автоплан(слова)
    assert [" авто=1 " in с for с in строки_сценария(фразы, слова)] == [False, True]
    фразы[0].вырезано_слов = [1, 3]
    assert [" авто=1 " in с for с in строки_сценария(фразы, слова)] == [False, True, False]


def test_go_отказывает_рваному_ролику(tmp_path, monkeypatch):
    import pytest

    from youcut import публикация as пуб
    monkeypatch.setattr(пуб, "прочитать_состояние", lambda *_: {"статус": "ждёт go", "брак": ["обрыв по живой речи на 5.00 с"]})
    with pytest.raises(пуб.ОтказБезGo, match="рваный монтаж"):
        пуб.go(None, "x", публикатор=lambda *_: (True, ""), подтверждение="go")
