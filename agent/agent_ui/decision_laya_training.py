"""Offline frozen-encoder Laya training, selected on validation only."""

import argparse
import hashlib
import json
import os
import time
from pathlib import Path

from .decision_evaluation import options
from .decision_laya import check_fit, payload
from .decision_robustness import balanced_orders
from .decision_training import check_separation, load_records


def training_rows(records):
    rows = []
    for record in records:
        case = record.case
        allowed = options(case)
        if len(allowed) == 1:
            continue
        for order in balanced_orders(allowed):
            row = payload(case, order)
            row["gold"] = {
                "action": {
                    "probabilities": {
                        a: float(a in case.expected_actions) / len(case.expected_actions)
                        for a in order
                    }
                }
            }
            rows.append(row)
    return rows


def prepare(train_path, validation_path):
    training = load_records(train_path, "train")
    validation = load_records(validation_path, "validation")
    check_separation(training + validation)
    return training_rows(training), training_rows(validation)


def train(train_path, validation_path, base, output, epochs=2):
    if output.exists():
        raise ValueError("Use a fresh output directory")
    training, validation = prepare(train_path, validation_path)
    if not training or not validation or not Path(base).is_dir():
        raise ValueError("Nonempty train/validation choices and local checkpoint required")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    import torch
    from laya.train import (
        TrainConfig,
        calibration_records,
        evaluate_records,
        items_from_rows,
        load_checkpoint,
        save_checkpoint,
        train_model,
    )

    torch.set_num_threads(4)
    torch.manual_seed(1729)
    started = time.perf_counter()
    model, tok, cfg = load_checkpoint(str(base))
    for row in training + validation:
        check_fit(tok, row, cfg["max_len"], cfg["head_max_len"])
    train_items, skipped = items_from_rows(tok, training, cfg["max_len"], cfg["head_max_len"])
    val_items, val_skipped = items_from_rows(tok, validation, cfg["max_len"], cfg["head_max_len"])
    if len(train_items) != len(training) or len(val_items) != len(validation):
        raise ValueError(f"Training input loss: {skipped}, {val_skipped}")
    for p in model.encoder.parameters():
        p.requires_grad_(False)
    config = TrainConfig(
        epochs=epochs,
        micro_batch=1,
        grad_accum=4,
        freeze_encoder=True,
        loss="soft-ce",
        head_lr=1e-4,
        seed=1729,
        log_every=16,
        amp=False,
        gradient_checkpointing=False,
    )
    manifest = {
        "train_sha256": hashlib.sha256(Path(train_path).read_bytes()).hexdigest(),
        "validation_sha256": hashlib.sha256(Path(validation_path).read_bytes()).hexdigest(),
        "base": str(base),
        "epochs": epochs,
        "train_rows": len(training),
        "validation_rows": len(validation),
        "encoder_frozen": True,
        "trainable_parameters": sum(p.numel() for p in model.parameters() if p.requires_grad),
        "selection": "Lowest validation loss including epoch zero; no test opened; no calibration fitted",
        "history": [],
        "selected_epoch": 0,
    }
    output.mkdir(parents=True)
    best = float("inf")

    def select(epoch, loss):
        nonlocal best
        records = calibration_records(
            model,
            tok,
            val_items,
            torch.device("cpu"),
            cfg["max_len"],
            cfg["head_max_len"],
            batch_size=1,
        )
        metrics = evaluate_records(
            records, cfg.get("temperature"), cfg.get("temperature_by_options")
        )
        row = {
            "epoch": epoch,
            "train_loss": loss,
            "validation_loss": metrics["loss"],
            "validation_accuracy": metrics["accuracy"],
        }
        if metrics["loss"] < best:
            best = metrics["loss"]
            save_checkpoint(model, tok, cfg, str(output / "checkpoint"))
            manifest["selected_epoch"] = epoch
        manifest["history"].append(row)
        manifest["seconds"] = round(time.perf_counter() - started, 2)
        (output / "training.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        print(json.dumps(row), flush=True)
        # Validation puts the whole model in eval mode. Restore only trainable layers.
        model.train()
        model.encoder.eval()

    select(0, None)
    train_model(
        model,
        tok,
        train_items,
        config,
        torch.device("cpu"),
        cfg["max_len"],
        cfg["head_max_len"],
        on_epoch_end=lambda epoch, loss: select(epoch + 1, loss),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("train", "validation", "base", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--epochs", type=int, choices=range(1, 6), default=2)
    args = parser.parse_args()
    train(args.train, args.validation, args.base, args.output, args.epochs)


if __name__ == "__main__":
    main()
