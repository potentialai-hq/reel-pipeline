"""Слова с таймингами локальным faster-whisper (тот же движок, что у шлюза myos-transcribe).

Запускается питоном окружения шлюза, где faster-whisper уже стоит:
    <transcribe>/.venv/bin/python слова_локально.py <звук.wav> <выход.json> [модель]
Нужен, пока локальный провайдер шлюза не отдаёт слова (supports_words=False).
Бесплатно, без облака. Формат выхода как у шлюза и Whisper: segments[].words[].
"""
import json
import os
import sys

from faster_whisper import WhisperModel


def main() -> int:
    wav, выход = sys.argv[1], sys.argv[2]
    модель = sys.argv[3] if len(sys.argv) > 3 else "medium"
    m = WhisperModel(модель, device="cpu", compute_type="int8", cpu_threads=os.cpu_count() or 4)
    сегменты, info = m.transcribe(wav, language="ru", beam_size=5, vad_filter=False, word_timestamps=True,
                                   condition_on_previous_text=False)
    итог = []
    for s in сегменты:
        итог.append({"start": s.start, "end": s.end, "text": s.text.strip(),
                     "words": [{"word": w.word.strip(), "start": w.start, "end": w.end} for w in (s.words or [])]})
    with open(выход, "w", encoding="utf-8") as f:
        json.dump({"provider": "local-faster-whisper", "model": модель, "language": "ru",
                   "duration_sec": info.duration, "cost_usd": 0, "segments": итог}, f, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
