"""DSPy GEPA with a single visit signature and no direct provider clients."""

import json

import dspy
from dspy.adapters.base import Prompt
from dspy.lm15 import Message, Response, TextPart, Usage

from optimizer.cases import decode, messages, score
from server.paid import MODEL, PaidError, canonical, digest


class VisitAnalysis(dspy.Signature):
    """Extract supported observations from a single visit."""

    case_json: str = dspy.InputField()
    observations: str = dspy.OutputField()


class VisitProgram(dspy.Module):
    def __init__(self, instruction):
        super().__init__()
        self.analyze = dspy.Predict(VisitAnalysis.with_instructions(instruction))

    def forward(self, case_json):
        return self.analyze(case_json=case_json)


class VisitAdapter(dspy.Adapter):
    def format(self, signature, demos, inputs):
        if demos:
            raise ValueError("This experiment optimizes only the visit instruction")
        system, user = messages(signature.instructions, json.loads(inputs["case_json"]))
        return Prompt(messages=(Message.user(user["content"]),), system=system["content"])

    def parse(self, signature, completion):
        return {"observations": completion}


class TaskEngine:
    def __init__(self, client, run_id, max_tokens):
        self.client = client
        self.run_id = run_id
        self.max_tokens = max_tokens

    def complete(self, request):
        if request.tools or not isinstance(request.system, str) or any(
            any(not isinstance(part, TextPart) for part in message.parts) for message in request.messages
        ):
            raise PaidError("The GEPA task transport supports text without tools")
        outgoing = [{"role": "system", "content": request.system}]
        outgoing.extend({"role": message.role, "content": "".join(part.text for part in message.parts)}
                        for message in request.messages)
        response = self.client.complete(messages=outgoing, run_id=self.run_id, stage="optimize",
                                        task_id="task-" + digest(outgoing), max_tokens=self.max_tokens, json_response=True)
        observations = decode(response["content"], response["finish_reason"])
        usage = response["usage"]
        return Response(id=response["id"], model=MODEL, message=Message.assistant(canonical(observations)),
                        finish_reason="stop", usage=Usage(input_tokens=usage["prompt_tokens"],
                            output_tokens=usage["completion_tokens"],
                            reasoning_tokens=(usage.get("completion_tokens_details") or {}).get("reasoning_tokens")))


def optimize(dataset, train, dev, instruction, client, run_id, max_tokens, metric_calls, log_dir):
    def examples(rows):
        return [dspy.Example(case_json=canonical(dataset.input(row)), row=row).with_inputs("case_json") for row in rows]

    def metric(gold, pred, trace=None, pred_name=None, pred_trace=None):
        try:
            observations = json.loads(pred.observations)
        except (AttributeError, TypeError, ValueError):
            observations = {"format_error": "Не удалось разобрать результат"}
        result = score(gold.row, observations)
        return dspy.Prediction(score=result["score"], feedback=result["feedback"])

    proposed = []

    def reflect(candidate, reflective_dataset, components_to_update):
        component, = components_to_update
        outgoing = [{"role": "system", "content": (
            "Улучши только инструкцию разбора одного визита. Используй обратную связь на учебных примерах. "
            "Сохрани ограничения об опоре на реплики и неизвестных данных. Верни только текст новой "
            "инструкции по-русски до 4000 символов без JSON и разметки. Не копируй учебные диалоги в инструкцию."
        )}, {"role": "user", "content": canonical({"instruction": candidate[component],
                                                    "feedback": reflective_dataset[component]})}]
        response = client.complete(messages=outgoing, run_id=run_id, stage="optimize",
                                   task_id="reflection-" + digest(outgoing), max_tokens=max_tokens)
        text = response["content"]
        if response["finish_reason"] not in {"stop", "eos"} or not isinstance(text, str):
            return {component: candidate[component]}
        new_instruction = text.strip()
        if not 0 < len(new_instruction) <= 4000:
            return {component: candidate[component]}
        proposed.append(digest(new_instruction))
        return {component: new_instruction}

    task_lm = dspy.LM(MODEL, model_type="chat", engine=TaskEngine(client, run_id, max_tokens),
                      cache=False, num_retries=0)
    compiler = dspy.GEPA(metric=metric, instruction_proposer=reflect, max_metric_calls=metric_calls,
                        num_threads=1, seed=dataset.manifest["seed"], log_dir=str(log_dir),
                        track_stats=True)
    with dspy.context(lm=task_lm, adapter=VisitAdapter()):
        candidate = compiler.compile(VisitProgram(instruction), trainset=examples(train), valset=examples(dev))
    return candidate.analyze.signature.instructions, proposed
