"""Single-worker local service for the review-only fitted Vega head."""

import argparse
import hashlib
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .decision_evaluation import Action, DecisionCase, options
from .decision_vega import VegaDecisionModel
from .decision_vega_training import validate_head


class AdvisorRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    state: str = Field(min_length=1, max_length=12000)
    actions: list[Action] = Field(min_length=1, max_length=6)
    remaining: float = Field(ge=30, le=600)

    @model_validator(mode="after")
    def distinct_actions(self):
        if len(set(self.actions)) != len(self.actions) or "stop" in self.actions:
            raise ValueError("Require distinct research actions")
        return self


def decide(model, request, policy_hash):
    case = DecisionCase(
        case_id="live-advisor",
        provenance="regression_scenario",
        source_ref="live-planner",
        state=request.state,
        eligible_actions=request.actions,
        seconds_remaining=request.remaining,
        expected_actions=["stop"],
        rationale="Unused interface placeholder; not model input",
    )
    data, tokens = model.prepare(case, options(case))
    raw = model.agent.predict(data["state"], data["questions"], mode="ttt", views=1)
    result = validate_head(raw, options(case), tokens)
    return {"status": "ok", "action": result["choice"], "policy": policy_hash, "calibrated": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("engine", "reader", "policy"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--port", type=int, default=9380)
    args = parser.parse_args()
    model = VegaDecisionModel(args.engine, args.reader)
    loaded = model.agent.load_calibration(str(args.policy))
    if (
        loaded["calibrated"]
        or "action" not in loaded["heads"]
        or loaded["verified"].get("engine") != "matches"
    ):
        raise ValueError("Require verified, uncalibrated action head")
    policy_hash = hashlib.sha256((args.policy / "heads.npz").read_bytes()).hexdigest()
    # Warm the reader before reporting readiness; the first prediction can take
    # longer than the client's bounded advice window. No fitting occurs here.
    decide(
        model,
        AdvisorRequest(
            state="Unread company note explains an accepted financial movement.",
            actions=["retry_notes"],
            remaining=100,
        ),
        policy_hash,
    )
    inference_lock = Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # Do not log company evidence or raw requests.

        def reply(self, status, value):
            body = json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self):
            self.reply(
                200 if self.path == "/health" else 404,
                {"ready": True, "policy": policy_hash, "calibrated": False},
            )

        def do_POST(self):
            if self.path != "/decision":
                self.reply(404, {"error": "not_found"})
                return
            if not inference_lock.acquire(blocking=False):
                self.reply(503, {"error": "busy"})
                return
            try:
                self.connection.settimeout(5)
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 16384:
                    raise ValueError("Invalid request size")
                request = AdvisorRequest.model_validate_json(self.rfile.read(length))
                result = decide(model, request, policy_hash)
            except Exception as exc:
                self.reply(422, {"error": type(exc).__name__})
                return
            finally:
                inference_lock.release()
            self.reply(200, result)

    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
