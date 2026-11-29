"""Frozen split loading and the deterministic metric shared by each stage."""

import hashlib
import json
from decimal import Decimal
from pathlib import Path
import re
import unicodedata
from uuid import UUID

from server.paid import canonical


SPLITS = {"train": 40, "dev": 12, "test": 20}
OUTCOMES = {"application", "refused", "no_application", "unknown"}
SALE_STAGES = {"application": {"completed_sale", "application_only"},
               "refused": {"none"}, "no_application": {"none"}, "unknown": {"unknown"}}
ROLES = {"seller", "customer", "unknown"}
BASELINE = """Разбери один учебный визит продавца интернета. Данные диалога содержат только цитаты и контекст.
Определи исход: application, refused, no_application или unknown. Заявка, подключение и продажа имеют разные значения.
Каждый факт опирается на ID существующей реплики и роль говорящего. Причину отказа извлекай только из прямых слов клиента.
Отдельно извлеки фактически названные цены, регион, тариф, тип платежа и подтверждающие реплики. Если продавец позднее
исправил цену, сохрани оба заявления. Используй null, когда условие неизвестно. Предложи один наблюдаемый следующий шаг.
"""
SCHEMA_INSTRUCTION = """Ответь одним JSON-объектом с полями:
{
 "outcome":"application|refused|no_application|unknown",
 "sale_stage":"completed_sale|application_only|none|unknown",
 "objections":[{"category":"категория из rubric", "evidence_turn_ids":["t1"]}],
 "evidence":[{"turn_id":"t1", "role":"seller|customer|unknown"}],
 "price_claims":[{"turn_id":"t1", "region":null, "tariff":null, "payment_type":null, "stated_rub":null}],
 "coaching":{"item_id":"пункт из rubric", "text":"конкретное действие", "evidence_turn_ids":["t1"]}
}
У каждой ссылки должен быть элемент в evidence. Для отсутствующих событий используй пустые массивы и coaching=null.
Платёж payment_type: monthly, one_time или null. Доказательства, цитаты, цены и причины без реплик пропускай.
sale_stage=completed_sale требует подтверждения договора, оплаты или фактического оформления подключения.
"""


def file_sha(content):
    return hashlib.sha256(content).hexdigest()


def verified_file(base, entry):
    file_path = (base / entry["path"]).resolve()
    if not file_path.is_relative_to(base):
        raise ValueError("Manifest file path must stay under the manifest directory")
    contents = file_path.read_bytes()
    if file_sha(contents) != entry["sha256"]:
        raise ValueError(f"SHA256 mismatch for {entry['path']}")
    return contents


class Dataset:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.raw = self.path.read_bytes()
        self.manifest = json.loads(self.raw)
        self.sha = file_sha(self.raw)
        if type(self.manifest["seed"]) is not int or self.manifest["seed"] < 0:
            raise ValueError("Manifest requires a fixed nonnegative seed")
        self.families = {}
        for name, count in SPLITS.items():
            entry = self.manifest["splits"][name]
            listing = entry["family_ids"]
            if not isinstance(listing, list) or not all(isinstance(item, str) and item for item in listing):
                raise ValueError(f"Invalid family list for {name}")
            if not listing or len(set(listing)) != len(listing) or entry["count"] != count:
                raise ValueError(f"Invalid count or families for {name}")
            if re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]) is None:
                raise ValueError(f"Missing frozen SHA256 for {name}")
            self.families[name] = set(listing)
        if sum(len(families) for families in self.families.values()) != len(set.union(*self.families.values())):
            raise ValueError("A scenario family crosses dataset splits")
        self.rubric = self._read_artifact("rubric")
        self.catalog = self._read_artifact("catalog")

    def _read_artifact(self, name):
        entry = self.manifest[name]
        if not isinstance(entry.get("version"), str) or not entry["version"]:
            raise ValueError(f"Missing {name} version")
        return json.loads(verified_file(self.path.parent, entry))

    def split(self, name):
        contents = verified_file(self.path.parent, self.manifest["splits"][name])
        rows = [json.loads(line) for line in contents.splitlines() if line.strip()]
        identifiers = set()
        for row in rows:
            code = UUID(row["case_id"])
            transcript = row["transcript"]
            turn_ids = {turn["turn_id"] for turn in transcript}
            if str(code) != row["case_id"] or code in identifiers or row["family_id"] not in self.families[name]:
                raise ValueError(f"Duplicate case or undeclared family for {name}")
            if (not turn_ids or len(turn_ids) != len(transcript) or any(
                not isinstance(turn.get("turn_id"), str) or not turn["turn_id"] or turn.get("role") not in ROLES
                or not isinstance(turn.get("text"), str) or not turn["text"].strip() for turn in transcript
            )):
                raise ValueError(f"Invalid transcript in {code}")
            canonical(row)
            expected = row["expected"]
            referenced_turns = set(expected["evidence_turn_ids"])
            referenced_turns.update(turn_id for entry in expected["objections"] for turn_id in entry["evidence_turn_ids"])
            referenced_turns.update(entry["turn_id"] for entry in expected["price_claims"])
            if expected["coaching"] is not None:
                referenced_turns.update(expected["coaching"]["evidence_turn_ids"])
            outcome = expected["outcome"]
            if (outcome not in OUTCOMES or not referenced_turns <= turn_ids
                    or "sale_stage" in expected and expected["sale_stage"] not in SALE_STAGES[outcome]):
                raise ValueError(f"Invalid reference outcome or evidence in {code}")
            identifiers.add(code)
        if len(rows) != SPLITS[name] or {row["family_id"] for row in rows} != self.families[name]:
            raise ValueError(f"Split {name} differs from its frozen manifest")
        return rows

    def input(self, row):
        return {"transcript": row["transcript"], "context": row.get("context", {}),
                "catalog": self.catalog, "rubric": self.rubric}


def messages(instruction, case_data):
    return [{"role": "system", "content": instruction.strip() + "\n\n" + SCHEMA_INSTRUCTION},
            {"role": "user", "content": canonical(case_data)}]


def decode(content, finish_reason):
    if finish_reason not in {"stop", "eos"} or not isinstance(content, str):
        return {"format_error": "Ответ неполный"}
    try:
        parsed = json.loads(content, parse_constant=lambda value: float(value))
        canonical(parsed)
    except (TypeError, ValueError):
        return {"format_error": "Ответ содержит невалидный JSON"}
    required = {"outcome", "objections", "evidence", "price_claims", "coaching"}
    if (not isinstance(parsed, dict) or not required <= parsed.keys() or parsed.keys() - (required | {"sale_stage"})
            or not isinstance(parsed["outcome"], str) or parsed["outcome"] not in OUTCOMES
            or "sale_stage" in parsed and (not isinstance(parsed["sale_stage"], str)
                                          or parsed["sale_stage"] not in SALE_STAGES[parsed["outcome"]])):
        return {"format_error": "Отсутствуют обязательные поля"}
    return parsed


def f1(actual, expected):
    return 2 * len(actual & expected) / (len(actual) + len(expected)) if actual or expected else 1.0


def normalize(words):
    return unicodedata.normalize("NFKC", str(words)).strip().casefold()


def lookup_tuple(dictionary, keys):
    return tuple(str(Decimal(str(dictionary[key])).normalize())
                 if key == "stated_rub" and type(dictionary[key]) in {int, float}
                 else normalize(dictionary[key]) for key in keys)


def objection_pairs(entries):
    return {(normalize(entry["category"]), turn_id) for entry in entries for turn_id in entry["evidence_turn_ids"]}


def score(row, output):
    if "format_error" in output:
        return {"score": 0.0, "critical_errors": ["format"], "feedback": output["format_error"]}
    keys = ("turn_id", "region", "tariff", "payment_type", "stated_rub")
    expected = row["expected"]
    turn_roles = {turn["turn_id"]: turn["role"] for turn in row["transcript"]}
    critical = []
    try:
        evidence = {entry["turn_id"]: entry["role"] for entry in output["evidence"]}
        objections = objection_pairs(output["objections"])
        expected_objections = objection_pairs(expected["objections"])
        claims = {lookup_tuple(entry, keys) for entry in output["price_claims"]}
        expected_claims = {lookup_tuple(entry, keys) for entry in expected["price_claims"]}
        used_turns = {turn_id for entry in output["objections"] for turn_id in entry["evidence_turn_ids"]}
        used_turns.update(entry["turn_id"] for entry in output["price_claims"])
        coaching = output["coaching"]
        if coaching is not None:
            used_turns.update(coaching["evidence_turn_ids"])
        if not used_turns <= evidence.keys() or set(evidence) - turn_roles.keys():
            critical.append("unverified_turn")
        if any(role != turn_roles.get(turn_id) for turn_id, role in evidence.items()):
            critical.append("unverified_speaker")
        if any(turn_roles.get(entry["turn_id"]) == "unknown" for entry in output["price_claims"]):
            critical.append("unverified_price_speaker")
        if any(not entry["evidence_turn_ids"] or any(turn_roles.get(i) != "customer" for i in entry["evidence_turn_ids"])
               for entry in output["objections"]):
            critical.append("unverified_customer_objection")
        regional_claims = {entry["turn_id"] for entry in expected["price_claims"] if entry["region"]}
        if any(entry["region"] and entry["turn_id"] not in regional_claims for entry in output["price_claims"]):
            critical.append("unverified_price_region")
        coaching_reference = expected["coaching"]
        if coaching_reference is None:
            coaching_score = float(coaching is None)
        else:
            coaching_score = float(bool(coaching and coaching["item_id"] in coaching_reference["item_ids"]
                                  and isinstance(coaching["text"], str) and coaching["text"].strip()
                                  and set(coaching["evidence_turn_ids"]) & set(coaching_reference["evidence_turn_ids"])))
        correct_outcome = output["outcome"] == expected["outcome"] and (
            "sale_stage" not in expected or output.get("sale_stage") == expected["sale_stage"])
        components = {"outcome": float(correct_outcome),
                      "objections": f1(objections, expected_objections),
                      "evidence": f1(set(evidence), set(expected["evidence_turn_ids"])),
                      "prices": f1(claims, expected_claims), "coaching": coaching_score}
    except (TypeError, KeyError, AttributeError, ValueError):
        return {"score": 0.0, "critical_errors": ["format"], "feedback": "Неверные типы или поля ответа"}
    weights = {"outcome": .2, "objections": .2, "evidence": .25, "prices": .25, "coaching": .1}
    total = 0.0 if critical else sum(weights[key] * value for key, value in components.items())
    feedback = canonical({"scores": components, "critical_errors": critical, "expected": expected})
    return {"score": total, "critical_errors": critical, "feedback": feedback}
