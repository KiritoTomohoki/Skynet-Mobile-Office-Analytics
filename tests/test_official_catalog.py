from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

from server.analysis import _catalog, analyze_visit, answer_question

COUNTRY = "https://skynet.ru/internet-v-chastnyj-dom/tarif-internet-country/"
COUNTRY_PRO = "https://skynet.ru/internet-v-chastnyj-dom/tarif-internet-country-pro/"
PRIVATE_HOUSE = "https://skynet.ru/internet-v-chastnyj-dom/"
VYBORG = "https://skynet.ru/vyborg/"


def analyze(*lines, region="snt-leningrad", date="2026-11-29"):
    turns = [
        {"turn_id": f"t{index}", "role": "seller", "text": text}
        for index, text in enumerate(lines, 1)
    ]
    return analyze_visit({"visit_id": "visit", "region": region, "shift_date": date}, turns)


@pytest.mark.parametrize(
    "tariff,speed,days,upfront,monthly,source",
    [
        ("Кантри", 250, 30, 2800, 2800, COUNTRY),
        ("Кантри", 250, 90, 4800, 1600, COUNTRY),
        ("Кантри", 250, 180, 9000, 1500, COUNTRY),
        ("Кантри", 250, 365, 16800, 1400, COUNTRY),
        ("Кантри Pro", 600, 30, 3800, 3800, COUNTRY_PRO),
        ("Кантри Pro", 600, 90, 6300, 2100, COUNTRY_PRO),
        ("Кантри Pro", 600, 180, 12000, 2000, COUNTRY_PRO),
        ("Кантри Pro", 600, 365, 22800, 1900, COUNTRY_PRO),
    ],
)
def test_official_rates_follow_cited_terms(tariff, speed, days, upfront, monthly, source):
    assert _catalog("snt-leningrad")["tariffs"][tariff]["speed_mbps"] == speed
    result = analyze(f"{tariff} {speed} Мбит/с на {days} дней стоит {upfront} ₽.")
    check, = result["price_checks"]
    assert (check["status"], check["charge"], check["term_days"]) == ("confirmed", "subscription", days)
    assert check["source"] == source
    assert check["expected_rub"] == upfront
    assert check["catalog_version"] == "skynet-private-house-2026-11-29"
    assert check["viewed_on"] == "2026-11-29"
    assert "по адресу" in check["condition"]
    if days != 30:
        result = analyze(f"{tariff} при оплате на {days} дней в среднем {monthly} ₽ в месяц.")
        check, = result["price_checks"]
        assert (check["status"], check["charge"], check["expected_rub"]) == (
            "confirmed", "monthly_equivalent", monthly,
        )


def test_total_equivalent_and_installation_are_separate_with_unchanged_quote():
    quote = "Кантри Pro 600 Мбит/с на 90 дней стоит 6 300 ₽ одним платежом — в среднем 2 100 ₽ в месяц; подключение разово 1 000 ₽."
    result = analyze(quote)
    assert [(c["charge"], c["payment_type"], c["expected_rub"], c["source"]) for c in result["price_checks"]] == [
        ("subscription", "one_time", 6300, COUNTRY_PRO),
        ("monthly_equivalent", "monthly", 2100, COUNTRY_PRO),
        ("install", "one_time", 1000, PRIVATE_HOUSE),
    ]
    assert all(c["quote"] == quote and c["status"] == "confirmed" for c in result["price_checks"])
    answer = answer_question(result, "Сколько стоит подключение?")
    assert "1000 ₽" in answer["answer"] and "6300 ₽" not in answer["answer"]
    assert answer["evidence"] == [{"turn_id": "t1", "quote": quote}]


@pytest.mark.parametrize("qualifier,expected", [("на 30 дней", 3000), ("от 90 дней", 1000), ("на 90 и более дней", 1000)])
def test_connection_charge_follows_official_payment_choice(qualifier, expected):
    check, = analyze(f"Подключение разово {expected} ₽ при оплате {qualifier}.")["price_checks"]
    assert (check["status"], check["charge"], check["expected_rub"], check["source"]) == (
        "confirmed", "install", expected, PRIVATE_HOUSE,
    )


def test_monthly_equivalent_preserves_the_prepaid_term_for_pricing_and_followup():
    result = analyze(
        "Кантри Pro на 90 дней стоит 6 300 ₽ разово за срок, это 2 100 ₽ в пересчёте на 30 дней.",
        "Подключение при таком сроке стоит 1 000 ₽.",
    )
    assert [(c["status"], c["term_days"], c["charge"], c["expected_rub"]) for c in result["price_checks"]] == [
        ("confirmed", 90, "subscription", 6300),
        ("confirmed", 90, "monthly_equivalent", 2100),
        ("confirmed", 90, "install", 1000),
    ]


def test_vyborg_keeps_separate_connection_and_does_not_infer_subscription():
    price, install = analyze(
        "В Выборгском районе Ленинградской области Кантри Pro 600 Мбит/с на 90 дней стоит 6300 ₽.",
        "Подключение стоит 5000 ₽.",
        region="snt-vyborg",
    )["price_checks"]
    assert (price["status"], price["expected_rub"], price["source"]) == ("insufficient_data", None, VYBORG)
    assert (install["status"], install["expected_rub"]) == ("confirmed", 5000)
    assert "отдельные условия" in price["condition"]


@pytest.mark.parametrize(
    "text,region,date",
    [
        ("Кантри на 30 дней стоит 2800 ₽.", None, "2026-11-29"),
        ("Адрес пока не знаем. Кантри на 30 дней стоит 2800 ₽.", "snt-leningrad", "2026-11-29"),
        ("В Выборге Кантри на 30 дней стоит 2800 ₽.", "snt-leningrad", "2026-11-29"),
        ("Кантри на 30 дней стоит 2800 ₽.", "snt-leningrad", "2025-11-30"),
        ("Кантри на 30 дней стоит 2800 ₽.", "snt-leningrad", "2026-12-01"),
        ("Кантри на 60 дней стоит 2840 ₽.", "snt-leningrad", "2026-11-29"),
        ("Кантри 1600 на 30 дней стоит 1600 ₽.", "snt-leningrad", "2026-11-29"),
        ("Кантри Pro на 90 дней с оборудованием стоит 7000 ₽.", "snt-leningrad", "2026-11-29"),
        ("Подключение разово 1000 ₽ при оплате до 90 дней.", "snt-leningrad", "2026-11-29"),
    ],
)
def test_unknown_or_conflicting_conditions_do_not_create_errors(text, region, date):
    check, = analyze(text, region=region, date=date)["price_checks"]
    assert check["status"] == "insufficient_data"
    assert check["expected_rub"] is None
    assert "не подтверждены" in check["condition"]


def test_explicit_correction_does_not_collapse_different_terms():
    first = "Кантри стоит 4500 ₽ на 90 дней."
    second = "Поправлюсь: на 180 дней Кантри стоит 9000 ₽."
    third = "Поправлюсь: на 90 дней Кантри стоит 4800 ₽."
    checks = analyze(first, second, third)["price_checks"]
    assert [(c["status"], c["term_days"], c["quote"]) for c in checks] == [
        ("corrected", 90, first), ("confirmed", 180, second), ("confirmed", 90, third),
    ]


def test_scenario_analyses_match_openapi():
    basedir = Path(__file__).resolve().parents[1]
    openapi = yaml.safe_load((basedir / "contracts/openapi.yaml").read_text())
    schema = {"$ref": "#/components/schemas/PriceCheck", "components": openapi["components"]}
    validator = Draft202012Validator(schema)
    result = analyze("Кантри 250 Мбит/с на 30 дней стоит 2800 ₽, подключение разово 3000 ₽.")
    for check in result["price_checks"]:
        validator.validate(check)
