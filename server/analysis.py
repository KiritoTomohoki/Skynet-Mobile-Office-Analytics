"""Evidence-based baseline for the date-stamped SkyNet and legacy demo catalogs."""

import json
import re
from collections.abc import Iterator, Mapping
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

from .asr import has_transcribed_words

CATALOG_FILE = Path(__file__).with_name("catalog") / "demo-ru-v1.json"
SKYNET_CATALOG_FILE = CATALOG_FILE.with_name("skynet-private-house-2026-11-29.json")
SKYNET_REGIONS = {"snt-leningrad", "snt-vyborg"}
AMOUNT = re.compile(
    r"(?<![\w,.])(?P<number>\d{1,3}(?:[ \u00a0\u202f]\d{3}){1,2}|\d{1,9})"
    r"(?P<fraction>[,.]\d{1,2})?\s*(?P<thousands>тыс(?:яч[аиу]?)?\b\.?)?"
    r"(?(thousands)(?:\s*(?:₽|руб(?:л(?:ей|я|ь))?\b))?|(?:₽|руб(?:л(?:ей|я|ь))?\b))",
    re.IGNORECASE,
)
MONTHLY = re.compile(r"\b(?:(?:в|за|каждый)\s+месяц|месячн\w*|ежемесяч\w*|абонентск\w*|абонплат\w*)\b|₽/мес", re.I)
ONE_TIME = re.compile(r"\b(?:разов\w*|один раз|единовременн\w*|однократн\w*|за\s+(?:подключени\w*|монтаж))\b", re.I)
INSTALLATION_PRICE = re.compile(r"\b(?:подключение|монтаж)\b\s*(?:стоит|обойд[её]тся|[-—:]|\d)", re.I)
TARIFF = re.compile(r"\bдом\s*(?P<demo>\d{2,4})\b|\bкантри\b(?P<pro>\s+(?:pro|про)\b)?", re.I)
OTHER_COUNTRY_TARIFF = re.compile(r"^\s*[»\"]?\s*(?:1200|1450|1600|2024|[-–]\s*(?:bci|фартел|восток))\b", re.I)
TERM = re.compile(r"\b(?P<count>\d{1,4})(?:\s+и более)?\s*(?P<unit>день|дня|дней|суток|месяц(?:а|ев)?)\b", re.I)
MONTH_BY_MONTH = re.compile(r"\b(?:помесячно|месячн\w+ (?:тариф|оплат\w*)|оплат\w* на месяц)\b", re.I)
MONTHLY_EQUIVALENT = re.compile(r"\b(?:в среднем|эквивалент\w*|в пересч[её]те)\b", re.I)
EQUIVALENT_PERIOD = re.compile(r"\b(?:в пересч[её]те|в среднем|из расч[её]та)\s+(?:на|за)\s+30\s+(?:дней|дня|суток)\b", re.I)
CONNECTION_CHARGE = re.compile(r"\b(?:подключени\w*|монтаж\w*)\b", re.I)
TERM_MINIMUM = re.compile(r"\bот\s+\d{1,4}\s+(?:день|дня|дней|суток|месяц(?:а|ев)?)\b", re.I)
CLAUSE_BREAK = re.compile(r"\s+и\s+(?!более\b)|,(?!\d)|(?<!\d),|\s+[—–]\s+(?=(?:в среднем|эквивалент|в пересч[её]те)\b)", re.I)
CORRECTION = re.compile(r"\b(?:поправлюсь|исправлюсь|оговорился|оговорилась|точнее|ошибся|ошиблась)\b|\bне\s+\d", re.I)
CONDITIONAL_PRICE = re.compile(r"\b(?:скидк\w*|акци\w*|первые \d+ месяц\w*|до конца \w+|примерно|около|возможно)\b|\b(?:от|до)\s+\d", re.I)
QUESTION = re.compile(r"\?|\b(?:сколько|какая|какой|когда|что входит|как подключ|какое)\b", re.I)
NEED = re.compile(r"\b(?:для чего|для каких задач|что важно|что нужно|как пользуетесь|сколько (?:устройств|человек)|какая скорость нужна)\b", re.I)
STATED_NEED = re.compile(r"\b(?:нуж\w*|хоч\w*|важн\w*|для работы|для учебы|для учёбы)\b", re.I)
SUITABLE = re.compile(r"\b(?:для [\w -]{1,60} подойд[её]т|для ваших задач|вам (?:подойд[её]т|хватит|подходит)|значит,? вам нужен|рекомендую вам)\b", re.I)
EQUIPMENT = re.compile(r"\b(?:роутер|маршрутизатор|терминал|оборудовани)\w*", re.I)
EQUIPMENT_TERMS = re.compile(r"\b(?:входит|включен\w*|включён\w*|аренд\w*|выкуп\w*|стоит|привез[её]м|свой|своим)\b", re.I)
NEXT_STEP = re.compile(
    r"\b(?:могу|можем|предлагаю|давайте|готов)\b.*\b(?:оформ|остав|пров|подключ|позвон|подбер|запиш)\w*|"
    r"\b(?:оформлю заявку|позвоню|проверю адрес)\b",
    re.I,
)
REFUSAL = re.compile(
    r"\b(?:отказыва\w*|не (?:буду|будем|хочу|хотим)\s+"
    r"(?:подключ\w*|(?:оформлять|оставлять)\s+заявку)|заявку не (?:остав\w*|оформ\w*)|"
    r"подключение не (?:надо|нужно))\b",
    re.I,
)
APPLICATION = re.compile(
    r"\b(?:оформите|оформляйте|запишите|примите|давайте оформим|оставляю|оставили|оставил[аи]?|"
    r"подал[аи]?|отправил[аи]?)\s+(?:мне\s+)?заявку\b|"
    r"\b(?:заявку|заявка)\s+(?:оформил[аи]?|подана|отправлена)\b",
    re.I,
)
NO_APPLICATION = re.compile(r"\b(?:я подумаю|мы подумаем|пока подумаю|обсудим дома|решим позже|вернемся позже|вернёмся позже)\b", re.I)
OBJECTION = re.compile(r"(?<!не )\b(?:дорого|дороговато|слишком дорог\w*|дешевле|не устраивает|сомневаюсь|боюсь|(?:выше|нет|не хватает) бюджета|нет возможности|плохой опыт)\b", re.I)
REFUSAL_REASON = re.compile(r"(?<!не )\b(?:потому что|из-за|так как|дорого|не по бюджету)\b", re.I)
NEGATIVE_ANSWER = re.compile(r"\b(?:не знаю|не могу сказать|не скажу|без понятия)\b", re.I)
WEAK_CONTEXT = re.compile(
    r"\b(?:неразборчиво|не слышно|регион неизвестен|в другом районе|адреса? (?:пока )?(?:неизвестен|не знаем|не знаю))\b", re.I
)


@lru_cache(maxsize=2)
def _read_catalog(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _catalog(region: str | None = None) -> dict:
    return _read_catalog(SKYNET_CATALOG_FILE if region in SKYNET_REGIONS else CATALOG_FILE)


def _region_mentions(text: str) -> set[str]:
    regular_text = text.casefold()
    aliases = {**_catalog()["region_aliases"], **_catalog("snt-leningrad")["region_aliases"]}
    mentions = {
        region
        for region, names in aliases.items()
        if any(re.search(rf"(?<!\w){re.escape(alias.casefold())}(?!\w)", regular_text) for alias in [region, *names])
    }
    if "snt-vyborg" in mentions:
        mentions.discard("snt-leningrad")
    return mentions


def _tariff_names(text: str) -> set[str]:
    names = set()
    for match in TARIFF.finditer(text):
        if number := match["demo"]:
            names.add(f"Дом {number}")
        elif (not OTHER_COUNTRY_TARIFF.search(text[match.end():])
              and not re.search(r"\bпромо\s*$", text[:match.start()], re.I)):
            names.add("Кантри Pro" if match["pro"] else "Кантри")
    return names


def _payment_terms(text: str) -> set[int]:
    text = EQUIVALENT_PERIOD.sub("", text)
    days = set()
    for match in TERM.finditer(text):
        count = int(match["count"])
        if count:
            months = match["unit"].casefold().startswith("месяц")
            days.add({12: 365}.get(count, count * 30) if months else count)
    if MONTH_BY_MONTH.search(text):
        days.add(30)
    return days


def _payment_type(text: str) -> str | None:
    monthly, one_time = MONTHLY.search(text), ONE_TIME.search(text)
    if monthly and not one_time:
        return "monthly"
    if one_time and not monthly:
        return "one_time"
    return None


def _amount(match: re.Match) -> float:
    number = "".join(match["number"].split())
    fraction = (match["fraction"] or "").replace(",", ".")
    multiplier = 1000 if match["thousands"] else 1
    return float(Decimal(number + fraction) * multiplier)


def _price_check(
    catalog: dict, visit: Mapping, turn: dict, tariff: str | None,
    region: str | None, payment: str | None, stated: float, conditional: bool,
) -> dict:
    checked_date = visit["shift_date"]
    rules = [
        rule for rule in catalog["rules"]
        if rule["region"] == region and rule["tariff"] == tariff
        and rule["valid_from"] <= checked_date <= rule["valid_through"]
    ]
    rule = rules[0] if len(rules) == 1 and payment and not conditional else None
    expected = rule[payment] if rule else None
    status = "insufficient_data"
    if expected is not None:
        status = "confirmed" if expected == stated else "mismatch"
    return {
        "status": status,
        "turn_id": turn["turn_id"],
        "quote": turn["text"],
        "region": region,
        "tariff": tariff,
        "payment_type": payment,
        "stated_rub": stated,
        "expected_rub": expected,
        "source": catalog["source"] if rule else None,
        "catalog_version": catalog["version"] if rule else None,
        "viewed_on": catalog["viewed_on"] if rule else None,
    }


class PriceClaim(NamedTuple):
    tariff: str | None
    payment: str | None
    stated: float
    conditional: bool
    term_days: int | None
    charge: str | None


def _official_price_check(visit, turn, region, claim: PriceClaim):
    catalog = _catalog("snt-leningrad")
    tariff = catalog["tariffs"].get(claim.tariff)
    connection = claim.charge == "install"
    source = catalog["source"] if connection or not tariff else tariff["source"]
    condition = "Техническую возможность и условия подключения по адресу нужно проверить отдельно."
    expected = None
    if (not claim.conditional and region in SKYNET_REGIONS
            and catalog["effective_from"] <= visit["shift_date"] <= catalog["viewed_on"]):
        if region == "snt-vyborg":
            condition = "Для частного сектора Выборгского района действуют отдельные условия. " + condition
            if connection:
                expected = catalog["connection_rub"]["vyborg"]
            else:
                source = catalog["sources"]["vyborg"]
        elif connection:
            condition = "Для частного сектора вне Выборгского района. " + condition
            if claim.term_days == 30:
                expected = catalog["connection_rub"]["monthly"]
            elif claim.term_days is not None and claim.term_days >= 90:
                expected = catalog["connection_rub"]["prepaid_90_days_or_longer"]
        elif tariff and (term := tariff["terms"].get(str(claim.term_days))) and claim.charge in {"subscription", "monthly_equivalent"}:
            condition = "Для частного сектора вне Выборгского района. " + condition
            expected = term["per_30_days_rub" if claim.charge == "monthly_equivalent" else "upfront_rub"]
    if expected is None:
        condition = "Условия этого визита не подтверждены. " + condition
    return {
        "status": "insufficient_data" if expected is None else "confirmed" if expected == claim.stated else "mismatch",
        "turn_id": turn["turn_id"], "quote": turn["text"], "region": region,
        "tariff": claim.tariff, "payment_type": claim.payment, "stated_rub": claim.stated,
        "expected_rub": expected, "source": source, "catalog_version": catalog["version"],
        "viewed_on": catalog["viewed_on"], "term_days": claim.term_days,
        "charge": claim.charge, "condition": condition,
    }


def _price_claims(text: str, tariff: str | None, term_days: int | None, official_region: bool) -> Iterator[PriceClaim]:
    sentences = re.split(r"([.!?;\n])(?!\d)", text)
    for index in range(0, len(sentences), 2):
        sentence = sentences[index]
        if sentences[index + 1:index + 2] == ["?"]:
            continue
        for clause in CLAUSE_BREAK.split(sentence):
            if names := _tariff_names(clause):
                chosen = names.pop() if len(names) == 1 else None
                if tariff != chosen:
                    term_days = None
                tariff = chosen
            elif re.search(r"\bкантри\b", clause, re.I):
                tariff, term_days = None, None
            if terms := _payment_terms(clause):
                term_days = terms.pop() if len(terms) == 1 else None
            amounts = list(AMOUNT.finditer(clause))
            if len(amounts) != 1:
                continue
            match = amounts[0]
            if re.search(r"\bне\s*$", clause[:match.start()], re.I):
                continue
            payment = _payment_type(clause)
            if payment is None and INSTALLATION_PRICE.search(clause) and not MONTHLY.search(clause):
                payment = "one_time"
            charge = None
            is_official = tariff in _catalog("snt-leningrad")["tariffs"] or (official_region and not tariff)
            if is_official:
                if EQUIPMENT.search(clause):
                    charge = "equipment"
                elif CONNECTION_CHARGE.search(clause) and payment != "monthly":
                    charge, payment = "install", "one_time"
                elif payment == "monthly" or MONTHLY_EQUIVALENT.search(clause):
                    charge = "subscription" if term_days in (None, 30) and not MONTHLY_EQUIVALENT.search(clause) else "monthly_equivalent"
                    payment = "monthly"
                elif term_days is not None or payment == "one_time":
                    charge = "subscription"
                    payment = "monthly" if term_days == 30 else "one_time"
            conditional = bool(CONDITIONAL_PRICE.search(TERM_MINIMUM.sub("", sentence) if charge == "install" else sentence))
            yield PriceClaim(tariff, payment, _amount(match), conditional, term_days, charge)


def _price_checks(visit: Mapping, turns: list[dict]) -> list[dict]:
    catalog = _catalog()
    visit_region = region = visit.get("region")
    tariff_context = None
    term_context = None
    checks = []
    unsettled = {}

    for turn in turns:
        if turn["role"] == "unknown":
            continue
        text = turn["text"]
        mentions = _region_mentions(text)
        is_correction = bool(CORRECTION.search(text))
        if WEAK_CONTEXT.search(text) or (mentions and mentions != {visit_region}):
            region = None
        elif is_correction and mentions == {visit_region}:
            region = visit_region
        if turn["role"] == "seller":
            for claim in _price_claims(text, tariff_context, term_context, visit_region in SKYNET_REGIONS):
                official = claim.tariff in _catalog("snt-leningrad")["tariffs"] or (visit_region in SKYNET_REGIONS and not claim.tariff)
                if is_correction and checks and (claim.payment is None or (official and claim.charge is None)):
                    previous = checks[-1]
                    if previous["tariff"] == claim.tariff and previous["region"] == region:
                        claim = claim._replace(payment=previous["payment_type"], term_days=previous.get("term_days"), charge=previous.get("charge"))
                if official:
                    check = _official_price_check(visit, turn, region, claim)
                else:
                    check = _price_check(catalog, visit, turn, claim.tariff, region, claim.payment, claim.stated, claim.conditional)
                key = region, claim.tariff, claim.payment, check.get("term_days"), check.get("charge")
                if check["status"] == "confirmed" and is_correction:
                    for old in unsettled.pop(key, []):
                        old["status"] = "corrected"
                elif check["status"] == "mismatch":
                    unsettled.setdefault(key, []).append(check)
                checks.append(check)
        if names := _tariff_names(text):
            chosen = names.pop() if len(names) == 1 else None
            if tariff_context != chosen:
                term_context = None
            tariff_context = chosen
        elif re.search(r"\bкантри\b", text, re.I):
            tariff_context, term_context = None, None
        if terms := _payment_terms(text):
            term_context = terms.pop() if len(terms) == 1 else None
    return checks


def _outcome(turns: list[dict]) -> tuple[str, dict | None]:
    for turn in reversed(turns):
        if turn["role"] != "customer":
            continue
        text = turn["text"]
        matches = [
            (m.start(), category)
            for category, pattern in [
                ("refused", REFUSAL), ("application", APPLICATION), ("no_application", NO_APPLICATION)
            ]
            for m in pattern.finditer(text)
            if category != "application" or not re.search(r"\bне\s*$", text[:m.start()], re.I)
        ]
        if matches:
            return max(matches)[1], turn
    return "unknown", None


def _signal(turns: list[dict], pattern: re.Pattern) -> dict | None:
    return next((turn for turn in turns if pattern.search(turn["text"])), None)


def _rubric_item(item_id: str, label: str, turns: list[dict], status: str | None = None) -> dict:
    return {
        "id": item_id,
        "label": label,
        "status": status or ("met" if turns else "unknown"),
        "evidence_turn_ids": list(dict.fromkeys(turn["turn_id"] for turn in turns)),
    }


def _question_item(turns: list[dict]) -> dict:
    label = "Ответил на заданный вопрос"
    questions = [(index, turn) for index, turn in enumerate(turns) if turn["role"] == "customer" and QUESTION.search(turn["text"])]
    if not questions:
        status = "not_applicable" if all(turn["role"] != "unknown" for turn in turns) and any(
            turn["role"] == "customer" for turn in turns
        ) else "unknown"
        return _rubric_item("answered", label, [], status)

    complete = []
    unresolved = []
    for index, question in questions:
        reply = turns[index + 1] if index + 1 < len(turns) else None
        if reply is None or reply["role"] != "seller":
            unresolved.append(question)
            continue
        if NEGATIVE_ANSWER.search(reply["text"]):
            return _rubric_item("answered", label, [question, reply], "unmet")
        topic = question["text"].casefold()
        answer = reply["text"]
        price_answer = re.search(r"\b(?:стоит|стоимость|плата|цену|цена)\b", topic) and AMOUNT.search(answer)
        speed_answer = "скорост" in topic and re.search(r"\d+\s*(?:мбит|мегабит)", answer, re.I)
        equipment_answer = EQUIPMENT.search(topic) and EQUIPMENT.search(answer)
        if (price_answer or speed_answer or equipment_answer) and "?" not in answer:
            complete.extend([question, reply])
            continue
        unresolved.append(question)
    if unresolved:
        return _rubric_item("answered", label, unresolved, "unknown")
    return _rubric_item("answered", label, complete)


def _need_and_offer(turns: list[dict]) -> tuple[list[dict], list[dict]]:
    need_evidence = []
    fit_evidence = []
    previous = None
    last_need = None
    for turn in turns:
        text = turn["text"]
        if turn["role"] == "customer" and STATED_NEED.search(text):
            last_need = turn
            if not need_evidence and previous and previous["role"] == "seller" and NEED.search(previous["text"]):
                need_evidence = [previous, turn]
        if turn["role"] == "seller" and last_need and not fit_evidence and SUITABLE.search(text) and _tariff_names(text):
            need_words = {word[:6] for word in re.findall(r"\b[а-яё]{6,}\b", last_need["text"].casefold())}
            offer_words = {word[:6] for word in re.findall(r"\b[а-яё]{6,}\b", text.casefold())}
            if need_words & offer_words:
                fit_evidence = [last_need, turn]
        previous = turn
    return need_evidence, fit_evidence


def _remark(text: str, turn: dict) -> dict:
    return {"text": text, "turn_id": turn["turn_id"], "quote": turn["text"]}


def analyze_visit(visit: Mapping, transcript: list[dict]) -> dict:
    """Return an analysis whose claims trace to turns in this visit."""
    readable = [turn for turn in transcript if has_transcribed_words(turn["text"])]
    sellers = [turn for turn in readable if turn["role"] == "seller"]
    customers = [turn for turn in readable if turn["role"] == "customer"]
    by_id = {turn["turn_id"]: turn for turn in transcript}
    checks = _price_checks(visit, readable)
    outcome, outcome_turn = _outcome(readable)
    objections = [
        {"text": turn["text"], "evidence_turn_ids": [turn["turn_id"]]}
        for turn in customers if OBJECTION.search(turn["text"])
    ]
    need_evidence, fit_evidence = _need_and_offer(readable)
    equipment = next((turn for turn in sellers if EQUIPMENT.search(turn["text"]) and EQUIPMENT_TERMS.search(turn["text"])), None)
    next_step = _signal(sellers, NEXT_STEP)
    mismatch = next((check for check in checks if check["status"] == "mismatch"), None)
    confirmed = next((check for check in checks if check["status"] == "confirmed"), None)
    price_label = "Разъяснил стоимость и оборудование"
    if mismatch:
        price_item = _rubric_item("pricing", price_label, [by_id[mismatch["turn_id"]]], "unmet")
    else:
        confirmed_prices = [check for check in checks if check["status"] == "confirmed"]
        price_evidence = [by_id[check["turn_id"]] for check in confirmed_prices]
        if equipment:
            price_evidence.append(equipment)
        explained = bool(confirmed and equipment)
        price_item = _rubric_item("pricing", price_label, price_evidence, "met" if explained else "unknown")
    items = [
        _rubric_item("needs", "Выявил потребность", need_evidence),
        _rubric_item("fit", "Предложил подходящую услугу", fit_evidence),
        price_item,
        _question_item(readable),
        _rubric_item("next_step", "Предложил следующий шаг", [next_step] if next_step else []),
    ]
    completed = sum(item["status"] == "met" for item in items)
    observed = sum(item["status"] in {"met", "unmet"} for item in items)

    strengths = []
    for turn, text in [
        (need_evidence[0] if need_evidence else None, "Продавец уточнил потребность клиента."),
        (fit_evidence[-1] if fit_evidence else None, "Продавец связал предложение с потребностью клиента."),
        (next_step, "Продавец предложил конкретный следующий шаг."),
    ]:
        if turn is not None:
            strengths.append(_remark(text, turn))
            break

    coaching = None
    question = items[3]
    if mismatch:
        advice = (f"Сверьте названную сумму с официальным каталогом SkyNet. По этому условию указано {mismatch['expected_rub']:g} ₽."
                  if mismatch.get("charge") else
                  f"Сверьте названную сумму с прайсом. Для этой позиции указано {mismatch['expected_rub']:g} ₽.")
        coaching = _remark(
            advice,
            by_id[mismatch["turn_id"]],
        )
    elif question["status"] in {"unknown", "unmet"} and question["evidence_turn_ids"]:
        coaching = _remark("Уточните ответ на вопрос клиента и назовите проверенное условие.", by_id[question["evidence_turn_ids"][0]])
    elif corrected := next((check for check in checks if check["status"] == "corrected"), None):
        coaching = _remark("Перед озвучиванием суммы проверьте тариф и тип платежа.", by_id[corrected["turn_id"]])
    elif confirmed and not equipment:
        coaching = _remark("Уточните, входит ли оборудование в условия подключения.", by_id[confirmed["turn_id"]])
    elif need_evidence and not next_step:
        coaching = _remark("После обсуждения потребности предложите согласовать следующий шаг.", need_evidence[0])

    unknown_fields = []
    if outcome == "unknown":
        unknown_fields.append("outcome")
    if outcome == "refused" and not REFUSAL_REASON.search(outcome_turn["text"]):
        unknown_fields.append("refusal_reason")
    if any(turn["role"] == "unknown" for turn in transcript) or not readable:
        unknown_fields.append("transcript.role")
    if not visit.get("region"):
        unknown_fields.append("region")
    if any(check["status"] == "insufficient_data" for check in checks):
        unknown_fields.append("price_checks")
    if checks and not equipment:
        unknown_fields.append("equipment")
    if not observed:
        unknown_fields.append("rubric.score")

    evidence = {check["turn_id"] for check in checks}
    evidence.update(turn_id for item in items for turn_id in item["evidence_turn_ids"])
    evidence.update(turn_id for objection in objections for turn_id in objection["evidence_turn_ids"])
    if outcome_turn:
        evidence.add(outcome_turn["turn_id"])
    if coaching:
        evidence.add(coaching["turn_id"])
    return {
        "visit_id": visit["visit_id"],
        "status": "ready",
        "source": "local_baseline",
        "transcript": transcript,
        "outcome": outcome,
        "objections": objections,
        "evidence_turn_ids": [turn["turn_id"] for turn in transcript if turn["turn_id"] in evidence],
        "price_checks": checks,
        "strengths": strengths,
        "coaching": coaching,
        "rubric": {
            "score": round(completed / observed, 4) if observed else None,
            "completed": completed,
            "observed": observed,
            "items": items,
        },
        "unknown_fields": unknown_fields,
    }


QUESTION_OUTCOME = re.compile(r"\b(?:отказ\w*|заявк\w*|исход\w*|согласил\w*|отложил\w*|закончил\w*|завершил\w*)\b", re.I)
QUESTION_SEASON = re.compile(r"\b(?:сезон\w*|зим\w*|замороз\w*|приостанов\w*|консервац\w*)\b", re.I)
QUESTION_NEXT = re.compile(r"следующ\w+\s+шаг\w*|что дальше|что предложил\w* (?:сделать|дальше)|что делать после", re.I)
QUESTION_FOLLOW_THROUGH = re.compile(
    r"\b(?:заявк\w*|запрос\w*) на проверку технической возможности\b|"
    r"\b(?:с вами свяж\w*|свяж\w* с вами|ожидайте звонка|оставим контакт)\b|"
    r"\bпроверим (?:ваш(?:у)? )?(?:адрес\w*|участ\w*|техническую возможность)\b", re.I,
)
QUESTION_ERROR = re.compile(r"\b(?:неверн\w*|ошиб\w*|расхожд\w*|неправильн\w*|неточн\w*|исправ\w*)\b", re.I)
QUESTION_OUTSIDE = re.compile(
    r"\b(?:друг\w*|предыдущ\w*|остальн\w*|соседн\w*|прошл\w*)\s+"
    r"(?:визит\w*|консультац\w*|разговор\w*|продавц\w*|продавец\w*|клиент\w*)\b"
    r"|\b(?:по всем визитам|за всю смену|на других точках)\b", re.I
)
QUESTION_IDENTIFIER = re.compile(r"\b(?:серийн\w*|заводск\w*|imei|mac[- ]адрес\w*|артикул\w*)\b", re.I)
QUESTION_MODEL = re.compile(r"\bмодел\w*\b", re.I)
EQUIPMENT_PRICE = re.compile(
    rf"(?:{EQUIPMENT.pattern}\s+(?:стоит|обойд[её]тся|по|за|[-—:])|"
    rf"\b(?:стоимость|цена|аренда|выкуп)\s+{EQUIPMENT.pattern}\s*[-—:]?)\s+{AMOUNT.pattern}",
    re.I,
)
NO_VISIT_ANSWER = "В этом визите недостаточно данных для ответа."


def _price_check_key(check):
    return tuple(check.get(field) for field in ("region", "tariff", "payment_type", "charge", "term_days"))


def _summarize_prices(analysis, query, answer):
    installation = bool(CONNECTION_CHARGE.search(query))
    total = bool(re.search(r"\b(?:всего|итого|общ\w+ сумм\w*)\b", query))
    plan = bool(re.search(r"\bтариф\w*\b", query))
    payment = _payment_type(query)
    if installation and not total and payment is None:
        payment = "one_time"
    tariffs = _tariff_names(query)
    regions = _region_mentions(query)
    terms = _payment_terms(query)
    if re.search(r"\b(?:за|на)\s+год\b", query):
        terms.add(365)
    if re.search(r"\bполгода\b", query):
        terms.add(180)
    if re.search(r"\bквартал\w*\b", query):
        terms.add(90)
    if not tariffs and (TARIFF.search(query) or re.search(r'тариф\w*\s*[«"]', query)):
        return answer(NO_VISIT_ANSWER, [])

    checks = [
        check for check in analysis["price_checks"]
        if (not payment or check["payment_type"] == payment)
        and (not tariffs or check["tariff"] in tariffs)
        and (not regions or check["region"] in regions)
        and (not terms or check.get("term_days") in terms)
        and (not installation or total or check.get("charge") in {None, "install"})
        and (installation or not (tariffs or plan or terms) or check.get("charge") not in {"install", "equipment"})
    ]
    checked = [check for check in checks if check["status"] != "insufficient_data"]
    if not checked:
        return answer("Цена для этих условий в данном визите не подтверждена.", checks, insufficient=True)

    if QUESTION_ERROR.search(query):
        findings = [check for check in checked if check["status"] in {"mismatch", "corrected"}]
        if not findings:
            if len(checked) != len(checks):
                return answer("Часть названных сумм не удалось проверить по каталогу.", checks, insufficient=True)
            return answer("Расхождений по проверенным суммам не обнаружено.", checked)
        checked = findings
    else:
        checked = [check for check in checked if check["status"] != "corrected"]

    summaries, evidence = [], []
    for check in checked:
        charge = check.get("charge")
        label = {"install": "Подключение", "monthly_equivalent": "Эквивалент за 30 дней",
                 "subscription": "Платёж за тариф", "equipment": "Оборудование"}.get(charge)
        if label is None:
            label = "Ежемесячный платёж" if check["payment_type"] == "monthly" else "Разовый платёж"
        name = f" «{check['tariff']}»" if check.get("tariff") else ""
        term = f" при сроке {check['term_days']} дней" if check.get("term_days") else ""
        basis = " по опубликованным условиям SkyNet" if charge else " по прайсу"
        summary = f"{label}{name}{term}{basis} составляет {check['expected_rub']:g} ₽."
        if check.get("condition"):
            summary += f" {check['condition']}"
        evidence.append(check)
        if check["status"] in {"mismatch", "corrected"}:
            summary += f" В реплике продавец назвал {check['stated_rub']:g} ₽."
        if check["status"] == "corrected":
            later = next((item for item in checks[checks.index(check) + 1:]
                          if item["status"] == "confirmed" and _price_check_key(item) == _price_check_key(check)), None)
            if later:
                summary += " Продавец исправил цену позже в этом визите."
                evidence.append(later)
        if summary not in summaries:
            summaries.append(summary)
    if total and evidence:
        summaries.append("Полная сумма зависит от набора услуг и условий подключения по адресу.")
    return answer(" ".join(summaries), evidence)


def answer_question(analysis: Mapping, question: str) -> dict:
    """Answer only from citably observed facts in the selected visit."""
    query = question.casefold()
    turns = analysis["transcript"]
    by_id = {turn["turn_id"]: turn for turn in turns}
    sellers = [turn for turn in turns if turn["role"] == "seller"]
    customers = [turn for turn in turns if turn["role"] == "customer"]

    def answer(text, refs, *, insufficient=False):
        evidence = [{"turn_id": turn_id, "quote": by_id[turn_id]["text"]}
                    for turn_id in dict.fromkeys(ref["turn_id"] for ref in refs) if turn_id in by_id]
        if not evidence:
            return {"answer": NO_VISIT_ANSWER, "evidence": [], "insufficient_data": True}
        return {"answer": text, "evidence": evidence, "insufficient_data": insufficient}

    if QUESTION_OUTSIDE.search(query) or QUESTION_IDENTIFIER.search(query):
        return answer(NO_VISIT_ANSWER, [])
    if QUESTION_NEXT.search(query):
        next_step = _signal(reversed(sellers), QUESTION_FOLLOW_THROUGH) or _signal(reversed(sellers), NEXT_STEP)
        return answer("Продавец описал следующий шаг в этой реплике.", [next_step] if next_step else [])
    if re.search(r"\b(?:рекомендац\w*|улучш\w*|совет\w*)\b", query):
        remark = analysis["coaching"]
        return answer(remark["text"], [remark]) if remark else answer(NO_VISIT_ANSWER, [])
    if re.search(r"\b(?:хорошо|сильн\w*|удалос\w*)\b", query):
        strengths = analysis["strengths"]
        return answer(strengths[0]["text"], strengths[:1]) if strengths else answer(NO_VISIT_ANSWER, [])
    if re.search(r"\b(?:возраж\w*|сомнен\w*)\b", query):
        ids = {turn_id for item in analysis["objections"] for turn_id in item["evidence_turn_ids"]}
        return answer("В этих репликах клиент высказал возражения или сомнения.",
                      [turn for turn in customers if turn["turn_id"] in ids])
    if QUESTION_OUTCOME.search(query):
        outcome, turn = _outcome(turns)
        if not turn:
            return answer(NO_VISIT_ANSWER, [])
        if re.search(r"\b(?:почему|причин\w*|из-за чего)\b", query):
            if outcome == "refused" and REFUSAL_REASON.search(turn["text"]):
                return answer("Клиент назвал причину отказа в этой реплике.", [turn])
            if outcome == "no_application" and REFUSAL_REASON.search(turn["text"]):
                return answer("Клиент объяснил, почему отложил решение, в этой реплике.", [turn])
            return answer("Причина решения клиента в этой реплике не установлена.", [turn], insufficient=True)
        messages = {
            "application": "Клиент явно согласился на оформление заявки.",
            "refused": "Клиент явно отказался от подключения или заявки.",
            "no_application": "Клиент сообщил, что отложил решение.",
        }
        return answer(messages[outcome], [turn])
    if QUESTION_SEASON.search(query):
        refs = [turn for turn in turns if turn["role"] != "unknown" and QUESTION_SEASON.search(turn["text"])]
        return answer("Сезонные условия требуют проверки по адресу. В визите об этом говорили в этих репликах.",
                      refs, insufficient=True)
    if EQUIPMENT.search(query):
        relevant = [turn for turn in sellers if EQUIPMENT.search(turn["text"]) and "?" not in turn["text"]]
        if QUESTION_MODEL.search(query):
            return answer(NO_VISIT_ANSWER, [])
        if re.search(r"\b(?:цен\w*|стоимост\w*|стоит|сколько|плат\w*)\b", query):
            priced = [turn for turn in relevant if EQUIPMENT_PRICE.search(turn["text"])]
            return answer("Продавец назвал стоимость оборудования в этой реплике.", priced)
        relevant = [turn for turn in relevant if EQUIPMENT_PRICE.search(turn["text"]) or re.search(
            r"\b(?:входит|включ[её]н\w*|аренд\w*|выкуп\w*|привез[её]м|свой|своим|провер\w*|подойд\w*|"
            r"подходит|нуж\w*|использ\w*)\b", turn["text"], re.I)]
        return answer("В этих репликах продавец обсудил условия использования оборудования.", relevant)
    if re.search(r"\b(?:цен\w*|стоимост\w*|стои[лт]\w*|плат\w*|оплат\w*|тариф\w*|предоплат\w*)\b", query) or (
        "сколько" in query and (CONNECTION_CHARGE.search(query) or TARIFF.search(query))
    ):
        return _summarize_prices(analysis, query, answer)
    if re.search(r"\b(?:потребност\w*|что (?:нужно|хотел\w*) клиент\w*)\b", query):
        return answer("Клиент описал потребность в этих репликах.",
                      [turn for turn in customers if STATED_NEED.search(turn["text"])])
    if re.search(r"\b(?:оценк\w*|балл\w*|чек-лист\w*)\b", query):
        rubric = analysis["rubric"]
        if rubric["observed"]:
            ids = {turn_id for item in rubric["items"] if item["status"] in {"met", "unmet"}
                   for turn_id in item["evidence_turn_ids"]}
            return answer(f"Продавец выполнил {rubric['completed']} из {rubric['observed']} наблюдаемых пунктов.",
                          [turn for turn in turns if turn["turn_id"] in ids])
    return answer(NO_VISIT_ANSWER, [])
