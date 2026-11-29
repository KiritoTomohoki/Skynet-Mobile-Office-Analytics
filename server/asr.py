"""Offline Russian speech recognition with FFmpeg and whisper.cpp."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

MAX_AUDIO_SECONDS = 30 * 60
MAX_ASR_TURNS = 1000
NOISE_NOTATION = re.compile(r"\[[^\[\]]*\]|\([^()]*\)")


class ASRUnavailable(Exception):
    """The local recognition tool or model has not been configured."""


class ASRFailed(Exception):
    """The audio could not be decoded or recognized."""


def has_transcribed_words(text: str) -> bool:
    return any(char.isalnum() for char in NOISE_NOTATION.sub("", text))


def _transcript(output: Path) -> list[dict]:
    try:
        data = json.loads(output.read_text(encoding="utf-8"))
        if data["model"]["multilingual"] is not True:
            raise ASRUnavailable("Для русского языка нужна многоязычная модель Whisper.")
        turns = []
        for segment in data["transcription"]:
            text = segment["text"].strip()
            start, end = segment["offsets"]["from"], segment["offsets"]["to"]
            if not has_transcribed_words(text):
                continue
            if len(text) > 6000:
                raise ASRFailed("Распознанная реплика слишком длинная.")
            if type(start) is not int or type(end) is not int or not 0 <= start <= end:
                raise ValueError("Invalid audio timestamps")
            turns.append({
                "turn_id": f"t{len(turns) + 1}",
                "role": "unknown",
                "text": text,
                "start_ms": start,
                "end_ms": end,
            })
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        raise ASRFailed("Не удалось прочитать результат распознавания.") from error

    if len(turns) > MAX_ASR_TURNS:
        raise ASRFailed("Запись содержит слишком много реплик. Разделите её на части.")
    return turns


def transcribe_audio(audio_path: Path) -> list[dict]:
    """Normalize local audio and preserve timestamps without inferring speaker roles."""
    model_setting = os.environ.get("WHISPER_MODEL")
    model = Path(model_setting).expanduser() if model_setting else None
    ffmpeg = shutil.which(os.environ.get("FFMPEG_CLI", "ffmpeg"))
    whisper = shutil.which(os.environ.get("WHISPER_CLI", "whisper-cli"))
    if not ffmpeg or not whisper or model is None or not model.is_file():
        raise ASRUnavailable("Для локального распознавания нужны ffmpeg, whisper-cli и WHISPER_MODEL.")

    with tempfile.TemporaryDirectory(prefix="skynet-asr-") as scratch:
        wav = Path(scratch) / "audio.wav"
        output = Path(scratch) / "transcript"
        try:
            subprocess.run(
                [
                    ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error",
                    "-protocol_whitelist", "file,pipe",
                    "-format_whitelist", "wav,ogg,mp3,matroska,webm,mov",
                    "-i", str(audio_path.resolve()), "-map", "0:a:0", "-vn", "-sn", "-dn",
                    "-t", str(MAX_AUDIO_SECONDS + 1), "-ar", "16000", "-ac", "1",
                    "-c:a", "pcm_s16le", str(wav),
                ],
                check=True, timeout=120, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            with wave.open(str(wav), "rb") as audio:
                if audio.getnframes() > MAX_AUDIO_SECONDS * audio.getframerate():
                    raise ASRFailed("Максимальная продолжительность записи составляет 30 минут.")
                if not audio.getnframes():
                    raise ASRFailed("В файле нет аудиоданных.")

            subprocess.run(
                [
                    whisper, "--model", str(model.resolve()), "--file", str(wav),
                    "--language", "ru", "--output-json", "--output-file", str(output),
                ],
                check=True, timeout=600, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except (OSError, EOFError, subprocess.SubprocessError, wave.Error) as error:
            raise ASRFailed("Локальное распознавание аудио завершилось ошибкой.") from error
        return _transcript(output.with_suffix(".json"))
