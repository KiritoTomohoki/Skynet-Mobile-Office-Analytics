import json
from pathlib import Path

import pytest

from server.analysis import analyze_visit, answer_question
from server.asr import ASRUnavailable, _transcript, transcribe_audio

EXAMPLES = Path(__file__).resolve().parents[1] / "contracts" / "examples"


def _turn(turn_id, role, text):
    return {"turn_id": turn_id, "role": role, "text": text}


def _visit(turns, *, region="demo-north", shift_date="2026-11-29"):
    return analyze_visit({"visit_id": "visit", "region": region, "shift_date": shift_date}, turns)


def test_fixture_prices_outcome_and_evidence():
    visit = json.loads((EXAMPLES / "visit-request.json").read_text(encoding="utf-8"))
    expected = json.loads((EXAMPLES / "analysis-ready.json").read_text(encoding="utf-8"))
    result = analyze_visit(visit, visit["transcript"])
    for key in ("outcome", "transcript", "price_checks", "coaching", "rubric", "unknown_fields", "evidence_turn_ids"):
        assert result[key] == expected[key]
    answer = answer_question(result, "Сколько стоит подключение?")
    assert answer["insufficient_data"] is False
    assert "1500 ₽" in answer["answer"] and "650 ₽" not in answer["answer"]
    assert answer["evidence"] == [{"turn_id": "t2", "quote": visit["transcript"][1]["text"]}]
    assert answer_question(result, "Сколько стоит Дом 200?")["insufficient_data"]
    assert answer_question(result, "Сколько визитов было у другого продавца?")["insufficient_data"]


def test_late_correction_keeps_each_original_quote():
    turns = [
        _turn("t1", "seller", "Абонентская плата Дом 100 — 700 ₽ в месяц, а подключение — 1500 ₽ разово."),
        _turn("t2", "customer", "Это дорого."),
        _turn("t3", "seller", "Поправлюсь: абонентская плата 650 рублей в месяц."),
    ]
    result = _visit(turns)
    assert [(p["status"], p["payment_type"], p["stated_rub"]) for p in result["price_checks"]] == [
        ("corrected", "monthly", 700), ("confirmed", "one_time", 1500), ("confirmed", "monthly", 650),
    ]
    for check in result["price_checks"]:
        assert check["quote"] == next(turn["text"] for turn in turns if turn["turn_id"] == check["turn_id"])
    assert result["outcome"] == "unknown"


@pytest.mark.parametrize(
    "region,shift_date,text,expected,status",
    [
        ("demo-north", "2026-10-31", "Дом 100 стоит 650 ₽ в месяц.", 600, "mismatch"),
        ("demo-north", "2026-11-01", "Дом 100 стоит 650 ₽ в месяц.", 650, "confirmed"),
        ("demo-south", "2026-11-01", "Дом 100 стоит 650 ₽ в месяц.", 750, "mismatch"),
        ("demo-north", "2026-11-01", "В Южном районе Дом 100 стоит 650 ₽ в месяц.", None, "insufficient_data"),
        ("demo-north", "2026-11-01", "Дом 100 стоит 550 ₽ в месяц по акции.", None, "insufficient_data"),
        ("demo-north", "2027-01-01", "Дом 100 стоит 650 ₽ в месяц.", None, "insufficient_data"),
        ("demo-north", "2026-11-01", "Дом 100 стоит 650 ₽.", None, "insufficient_data"),
        (None, "2026-11-01", "Дом 100 стоит 650 ₽ в месяц.", None, "insufficient_data"),
    ],
)
def test_catalog_checks_region_tariff_date_and_type(region, shift_date, text, expected, status):
    result = _visit([_turn("t1", "seller", text)], region=region, shift_date=shift_date)
    check, = result["price_checks"]
    assert check["expected_rub"] == expected
    assert check["status"] == status
    assert check["quote"] == text


def test_unknown_role_and_refusal_reason_are_not_guessed():
    with_unknown = _visit([
        _turn("t1", "unknown", "Нет, не хочу подключаться: это дорого."),
        _turn("t2", "unknown", "Абонентская плата Дом 100 — 650 ₽ в месяц."),
    ])
    assert with_unknown["outcome"] == "unknown"
    assert with_unknown["objections"] == with_unknown["price_checks"] == []
    assert with_unknown["rubric"]["score"] is None

    no_reason = _visit([
        _turn("t1", "customer", "Не буду подключаться."),
        _turn("t2", "seller", "Наверное, дорого."),
    ])
    assert no_reason["outcome"] == "refused"
    assert "refusal_reason" in no_reason["unknown_fields"]
    assert answer_question(no_reason, "Почему клиент отказался?")["insufficient_data"]


def test_whisper_json_keeps_timestamps_and_leaves_speaker_unknown(tmp_path):
    result = tmp_path / "speech.json"
    result.write_text(json.dumps({
        "model": {"multilingual": True},
        "transcription": [
            {"text": " Дом 100 стоит 650 рублей.  ", "offsets": {"from": 0, "to": 1240}},
            {"text": "[Музыка]", "offsets": {"from": 1250, "to": 1750}},
        ],
    }), encoding="utf-8")
    assert _transcript(result) == [{
        "turn_id": "t1", "role": "unknown", "text": "Дом 100 стоит 650 рублей.",
        "start_ms": 0, "end_ms": 1240,
    }]


def test_audio_without_model_reports_asr_unavailable(monkeypatch, tmp_path):
    monkeypatch.delenv("WHISPER_MODEL", raising=False)
    with pytest.raises(ASRUnavailable):
        transcribe_audio(tmp_path / "recording.webm")
