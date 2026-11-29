"""Execute or resume one stage of the visit-prompt experiment."""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import hmac
import importlib.metadata
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile

from optimizer.cases import BASELINE, Dataset, decode, file_sha, messages, score
from server.paid import AttemptUnresolved, DEFAULT_LEDGER, MODEL, Budget, PaidError, RouterAIClient, canonical, digest, now


RUNS = DEFAULT_LEDGER.parent / "experiment"
STAGES = ("smoke", "baseline", "optimize", "test")


def save(path, data):
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as output:
        path_to_temp = Path(output.name)
        try:
            output.write(canonical(data) + "\n")
            output.flush()
            os.fsync(output.fileno())
            os.replace(path_to_temp, path)
        finally:
            path_to_temp.unlink(missing_ok=True)


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


@contextmanager
def exclusive(path):
    with path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise PaidError("Another runner is already operating on this experiment") from error
        yield


def one(client, dataset, row, instruction, stage, run_id, max_tokens, label):
    outgoing = messages(instruction, dataset.input(row))
    result = client.complete(messages=outgoing, run_id=run_id, stage=stage,
                             task_id=f"{label}-{row['case_id']}", max_tokens=max_tokens, json_response=True)
    return decode(result["content"], result["finish_reason"])


def assess(client, dataset, rows, instruction, stage, run_id, cap, label, file):
    results = load(file) if file.exists() else {"prompt_sha256": digest(instruction), "cases": {}}
    if results["prompt_sha256"] != digest(instruction):
        raise ValueError("Prompt changed for the current evaluation checkpoint")
    for row in rows:
        case_id = row["case_id"]
        if case_id not in results["cases"]:
            answer = one(client, dataset, row, instruction, stage, run_id, cap, label)
            results["cases"][case_id] = {"answer": answer, "metrics": score(row, answer)}
            save(file, results)
    metrics = [item["metrics"] for item in results["cases"].values()]
    results["score"] = sum(item["score"] for item in metrics) / len(rows)
    results["critical_errors"] = sum(len(item["critical_errors"]) for item in metrics)
    save(file, results)
    return results


def blind_test(client, dataset, root, checkpoint, run_id, cap):
    freeze = load(root / "freeze.json")
    baseline, selected = freeze["base"], freeze["selected"]
    if (freeze["manifest_sha256"] != dataset.sha or baseline["sha256"] != digest(baseline["instruction"])
            or selected["sha256"] != digest(selected["instruction"])):
        raise ValueError("Frozen prompts or dataset changed")
    rows = dataset.split("test")
    require_distinct(dataset.split("train"), dataset.split("dev"), rows)
    secrets_file = root / "judge-private.json"
    if not secrets_file.exists():
        save(secrets_file, {"seed": secrets.token_hex(32)})
    seed = bytes.fromhex(load(secrets_file)["seed"])
    for row in rows:
        for variant in (baseline, selected):
            if client.input_upper(messages(variant["instruction"], dataset.input(row))) > checkpoint["test_input_upper"]:
                raise PaidError("A frozen test input exceeds the pre-optimization reservation")
    blind = root / "judge-packets"
    blind.mkdir(exist_ok=True, mode=0o700)
    save(blind / "catalog.json", dataset.catalog)
    save(blind / "rubric.json", dataset.rubric)
    map_path = root / "judge-mapping.json"
    mapping = load(map_path) if map_path.exists() else {}
    unresolved = []
    for start in range(0, len(rows), 5):
        batch_path = blind / f"batch-{start // 5 + 1}.json"
        batch_rows = rows[start:start + 5]
        batch = {case["case_id"]: case for case in load(batch_path)["cases"]} if batch_path.exists() else {}
        for row in batch_rows:
            case_id = row["case_id"]
            if case_id in batch:
                continue
            order = hmac.digest(seed, case_id.encode(), "sha256")[0] % 2
            variants = [("baseline", baseline), ("selected", selected)]
            if order:
                variants.reverse()
            answers = {}
            for label, (variant_label, variant) in zip("AB", variants, strict=True):
                try:
                    answers[label] = one(client, dataset, row, variant["instruction"], "test", run_id, cap, variant_label)
                except AttemptUnresolved:
                    unresolved.append({"case_id": case_id, "variant": variant_label})
            if len(answers) != 2:
                continue
            mapping[case_id] = {label: variant_label for label, (variant_label, _) in zip("AB", variants, strict=True)}
            batch[case_id] = {"case_id": case_id, "transcript": row["transcript"], "context": row.get("context", {}),
                              "answers": answers}
            completed = [batch[item["case_id"]] for item in batch_rows if item["case_id"] in batch]
            save(map_path, mapping)
            save(batch_path, {"cases": completed, "sha256": digest(completed)})
    if unresolved:
        save(root / "test-unresolved.json", unresolved)
        raise PaidError("Test has unresolved responses; complete judge packets were saved")


def prepare_run(root, args, dataset):
    plan = {"manifest_sha256": dataset.sha, "seed": dataset.manifest["seed"], "model": MODEL,
            "max_output_tokens": args.max_tokens, "test_input_upper": args.test_input_upper,
            "metric_calls": args.metric_calls, "demo_calls": args.demo_calls, "demo_input_upper": args.demo_input_upper,
            "reasoning_effort": os.environ.get("ROUTERAI_REASONING_EFFORT") or None,
            "baseline_sha256": digest(BASELINE), "runner_sha256": {
                name: file_sha((Path(__file__).parent / name).read_bytes())
                for name in ("run.py", "cases.py", "gepa_stage.py")
            }}
    status_file = root / "run.json"
    if status_file.exists():
        existing = load(status_file)
        if existing["plan"] != plan:
            raise ValueError("Run inputs, versions, or reserves changed. Repeat the original options")
        return existing
    stamp = now().isoformat()
    status = {"run_id": args.run_id, "plan": plan, "completed_stages": [], "last_stage": None,
              "started_at": stamp, "updated_at": stamp}
    save(status_file, status)
    return status


def require_distinct(*splits):
    seen_ids, seen_transcripts = set(), set()
    for rows in splits:
        identifiers = {row["case_id"] for row in rows}
        transcripts = {digest([turn["text"].strip().casefold() for turn in row["transcript"]]) for row in rows}
        if seen_ids & identifiers or seen_transcripts & transcripts:
            raise ValueError("Dataset splits share a case ID or identical normalized transcript")
        seen_ids.update(identifiers)
        seen_transcripts.update(transcripts)


def perform(args, dataset):
    client = RouterAIClient.from_env()
    root = RUNS / args.run_id
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with exclusive(root / ".lock"):
        status = prepare_run(root, args, dataset)
        stage = args.stage
        if stage == "resume":
            stage = next((item for item in STAGES if item not in status["completed_stages"]), None)
            if stage is None:
                print(canonical(status))
                return
        preceding = STAGES[:STAGES.index(stage)]
        if set(preceding) - set(status["completed_stages"]):
            raise ValueError("Complete earlier stages in sequence")
        status.update(last_stage=stage, updated_at=now().isoformat())
        save(root / "run.json", status)
        if stage in status["completed_stages"]:
            print(canonical(status))
            return
        cap = args.max_tokens
        if stage == "test":
            blind_test(client, dataset, root, status["plan"], args.run_id, cap)
        elif stage in {"smoke", "baseline"}:
            dev = dataset.split("dev")
            if stage == "smoke":
                dev = dev[:4]
            result = assess(client, dataset, dev, BASELINE, stage, args.run_id, cap, stage, root / f"{stage}.json")
            if stage == "smoke" and any(item["metrics"]["critical_errors"] == ["format"] for item in result["cases"].values()):
                raise PaidError("Smoke returned invalid format. Review cached results before paying for baseline")
        elif stage == "optimize":
            from optimizer.gepa_stage import optimize

            if client.framing_tokens is None:
                raise PaidError("Optimization requires a verified narrow bound for the 40 held-out reservations")
            tariff = client.verified_tariff()
            reserves = {"test": (40, tariff.upper_cost(args.test_input_upper, cap))}
            if args.demo_calls:
                reserves["demo"] = (args.demo_calls, tariff.upper_cost(args.demo_input_upper, cap))
            client.budget.protect(args.run_id, reserves)
            train = dataset.split("train")
            dev = dataset.split("dev")
            require_distinct(train, dev)
            versions = {name: importlib.metadata.version(name) for name in ("dspy", "gepa")}
            if (root / "versions.json").exists() and load(root / "versions.json") != versions:
                raise ValueError("DSPy or GEPA changed since this search started")
            save(root / "versions.json", versions)
            candidate_path = root / "candidate.json"
            if candidate_path.exists():
                candidate = load(candidate_path)
            else:
                instruction, proposals = optimize(dataset, train, dev, BASELINE, client, args.run_id, cap,
                                                  args.metric_calls, root / "gepa-checkpoint")
                candidate = {"instruction": instruction, "proposal_sha256s": proposals}
                save(candidate_path, candidate)
            initial = load(root / "baseline.json")
            selected = BASELINE
            if candidate["instruction"] != BASELINE:
                result = assess(client, dataset, dev, candidate["instruction"], stage, args.run_id, cap,
                                "candidate-dev", root / "candidate-dev.json")
                if result["score"] > initial["score"] and result["critical_errors"] <= initial["critical_errors"]:
                    selected = candidate["instruction"]
            save(root / "freeze.json", {"base": {"instruction": BASELINE, "sha256": digest(BASELINE)},
                                        "selected": {"instruction": selected, "sha256": digest(selected)},
                                        "manifest_sha256": dataset.sha, "frozen_at": now().isoformat()})
        status["completed_stages"].append(stage)
        status.update(updated_at=now().isoformat(), budget=client.budget.summary())
        save(root / "run.json", status)
        print(canonical(status))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("dry-run", *STAGES, "resume"))
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--run-id", default="skynet-v1")
    parser.add_argument("--max-tokens", type=int, default=4096)
    parser.add_argument("--test-input-upper", type=int, default=30_000)
    parser.add_argument("--metric-calls", type=int, default=150)
    parser.add_argument("--demo-calls", type=int, default=0)
    parser.add_argument("--demo-input-upper", type=int, default=30_000)
    args = parser.parse_args(argv)
    try:
        if (not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", args.run_id) or not 0 < args.metric_calls <= 150
                or min(args.max_tokens, args.test_input_upper, args.demo_input_upper) <= 0
                or not 0 <= args.demo_calls <= 250):
            raise ValueError("Invalid run ID, caps, or reserve")
        dataset = Dataset(args.manifest) if args.manifest else None
        if args.stage == "dry-run":
            ledger = Path(os.environ.get("KIMI_LEDGER") or DEFAULT_LEDGER)
            validated = {}
            if dataset:
                train, dev = dataset.split("train"), dataset.split("dev")
                require_distinct(train, dev)
                validated = {"train": len(train), "dev": len(dev)}
            print(canonical({"mode": "dry-run", "network_calls": 0,
                             "manifest": dataset.sha if dataset else None,
                             "validated_cases": validated,
                             "budget": Budget(ledger).summary() if ledger.exists() else None,
                             "required_final_attempts": 40}))
            return 0
        if dataset is None:
            raise ValueError("A frozen dataset manifest is required")
        perform(args, dataset)
    except (PaidError, ValueError, TypeError, KeyError, OSError, ImportError) as error:
        print(str(error), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
