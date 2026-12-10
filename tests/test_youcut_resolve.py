"""Тесты Resolve-движка youcut на заглушке API: настоящий Resolve не нужен."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

КОРЕНЬ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(КОРЕНЬ))

from youcut import движок_resolve as dr  # noqa: E402


class Проект:
    def __init__(self, журнал):
        self.j = журнал
        self.настройки = {}
        self.пул = Пул(журнал)
        self.идёт = 2

    def SetSetting(self, k, v):
        self.j.append(("SetSetting", k, v))
        self.настройки[k] = v
        return True

    def GetMediaPool(self):
        return self.пул

    def SetRenderSettings(self, d):
        self.j.append(("SetRenderSettings", d))
        self.d = d
        return True

    def AddRenderJob(self):
        self.j.append(("AddRenderJob",))
        return "job1"

    def StartRendering(self, job):
        self.j.append(("StartRendering", job))
        Path(self.d["TargetDir"], self.d["CustomName"] + ".mp4").write_bytes(b"x")
        return True

    def IsRenderingInProgress(self):
        self.идёт -= 1
        return self.идёт > 0


class Пул:
    def __init__(self, j):
        self.j = j

    def ImportMedia(self, пути):
        self.j.append(("ImportMedia", пути))
        return [f"item:{пути[0]}"]

    def CreateEmptyTimeline(self, имя):
        self.j.append(("CreateEmptyTimeline", имя))
        return True

    def AppendToTimeline(self, элементы):
        self.j.append(("AppendToTimeline", элементы))
        return [object()] * len(элементы)


class Менеджер:
    def __init__(self, проект):
        self.проект = проект

    def CreateProject(self, имя):
        return self.проект


class Resolve:
    def __init__(self):
        self.журнал = []
        self.проект = Проект(self.журнал)

    def GetProjectManager(self):
        return Менеджер(self.проект)


def прогон(tmp_path, **kw):
    r = Resolve()
    srt = tmp_path / "a.srt"
    srt.write_text("1\n", encoding="utf-8")
    итог = dr.собрать(tmp_path / "in.mov", [[1.0, 3.0], [5.0, 6.5]], 30, tmp_path / "out" / "ролик",
                      srt=srt, resolve=r, ждать=0, **kw)
    return r, итог


def test_вертикальные_настройки(tmp_path):
    r, _ = прогон(tmp_path)
    assert r.проект.настройки["timelineResolutionWidth"] == "1080"
    assert r.проект.настройки["timelineResolutionHeight"] == "1920"
    assert r.проект.d["FormatWidth"] == 1080 and r.проект.d["FormatHeight"] == 1920


def test_диапазоны_кадров(tmp_path, monkeypatch):
    monkeypatch.setattr(dr, "КОНЕЦ_ВКЛЮЧИТЕЛЬНО", True)
    assert dr.диапазоны_кадров([[1.0, 3.0], [5.0, 6.5]], 30) == [
        {"startFrame": 30, "endFrame": 89}, {"startFrame": 150, "endFrame": 194}]
    monkeypatch.setattr(dr, "КОНЕЦ_ВКЛЮЧИТЕЛЬНО", False)
    assert dr.диапазоны_кадров([[1.0, 3.0]], 30) == [{"startFrame": 30, "endFrame": 90}]
    with pytest.raises(ValueError):
        dr.диапазоны_кадров([[1.0, 1.0]], 30)


def test_порядок_вызовов(tmp_path):
    r, итог = прогон(tmp_path)
    имена = [x[0] for x in r.журнал]
    assert имена.index("AppendToTimeline") < имена.index("AddRenderJob") < имена.index("StartRendering")
    assert имена.count("ImportMedia") == 2          # исходник и SRT
    assert имена.index("SetSetting") < имена.index("ImportMedia")
    ап = next(x for x in r.журнал if x[0] == "AppendToTimeline")[1]
    assert len(ап) == 2 and ап[0]["mediaPoolItem"].startswith("item:") and "startFrame" in ап[0]
    assert итог.name == "ролик.mp4" and итог.is_file()


def test_отказ_настройки(tmp_path):
    r = Resolve()
    r.проект.SetSetting = lambda k, v: False
    with pytest.raises(RuntimeError, match="SetSetting"):
        dr.собрать(tmp_path / "in.mov", [[0, 2]], 30, tmp_path / "o", resolve=r)


def test_выбор_движка_по_переменной():
    assert dr.выбрать_движок({}) == "ffmpeg"
    assert dr.выбрать_движок({"YOUCUT_ENGINE": ""}) == "ffmpeg"
    assert dr.выбрать_движок({"YOUCUT_ENGINE": "Resolve"}) == "resolve"
    with pytest.raises(ValueError):
        dr.выбрать_движок({"YOUCUT_ENGINE": "premiere"})


def test_resolve_не_запущен(monkeypatch):
    monkeypatch.setitem(sys.modules, "DaVinciResolveScript", None)
    with pytest.raises(dr.ResolveНедоступен, match="Resolve Studio не запущен"):
        dr.подключиться()


def test_srt_сдвиг_по_склейке():
    слова = [{"word": "а", "start": 1.0, "end": 1.5}, {"word": "б", "start": 1.5, "end": 2.0},
             {"word": "в", "start": 5.0, "end": 5.5}]
    srt = dr.srt_из_слов(слова, [[1.0, 2.0], [5.0, 6.0]], на_строку=2)
    assert "00:00:00,000 --> 00:00:01,000\nа б" in srt
    assert "00:00:01,000 --> 00:00:01,500\nв" in srt
