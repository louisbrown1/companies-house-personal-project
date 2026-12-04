"""Offline LoRA experiment; only train/validation files enter checkpoint selection."""

import argparse
import hashlib
import json
import random
import re
import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from .decision_evaluation import DecisionCase, SmallDecisionModel, options


class TrainingRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    split: Literal["train", "validation", "test"]
    source_family: str
    entities: list[str]
    label_basis: Literal["audit_post_action_rule", "authored_policy_scenario"]
    case: DecisionCase


def load_records(path, split):
    records = [
        TrainingRecord.model_validate(r) for r in json.loads(Path(path).read_text(encoding="utf-8"))
    ]
    if not records or any(r.split != split for r in records):
        raise ValueError("Empty or incorrectly assigned split")
    return records


def check_separation(records):
    seen = {}
    texts = []
    case_ids = set()
    for record in records:
        if record.case.case_id in case_ids:
            raise ValueError("Duplicate case ID or cross-split overlap")
        case_ids.add(record.case.case_id)
        if not record.entities or not record.source_family:
            raise ValueError("Source grouping metadata required")
        text = record.case.state.lower()
        for entity in record.entities:
            text = text.replace(entity.lower(), "entity")
        text = re.sub(r"\d+", "#", text)
        normalized = " ".join(re.findall(r"\w+|#", text))
        keys = [("case", record.case.case_id), ("source", record.source_family)]
        keys += [("entity", e.lower()) for e in record.entities] + [("text", normalized)]
        for key in keys:
            if key in seen and seen[key] != record.split:
                raise ValueError("Cross-split source, entity, case or text overlap")
            seen[key] = record.split
        words = set(normalized.split())
        for prior_split, prior_words in texts:
            if (
                prior_split != record.split
                and len(words & prior_words) / max(1, len(words | prior_words)) > 0.85
            ):
                raise ValueError("Near-duplicate across splits")
        texts.append((record.split, words))


def train(
    train_path, validation_path, base_path, output, epochs=3, *, robust=False, initial_adapter=None
):
    import torch
    from peft import LoraConfig, PeftModel, get_peft_model

    from .decision_robustness import balanced_orders

    training = load_records(train_path, "train")
    validation = load_records(validation_path, "validation")
    check_separation(training + validation)
    if output.exists():
        raise ValueError("Use a fresh output directory")
    output.mkdir(parents=True)
    random.seed(1729)
    torch.manual_seed(1729)
    decider = SmallDecisionModel(base_path)
    decider.model = (
        PeftModel.from_pretrained(
            decider.model, initial_adapter, local_files_only=True, is_trainable=True
        )
        if initial_adapter
        else get_peft_model(
            decider.model,
            LoraConfig(
                r=8,
                lora_alpha=16,
                lora_dropout=0.05,
                target_modules=["q_proj", "v_proj"],
                bias="none",
                task_type="CAUSAL_LM",
            ),
        )
    )
    parameters = [p for p in decider.model.parameters() if p.requires_grad]
    if any(p.requires_grad and "lora_" not in name for name, p in decider.model.named_parameters()):
        raise ValueError("Only LoRA parameters may be trained")
    optimizer = torch.optim.AdamW(parameters, lr=0.0003)
    manifest = {
        "seed": 1729,
        "epochs": epochs,
        "learning_rate": 0.0003,
        "trainable_parameters": sum(p.numel() for p in parameters),
        "total_parameters": sum(p.numel() for p in decider.model.parameters()),
        "train_sha256": hashlib.sha256(train_path.read_bytes()).hexdigest(),
        "validation_sha256": hashlib.sha256(validation_path.read_bytes()).hexdigest(),
        "selection": (
            "Lowest validation cross entropy plus 0.5 order-consistency divergence; test file never opened"
            if robust
            else "Lowest validation restricted-label cross entropy; test file never opened"
        ),
        "device": "CPU float32 four threads",
        "history": [],
        "robust": robust,
        "initial_adapter": str(initial_adapter) if initial_adapter else None,
        "consistency_weight": 0.5 if robust else 0,
    }
    best = float("inf")
    started = time.monotonic()

    def loss_for(case, allowed):
        inputs, ids = decider.inputs_for(case, allowed)
        logits = (
            decider.model(**inputs, use_cache=False, logits_to_keep=1).logits[0, -1, ids].float()
        )
        target = torch.tensor([float(a in case.expected_actions) for a in allowed])
        target /= target.sum()
        return -(target * torch.log_softmax(logits, -1)).sum(), allowed[int(logits.argmax())]

    def balanced_loss(case, reverse=False):
        canonical = sorted(options(case))
        aligned = []
        for allowed in balanced_orders(canonical, reverse=reverse):
            inputs, ids = decider.inputs_for(case, allowed)
            logits = (
                decider.model(**inputs, use_cache=False, logits_to_keep=1)
                .logits[0, -1, ids]
                .float()
            )
            aligned.append(logits[[allowed.index(a) for a in canonical]])
        log_probs = torch.stack(aligned).log_softmax(-1)
        probs = log_probs.exp()
        mean = probs.mean(0)
        target = torch.tensor([float(a in case.expected_actions) for a in canonical])
        target /= target.sum()
        supervised = -(log_probs * target).sum(-1).mean()
        divergence = (probs * (log_probs - mean.clamp_min(1e-8).log())).sum(-1).mean()
        return supervised + 0.5 * divergence, canonical[int(mean.argmax())]

    for epoch in range(epochs):
        decider.model.train()
        order = list(training)
        random.shuffle(order)
        losses = []
        for i, record in enumerate(order):
            allowed = options(record.case)
            if len(allowed) == 1:
                continue
            random.shuffle(allowed)  # Include stop: do not learn a letter-position shortcut.
            optimizer.zero_grad(set_to_none=True)
            loss, _ = (
                balanced_loss(record.case, reverse=bool(epoch % 2))
                if robust
                else loss_for(record.case, allowed)
            )
            loss.backward()
            torch.nn.utils.clip_grad_norm_(parameters, 1.0)
            optimizer.step()
            losses.append(float(loss.detach()))
            if (i + 1) % 4 == 0:
                print(
                    json.dumps(
                        {
                            "epoch": epoch + 1,
                            "completed": i + 1,
                            "total": len(order),
                            "seconds": round(time.monotonic() - started, 1),
                        }
                    ),
                    flush=True,
                )
        decider.model.eval()
        val_losses, correct = [], 0
        with torch.no_grad():
            for record in validation:
                for reverse in (False, True):
                    allowed = (
                        list(reversed(options(record.case))) if reverse else options(record.case)
                    )
                    loss, action = (
                        balanced_loss(record.case, reverse=reverse)
                        if robust
                        else loss_for(record.case, allowed)
                    )
                    val_losses.append(float(loss))
                    correct += action in record.case.expected_actions
        mean = sum(val_losses) / len(val_losses)
        row = {
            "epoch": epoch + 1,
            "train_loss": sum(losses) / len(losses),
            "validation_loss": mean,
            "validation_correct": correct,
            "validation_decisions": len(val_losses),
        }
        manifest["history"].append(row)
        if mean < best:
            best = mean
            manifest["selected_epoch"] = epoch + 1
            decider.model.save_pretrained(output / "adapter", safe_serialization=True)
        manifest["seconds"] = round(time.monotonic() - started, 2)
        (output / "training.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        print(json.dumps(row), flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("train", type=Path)
    p.add_argument("validation", type=Path)
    p.add_argument("base", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--robust", action="store_true")
    p.add_argument("--initial-adapter", type=Path)
    p.add_argument("--epochs", type=int, choices=range(1, 6), default=3)
    args = p.parse_args()
    train(
        args.train,
        args.validation,
        args.base,
        args.output,
        args.epochs,
        robust=args.robust,
        initial_adapter=args.initial_adapter,
    )


if __name__ == "__main__":
    main()
