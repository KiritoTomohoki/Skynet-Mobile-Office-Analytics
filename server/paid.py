"""One transactional, fail-closed transport for every paid Kimi call."""

from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING
import hashlib
from http.client import HTTPException, HTTPSConnection
import json
import os
from pathlib import Path
import re
from socket import SHUT_RDWR
import sqlite3
from threading import Timer
from time import monotonic
from urllib.error import HTTPError


BASE_URL = "https://routerai.ru/api/v1"
MODEL = "moonshotai/kimi-k3.1-pro"
MICRORUB_PER_RUB = 1_000_000
MAX_API_CALLS = 250
MAX_RUB = 1000
DEFAULT_LEDGER = Path(__file__).resolve().parents[1] / ".local" / "kimi-budget.sqlite3"


class PaidError(RuntimeError):
    """A paid operation is disabled, rejected, or needs reconciliation."""


class AttemptUnresolved(PaidError):
    """A local task has an existing reservation without a recoverable response."""


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def now():
    return datetime.now(timezone.utc)


def money(value, ceiling=MAX_RUB):
    number = Decimal(str(value))
    if not number.is_finite() or not 0 <= number <= ceiling:
        raise ValueError("Invalid nonnegative ruble amount")
    return number


def microrub(rubles):
    return int((rubles * MICRORUB_PER_RUB).to_integral_value(rounding=ROUND_CEILING))


def natural(value):
    if type(value) is not int or value < 0:
        raise ValueError("Expected a nonnegative integer")
    return value


def http_json(path, body, api_key, timeout):
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if body is not None:
        headers["Content-Type"] = "application/json"
    connection = HTTPSConnection("routerai.ru", timeout=timeout)
    deadline = monotonic() + timeout
    timer = None
    try:
        connection.connect()
        active = connection.sock
        remaining = deadline - monotonic()
        if active is None or remaining <= 0:
            raise TimeoutError("RouterAI connection exceeded the request deadline")

        def close_at_deadline():
            try:
                active.shutdown(SHUT_RDWR)
            except OSError:
                pass

        timer = Timer(remaining, close_at_deadline)
        timer.daemon = True
        timer.start()
        connection.request("GET" if body is None else "POST", "/api/v1" + path,
                           body=None if body is None else canonical(body).encode(), headers=headers)
        with connection.getresponse() as response:
            if response.status != 200:
                raise HTTPError(BASE_URL + path, response.status, response.reason, response.headers, None)
            return json.load(response)
    finally:
        if timer is not None:
            timer.cancel()
        connection.close()


@contextmanager
def transaction(path):
    with closing(sqlite3.connect(path, timeout=15)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        with db:
            yield db


@dataclass(frozen=True)
class Tariff:
    tag: str
    max_input: int
    max_output: int
    max_context: int
    output_parameter: str
    prompt_rub: Decimal
    completion_rub: Decimal
    request_rub: Decimal
    checked_at: str
    parameters: frozenset[str] = field(default_factory=frozenset)

    def upper_cost(self, input_tokens, output_tokens):
        if not 0 < input_tokens <= self.max_input or not 0 < output_tokens <= self.max_output:
            raise PaidError("Request exceeds a verified Decart token limit")
        if input_tokens > self.max_context:
            raise PaidError("Prompt reservation exceeds the verified Decart context window")
        return microrub(input_tokens * self.prompt_rub + output_tokens * self.completion_rub + self.request_rub)


class Budget:
    def __init__(self, path, max_calls=MAX_API_CALLS, max_microrub=microrub(Decimal(MAX_RUB))):
        self.path = Path(path)
        self.max_calls = min(natural(max_calls), MAX_API_CALLS)
        self.max_microrub = min(natural(max_microrub), MAX_RUB * MICRORUB_PER_RUB)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path.touch(mode=0o600, exist_ok=True)
        with transaction(self.path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS attempts (
                attempt_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, stage TEXT NOT NULL, task_id TEXT NOT NULL,
                request_hash TEXT NOT NULL, input_hash TEXT NOT NULL, prompt_hash TEXT NOT NULL,
                provider_tag TEXT NOT NULL, tariff_checked_at TEXT NOT NULL,
                input_upper INTEGER NOT NULL, output_upper INTEGER NOT NULL, status TEXT NOT NULL,
                reserved_microrub INTEGER NOT NULL, cost_microrub INTEGER, usage_json TEXT,
                response_json TEXT, provider_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                UNIQUE(run_id, stage, task_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS reserves (
                stage TEXT PRIMARY KEY, total_calls INTEGER NOT NULL, remaining_calls INTEGER NOT NULL,
                per_call_microrub INTEGER NOT NULL, run_id TEXT)""")
            if "run_id" not in {column[1] for column in db.execute("PRAGMA table_info(reserves)")}:
                db.execute("ALTER TABLE reserves ADD COLUMN run_id TEXT")
            db.execute("CREATE TABLE IF NOT EXISTS budget_alert (reason TEXT PRIMARY KEY)")

    def _used(self, db):
        consumed = db.execute("SELECT COUNT(*), COALESCE(SUM(COALESCE(cost_microrub,reserved_microrub)),0) FROM attempts").fetchone()
        reserved = db.execute("""SELECT COALESCE(SUM(remaining_calls),0),
            COALESCE(SUM(remaining_calls * per_call_microrub),0) FROM reserves""").fetchone()
        return consumed[0] + reserved[0], consumed[1] + reserved[1]

    def _check(self, db, calls, amount):
        if alert := db.execute("SELECT reason FROM budget_alert LIMIT 1").fetchone():
            raise PaidError(f"Paid gateway paused: {alert[0]}")
        used_calls, used_amount = self._used(db)
        if used_calls + calls > self.max_calls or used_amount + amount > self.max_microrub:
            raise PaidError("Kimi project budget exhausted after accounting for protected reserves")

    def protect(self, run_id, plans):
        if not run_id or not plans or any(stage not in {"test", "demo"} for stage in plans):
            raise PaidError("Invalid test or demo reserve")
        with transaction(self.path) as db:
            for stage, (calls, per_call) in plans.items():
                if not 0 < natural(calls) <= self.max_calls or not 0 < natural(per_call) <= self.max_microrub:
                    raise PaidError("Protected reserve exceeds the project budget")
                existing = db.execute("SELECT * FROM reserves WHERE stage = ?", (stage,)).fetchone()
                if existing:
                    if (existing["run_id"] != run_id or existing["total_calls"] != calls
                            or per_call > existing["per_call_microrub"]):
                        raise PaidError(f"Existing {stage} reserve does not cover this run or requested plan")
                    continue
                self._check(db, calls, calls * per_call)
                db.execute("INSERT INTO reserves VALUES (?, ?, ?, ?, ?)", (stage, calls, calls, per_call, run_id))

    def prior(self, run_id, stage, task_id, request_hash, db=None):
        if db is None:
            with transaction(self.path) as session:
                return self.prior(run_id, stage, task_id, request_hash, session)
        row = db.execute("""SELECT status, response_json, request_hash FROM attempts
            WHERE run_id=? AND stage=? AND task_id=?""", (run_id, stage, task_id)).fetchone()
        if row is None:
            return None
        if row["request_hash"] != request_hash:
            raise PaidError("Paid task ID already belongs to different inputs")
        if row["status"] != "done":
            raise AttemptUnresolved(f"Previous paid task status is {row['status']}. Reconcile it before continuing")
        return json.loads(row["response_json"])

    def reserve(self, run_id, stage, task_id, request_hash, input_hash, prompt_hash, tariff, input_upper, output_upper):
        amount = tariff.upper_cost(input_upper, output_upper)
        attempt_id = digest([run_id, stage, task_id, request_hash])
        with transaction(self.path) as db:
            cached = self.prior(run_id, stage, task_id, request_hash, db)
            if cached is not None:
                return attempt_id, cached
            reserve = db.execute("SELECT * FROM reserves WHERE stage=?", (stage,)).fetchone()
            if stage in {"test", "demo"}:
                if (reserve is None or reserve["run_id"] != run_id or reserve["remaining_calls"] == 0
                        or amount > reserve["per_call_microrub"]):
                    raise PaidError(f"No sufficient protected reserve for {stage}")
                db.execute("UPDATE reserves SET remaining_calls=remaining_calls-1 WHERE stage=?", (stage,))
            self._check(db, 1, amount)
            stamp = now().isoformat()
            db.execute("""INSERT INTO attempts (
                attempt_id,run_id,stage,task_id,request_hash,input_hash,prompt_hash,provider_tag,tariff_checked_at,
                input_upper,output_upper,status,reserved_microrub,created_at,updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,'reserved',?,?,?)""",
                (attempt_id, run_id, stage, task_id, request_hash, input_hash, prompt_hash, tariff.tag,
                 tariff.checked_at, input_upper, output_upper, amount, stamp, stamp))
        return attempt_id, None

    def finish(self, attempt_id, status, *, cost=None, usage=None, response=None, provider_id=None, alert=None):
        with transaction(self.path) as db:
            db.execute("""UPDATE attempts SET status=?,cost_microrub=?,usage_json=?,response_json=?,
                provider_id=?,updated_at=? WHERE attempt_id=? AND status='reserved'""",
                (status, cost, None if usage is None else canonical(usage), None if response is None else canonical(response),
                 provider_id, now().isoformat(), attempt_id))
            if alert:
                db.execute("INSERT OR IGNORE INTO budget_alert VALUES (?)", (alert,))

    def summary(self):
        with transaction(self.path) as db:
            calls, amount = self._used(db)
            attempts = [dict(row) for row in db.execute("""SELECT status,COUNT(*) AS count,
                COALESCE(SUM(cost_microrub),0) AS known_cost_microrub,
                COALESCE(SUM(CASE WHEN cost_microrub IS NULL THEN reserved_microrub ELSE 0 END),0) AS held_microrub
                FROM attempts GROUP BY status""")]
            reserves = [dict(row) for row in db.execute("SELECT * FROM reserves ORDER BY stage")]
            alerts = [row[0] for row in db.execute("SELECT reason FROM budget_alert ORDER BY reason")]
            unresolved = [dict(row) for row in db.execute("""SELECT attempt_id,run_id,stage,task_id,status,
                provider_id,reserved_microrub,created_at FROM attempts WHERE status != 'done' ORDER BY created_at""")]
        return {"attempts": attempts, "reserves": reserves, "alerts": alerts,
                "unresolved": unresolved,
                "free_calls": max(0, self.max_calls - calls), "free_microrub": max(0, self.max_microrub - amount)}


@dataclass
class RouterAIClient:
    budget: Budget
    api_key: str = field(repr=False)
    approved_until: datetime
    framing_tokens: int | None
    transport: object = http_json
    reasoning_effort: str | None = None

    @classmethod
    def from_env(cls, ledger=None):
        if os.environ.get("RUN_APPROVED") != "1":
            raise PaidError("Paid Kimi is disabled; owner approval requires RUN_APPROVED=1")
        key = os.environ.get("ROUTERAI_API_KEY", "").strip()
        effort = os.environ.get("ROUTERAI_REASONING_EFFORT") or None
        try:
            until = datetime.fromisoformat(os.environ.get("RUN_APPROVED_UNTIL", ""))
            bound = os.environ.get("ROUTERAI_INPUT_BOUND", "framing")
            if bound not in {"framing", "provider_context"}:
                raise ValueError("Unknown input bound")
            if effort not in {None, "low"}:
                raise ValueError("Unsupported reasoning effort")
            framing = (int(os.environ.get("ROUTERAI_INPUT_FRAMING_MAX_TOKENS", ""))
                       if bound == "framing" else None)
            calls = int(os.environ.get("MAX_API_CALLS", MAX_API_CALLS))
            max_rub = money(os.environ.get("MAX_RUB", MAX_RUB))
        except (ValueError, InvalidOperation) as error:
            raise PaidError("Set a timezone-aware approval deadline, verified input framing bound, and valid budget") from error
        if (not key or until.tzinfo is None or until <= now() or (framing is not None and framing < 1)
                or not 0 < calls <= MAX_API_CALLS or max_rub <= 0):
            raise PaidError("Paid Kimi settings do not meet the project limits or approval has expired")
        if os.environ.get("ROUTERAI_BASE_URL", BASE_URL) != BASE_URL or os.environ.get("ROUTERAI_MODEL", MODEL) != MODEL:
            raise PaidError("Paid project routing must use the official RouterAI URL and fixed Kimi model")
        shared_path = os.environ.get("KIMI_LEDGER")
        if not ledger and shared_path and not Path(shared_path).is_file():
            raise PaidError("The shared KIMI_LEDGER must point to an existing project ledger")
        path = ledger or shared_path or DEFAULT_LEDGER
        return cls(Budget(path, calls, microrub(max_rub)), key, until, framing, reasoning_effort=effort)

    def _timeout(self):
        remaining = (self.approved_until - now()).total_seconds()
        if remaining <= 0:
            raise PaidError("Kimi approval window has expired")
        return min(120, remaining)

    def verified_tariff(self):
        try:
            data = self.transport(f"/models/{MODEL}/endpoints", None, None, self._timeout())["data"]
            if data["id"] != MODEL:
                raise ValueError("Unexpected model")
            endpoint, = [e for e in data["endpoints"] if e["provider_name"].casefold() == "decart" and e["status"] == 0]
            tag = endpoint["tag"]
            if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", tag):
                raise ValueError("Invalid provider tag")
            params = endpoint["supported_parameters"]
            parameter = "max_completion_tokens" if "max_completion_tokens" in params else "max_tokens"
            if parameter not in params:
                raise ValueError("Output limit unsupported")
            context = natural(endpoint["context_length"])
            max_input = natural(endpoint.get("max_prompt_tokens") or context)
            max_output = natural(endpoint["max_completion_tokens"])
            pricing = endpoint["pricing"]
            units = endpoint["pricing_units"]
            if units.get("prompt") != "token" or units.get("completion") != "token":
                raise ValueError("Unexpected price units")
            prompt = money(pricing["prompt"])
            completion = money(pricing["completion"])
            request = Decimal(0)
            for key, value in pricing.items():
                unit = units.get(key)
                price = money(value)
                if key in {"prompt", "completion"} or price == 0:
                    continue
                if key in {"input_cache_read", "input_cache_write", "cache_read", "cache_write"} and unit == "token":
                    prompt += price
                elif key == "request" and unit == "request":
                    request = price
                else:
                    raise ValueError("Unexpected price component")
            for tier in endpoint.get("variable_pricings") or []:
                if tier["type"] != "prompt-threshold" or set(tier) - {"type", "threshold", "prompt", "completion"}:
                    raise ValueError("Unexpected pricing tier")
                natural(tier["threshold"])
                prompt += money(tier.get("prompt", 0))
                completion += money(tier.get("completion", 0))
            if min(context, max_input, max_output, prompt, completion) <= 0:
                raise ValueError("Tariff or token caps unavailable")
            return Tariff(tag, max_input, max_output, context, parameter, prompt, completion, request,
                          now().isoformat(), frozenset(params))
        except (KeyError, ValueError, TypeError, AttributeError, InvalidOperation, OSError, HTTPException) as error:
            raise PaidError("Cannot verify current Decart endpoint, rate, or token limits") from error

    def input_upper(self, messages, *, tariff=None):
        if not isinstance(messages, list) or not messages or any(
            not isinstance(message, dict) or set(message) != {"role", "content"}
            or message["role"] not in {"system", "user", "assistant"}
            or not isinstance(message["content"], str) for message in messages
        ):
            raise PaidError("Only text chat messages are supported by the budgeted Kimi transport")
        if self.framing_tokens is None:
            if tariff is None:
                raise PaidError("This stage requires a verified narrow input framing bound")
            return min(tariff.max_context, tariff.max_input)
        return len(canonical(messages).encode()) + self.framing_tokens

    def complete(self, *, messages, run_id, stage, task_id, max_tokens, json_response=False):
        if stage not in {"smoke", "baseline", "optimize", "test", "demo"} or not run_id or not task_id:
            raise PaidError("A paid request needs an approved stage, run ID, and stable task ID")
        if self.framing_tokens is None and stage in {"optimize", "test"}:
            raise PaidError("Optimization and held-out tests require a verified narrow input framing bound")
        output_upper = natural(max_tokens)
        options = {}
        if self.reasoning_effort:
            options["reasoning"] = {"effort": self.reasoning_effort}
        if json_response:
            options["response_format"] = {"type": "json_object"}
        fingerprint = [MODEL, messages, max_tokens]
        if options:
            fingerprint.append(options)
        request_hash = digest(fingerprint)
        previous = self.budget.prior(run_id, stage, task_id, request_hash)
        if previous is not None:
            return previous
        tariff = self.verified_tariff()
        if options.keys() - tariff.parameters:
            raise PaidError("Current Decart endpoint does not advertise the requested response parameters")
        input_upper = self.input_upper(messages, tariff=tariff)
        if self.framing_tokens is not None and input_upper + output_upper > tariff.max_context:
            raise PaidError("Request exceeds the verified Decart context window")
        body = {"model": MODEL, "messages": messages, tariff.output_parameter: output_upper, "stream": False,
                "provider": {"only": [tariff.tag], "order": [tariff.tag], "allow_fallbacks": False}, **options}
        timeout = self._timeout()
        attempt_id, cached = self.budget.reserve(run_id, stage, task_id, request_hash, digest(messages),
            digest([message for message in messages if message["role"] == "system"]), tariff, input_upper, output_upper)
        if cached is not None:
            return cached
        try:
            response = self.transport("/chat/completions", body, self.api_key, min(timeout, self._timeout()))
        except (ValueError, OSError, HTTPException, PaidError) as error:
            self.budget.finish(attempt_id, "unknown")
            raise AttemptUnresolved("Kimi attempt has an unknown result; its full reserve remains held") from error
        provider_id = None
        try:
            if not isinstance(response["id"], str) or not response["id"]:
                raise ValueError("Missing generation ID")
            provider_id = response["id"]
            usage = response["usage"]
            prompt = natural(usage["prompt_tokens"])
            completion = natural(usage["completion_tokens"])
            reasoning = natural((usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)
            cost = microrub(money(usage["cost"], ceiling=1_000_000_000))
            choices = response["choices"]
            if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0]["message"], dict):
                raise ValueError("Unexpected completion response")
        except (KeyError, ValueError, TypeError, AttributeError, InvalidOperation) as error:
            alert = "RouterAI sent incomplete billing data; reconcile the ledger before further calls"
            self.budget.finish(attempt_id, "unknown", provider_id=provider_id, alert=alert)
            raise PaidError(alert) from error
        if (prompt > input_upper or completion > output_upper or reasoning > completion
                or cost > tariff.upper_cost(input_upper, output_upper)):
            alert = "RouterAI usage exceeded a preflight bound; reconcile the ledger before further calls"
            self.budget.finish(attempt_id, "overrun", cost=cost, usage=usage, provider_id=provider_id, alert=alert)
            raise PaidError(alert)
        result = {"id": provider_id, "content": choices[0]["message"].get("content"),
                  "finish_reason": choices[0].get("finish_reason"), "usage": usage}
        self.budget.finish(attempt_id, "done", cost=cost, usage=usage, response=result, provider_id=provider_id)
        return result
