"""Experimental order-balanced action scoring and conservative escalation."""

import time

from pydantic import BaseModel, ConfigDict, Field

from .decision_evaluation import Action, options, validate_probabilities


def balanced_orders(allowed, *, reverse=False):
    if not allowed or len(allowed) != len(set(allowed)) or len(allowed) > 7:
        raise ValueError("Require one to seven distinct actions")
    ordered = sorted(allowed, reverse=reverse)
    return [ordered[i:] + ordered[:i] for i in range(len(ordered))]


class StabilityPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    enabled: bool = False
    minimum_agreement: float = Field(default=1, ge=0.5, le=1)
    minimum_margin: float = Field(default=1, gt=0, le=1)


class StabilityResult(BaseModel):
    action: Action
    probabilities: dict[str, float]
    agreement: float
    margin: float
    calls: int


def aggregate(allowed, distributions):
    if len(distributions) != len(allowed):
        raise ValueError("Require every balanced-order result")
    validated = [validate_probabilities(d, allowed) for d in distributions]
    means = {a: sum(d[a] for d in validated) / len(validated) for a in sorted(allowed)}
    ranked = sorted(means, key=lambda a: (-means[a], a))
    action = ranked[0]
    # A tied order is not evidence of agreement.
    agreement = sum(
        d[action] == max(d.values()) and sum(v == d[action] for v in d.values()) == 1
        for d in validated
    ) / len(validated)
    return StabilityResult(
        action=action,
        probabilities=means,
        agreement=agreement,
        margin=means[action] - means[ranked[1]] if len(ranked) > 1 else 1,
        calls=len(validated),
    )


def accepts(result, policy):
    return (
        policy.enabled
        and result.agreement >= policy.minimum_agreement
        and result.margin >= policy.minimum_margin
    )


def choose_policy(validation):
    """Validation-only grid: maximise coverage with zero observed wrong accepts."""
    candidates = []
    for agreement in (2 / 3, 0.75, 1.0):
        for margin in (0.05, 0.1, 0.2):
            policy = StabilityPolicy(
                enabled=True, minimum_agreement=agreement, minimum_margin=margin
            )
            accepted = [(r, expected) for r, expected in validation if accepts(r, policy)]
            if len(accepted) >= 2 and all(r.action in expected for r, expected in accepted):
                candidates.append((len(accepted), agreement, margin, policy))
    return max(candidates, key=lambda x: x[:3])[-1] if candidates else StabilityPolicy()


def score_orders(decider, case):
    allowed = options(case)
    distributions = []
    for order in balanced_orders(allowed):
        inputs, ids = decider.inputs_for(case, order)
        with decider.torch.inference_mode():
            logits = decider.model(**inputs, logits_to_keep=1).logits[0, -1, ids].float()
            values = decider.torch.softmax(logits, -1).tolist()
        distributions.append(dict(zip(order, values)))
    return aggregate(allowed, distributions)


class RobustSelector:
    def __init__(self, decider, policy, fallback):
        self.decider, self.policy, self.fallback = decider, policy, fallback
        self.audit = []

    def __call__(self, case):
        started = time.perf_counter()
        entry = {"case_id": case.case_id, "accepted_small": False, "fallback_called": False}
        self.audit.append(entry)
        try:
            allowed = options(case)
            if len(allowed) == 1:
                entry["gated"] = True
                return {allowed[0]: 1.0}
            if not self.policy.enabled:
                entry["fallback_called"] = True
                return validate_probabilities(self.fallback(case), allowed)
            try:
                result = score_orders(self.decider, case)
                entry["stability"] = result.model_dump()
                entry["accepted_small"] = accepts(result, self.policy)
            except Exception as exc:
                entry["small_error"] = type(exc).__name__
            if entry["accepted_small"]:
                return result.probabilities
            entry["fallback_called"] = True
            # A failed fallback propagates; never silently turn uncertainty into stop.
            return validate_probabilities(self.fallback(case), options(case))
        finally:
            entry["seconds"] = round(time.perf_counter() - started, 4)
