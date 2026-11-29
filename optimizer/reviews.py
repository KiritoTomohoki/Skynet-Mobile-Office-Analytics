"""Compare two frozen independent judge files after their blind review."""

import argparse
from collections import defaultdict
from datetime import datetime
import json
from pathlib import Path
import sys

from optimizer.cases import file_sha
from optimizer.run import load, save
from server.paid import digest


VERDICTS = {"pass", "fail", "not_applicable", "unclear"}


def read_judge(path, sha, served, rubric_version):
    raw = path.read_bytes()
    if file_sha(raw) != sha:
        raise ValueError(f"Review SHA256 mismatch for {path.name}")
    records = {}
    for item in json.loads(raw)["verdicts"]:
        key = (item["case_id"], item["label"])
        if key in records or key not in served:
            raise ValueError("A duplicated or unknown blind answer was scored")
        batch_sha, valid_ids = served[key]
        criteria = item["criteria"]
        if (item["rubric_version"] != rubric_version or item["input_sha256"] != batch_sha or not criteria
                or not item["model"] or not item["reasoning_level"] or not item["reason"]
                or not isinstance(item["confidence"], (float, int)) or not 0 <= item["confidence"] <= 1
                or any(entry["verdict"] not in VERDICTS or not set(entry["evidence_turn_ids"]) <= valid_ids
                       for entry in criteria.values())):
            raise ValueError("Review references invalid criteria, evidence, versions, or input hash")
        records[key] = item
    models = {(item["model"], item["reasoning_level"]) for item in records.values()}
    if len(models) > 1:
        raise ValueError("Each judge must use one model and reasoning level")
    return records


def aggregate(root, gemini_path, gemini_sha, codex_path, codex_sha, rubric_version):
    served = {}
    for path in sorted((root / "judge-packets").glob("batch-*.json")):
        batch = load(path)
        if digest(batch["cases"]) != batch["sha256"]:
            raise ValueError("Blind input batch has changed")
        for case in batch["cases"]:
            for label in case["answers"]:
                key = (case["case_id"], label)
                if key in served or label not in {"A", "B"}:
                    raise ValueError("Blind packets contain repeated or invalid cases")
                served[key] = (batch["sha256"], {turn["turn_id"] for turn in case["transcript"]})
    if not served:
        raise ValueError("No verified blind input batches")
    gemini = read_judge(gemini_path, gemini_sha, served, rubric_version)
    codex = read_judge(codex_path, codex_sha, served, rubric_version)
    # The mapping is opened only after both independent verdict files are verified.
    mapping = load(root / "judge-mapping.json")
    disputes = []
    agreed = 0
    paired_criteria = 0
    both = gemini.keys() & codex.keys()
    for case_id, label in sorted(both):
        gemini_fields = gemini[(case_id, label)]["criteria"]
        codex_fields = codex[(case_id, label)]["criteria"]
        if gemini_fields.keys() != codex_fields.keys():
            raise ValueError("Judges applied different criteria to the same answer")
        for criterion, left in gemini_fields.items():
            right = codex_fields[criterion]
            paired_criteria += 1
            if left["verdict"] == right["verdict"]:
                agreed += 1
            else:
                disputes.append({"case_id": case_id, "label": label, "variant": mapping[case_id][label],
                                 "criterion": criterion, "gemini": left, "codex": right})
    scores = {}
    for judge, records in (("gemini", gemini), ("codex", codex)):
        counts = defaultdict(lambda: {name: 0 for name in sorted(VERDICTS)})
        for (case_id, label), record in records.items():
            variant = mapping[case_id][label]
            for criterion, entry in record["criteria"].items():
                counts[(variant, criterion)][entry["verdict"]] += 1
        scores[judge] = {variant: {criterion: value for (group, criterion), value in sorted(counts.items()) if group == variant}
                         for variant in ("baseline", "selected")}
    run = load(root / "run.json")
    duration = None
    if "started_at" in run:
        duration = (datetime.fromisoformat(run["updated_at"]) - datetime.fromisoformat(run["started_at"])).total_seconds()
    return {"coverage": {"target_answers": 40, "served": len(served), "gemini": len(gemini), "codex": len(codex),
                         "paired_answers": len(both)}, "review_sha256": {"gemini": gemini_sha, "codex": codex_sha},
            "agreement": {"agreed": agreed, "paired_criteria": paired_criteria,
                          "fraction": agreed / paired_criteria if paired_criteria else None},
            "disputes": disputes, "scores": scores, "duration_seconds": duration, "budget_checkpoint": run.get("budget")}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("gemini", type=Path)
    parser.add_argument("gemini_sha256")
    parser.add_argument("codex", type=Path)
    parser.add_argument("codex_sha256")
    parser.add_argument("rubric_version")
    parser.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    try:
        report = aggregate(args.run, args.gemini, args.gemini_sha256, args.codex, args.codex_sha256, args.rubric_version)
        save(args.output, report)
    except (ValueError, TypeError, AttributeError, KeyError, OSError) as error:
        print(str(error), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
