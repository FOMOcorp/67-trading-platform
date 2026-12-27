"""Fine-tune FinBERT on labeled crypto texts.

pip install "transformers>=4.46,<5" "accelerate>=0.26,<2" torch pandas scikit-learn matplotlib
python ml_tasks/train_crypto_bert.py --dataset data/deepseek_labels_all.csv
"""

import argparse
import inspect
import json
import re
import sys
from datetime import datetime
from pathlib import Path

# ======================== CONFIG ===================================
PROJECT = Path(__file__).resolve().parents[1]
DATASET_PATH = PROJECT / "data/deepseek_labels_all.csv"
MODEL_PATH = "ProsusAI/finbert"
OUTPUT_ROOT = PROJECT / "ml_tasks/results/crypto_bert"
RUN_NAME = None                 # None -> new timestamped directory
TEXT_COLUMN = "text"
LABEL_COLUMN = "llm_label"
LABELS = ["bearish", "bullish", "neutral"]  # fixed ID order
CSV_ENCODING = "utf-8-sig"

SEED = 42
VALIDATION_FRACTION = 0.10
TEST_FRACTION = 0.10
GROUP_SAME_HEADLINES = True     # same normalized headline stays in one split
MAX_LENGTH = 256
TOKENIZATION_BATCH_SIZE = 256

EPOCHS = 4
TRAIN_BATCH_SIZE = 16
GRADIENT_ACCUMULATION_STEPS = 2  # effective batch = 32 on one GPU
EVAL_BATCH_SIZE = 32
LEARNING_RATE = 2e-5
WEIGHT_DECAY = 0.01
WARMUP_RATIO = 0.10
LR_SCHEDULER = "linear"
OPTIMIZER = "adamw_torch"
ADAM_BETA1 = 0.9
ADAM_BETA2 = 0.999
ADAM_EPSILON = 1e-8
MAX_GRAD_NORM = 1.0
CLASS_WEIGHTS = False           # calculated from TRAIN only
PRECISION = "auto"             # auto uses mixed precision on CUDA and FP32 on CPU/MPS
GRADIENT_CHECKPOINTING = False
FULL_DETERMINISM = False        # may be slower / reject nondeterministic ops

LOGGING_STEPS = 20              # optimizer steps, not individual microbatches
EVAL_SAVE_STRATEGY = "epoch"   # epoch / steps
EVAL_SAVE_STEPS = 200           # used only with strategy="steps"
EARLY_STOPPING_PATIENCE = 2     # validation checks without improvement
EARLY_STOPPING_THRESHOLD = 0.0
SAVE_TOTAL_LIMIT = 2
NUM_WORKERS = 0                # portable Windows/Jupyter default
RESUME_FROM_CHECKPOINT = None   # exact checkpoint directory, or None
SHOW_PLOTS = False
PLOT_DPI = 150
# ==================================================================

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import torch
import transformers
from sklearn.metrics import (
    accuracy_score, classification_report, confusion_matrix,
    ConfusionMatrixDisplay, precision_recall_fscore_support,
)
from sklearn.model_selection import train_test_split
from torch.utils.data import Dataset
from transformers import (
    AutoTokenizer, BertForSequenceClassification, DataCollatorWithPadding,
    EarlyStoppingCallback, Trainer, TrainerCallback, TrainingArguments, set_seed,
)


def write_json(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2,
                                   default=str), encoding="utf-8")


def load_and_split(dataset_path=DATASET_PATH):
    if len(set(LABELS)) != 3:
        raise ValueError("LABELS must contain three distinct labels")
    if not (0 < VALIDATION_FRACTION < 1 and 0 < TEST_FRACTION < 1
            and VALIDATION_FRACTION + TEST_FRACTION < 1):
        raise ValueError("Invalid validation/test fractions")
    df = pd.read_csv(dataset_path, encoding=CSV_ENCODING, keep_default_na=False)
    missing = {TEXT_COLUMN, LABEL_COLUMN} - set(df.columns)
    if missing:
        raise ValueError(f"Missing columns: {missing}")
    df = df[[TEXT_COLUMN, LABEL_COLUMN]].copy()
    df.insert(0, "source_row", np.arange(1, len(df) + 1))
    df[TEXT_COLUMN] = df[TEXT_COLUMN].astype(str).str.strip()
    df[LABEL_COLUMN] = df[LABEL_COLUMN].astype(str).str.strip().str.lower()
    bad = ~df[LABEL_COLUMN].isin(LABELS) | df[TEXT_COLUMN].eq("")
    if bad.any():
        raise ValueError(f"Empty texts / invalid or missing labels in {int(bad.sum())} rows; "
                         f"source rows: {df.loc[bad, 'source_row'].head(10).tolist()}")
    # Text and case variants of one headline cannot leak across splits.
    def key(text):
        part = text.splitlines()[0] if GROUP_SAME_HEADLINES else text
        return re.sub(r"[\W_]+", "", part.casefold()) or text.casefold()
    df["group"] = df[TEXT_COLUMN].map(key)
    groups = df.groupby("group", sort=False)[LABEL_COLUMN].agg(lambda x: x.mode().iat[0])
    train_groups, holdout = train_test_split(
        groups.index.to_numpy(), test_size=VALIDATION_FRACTION + TEST_FRACTION,
        stratify=groups.to_numpy(), random_state=SEED,
    )
    val_groups, test_groups = train_test_split(
        holdout, test_size=TEST_FRACTION / (VALIDATION_FRACTION + TEST_FRACTION),
        stratify=groups.loc[holdout].to_numpy(), random_state=SEED,
    )
    splits = {name: df[df["group"].isin(ids)].reset_index(drop=True)
              for name, ids in [("train", train_groups), ("validation", val_groups),
                                ("test", test_groups)]}
    for name, part in splits.items():
        if set(part[LABEL_COLUMN]) != set(LABELS):
            raise ValueError(f"Split {name} does not contain all classes")
    return splits


class NewsDataset(Dataset):
    def __init__(self, frame, tokenizer):
        self.encodings = {}
        texts = frame[TEXT_COLUMN].tolist()
        for start in range(0, len(texts), TOKENIZATION_BATCH_SIZE):
            encoded = tokenizer(texts[start:start + TOKENIZATION_BATCH_SIZE],
                                truncation=True, max_length=MAX_LENGTH, padding=False)
            for name, values in encoded.items():
                self.encodings.setdefault(name, []).extend(values)
        label2id = {label: i for i, label in enumerate(LABELS)}
        self.labels = frame[LABEL_COLUMN].map(label2id).tolist()

    def __len__(self):
        return len(self.labels)

    def __getitem__(self, index):
        return {**{k: v[index] for k, v in self.encodings.items()},
                "labels": self.labels[index]}


def compute_metrics(prediction):
    logits = prediction.predictions
    if isinstance(logits, tuple):
        logits = logits[0]
    predicted = logits.argmax(axis=-1)
    p, r, f, _ = precision_recall_fscore_support(
        prediction.label_ids, predicted, labels=range(len(LABELS)), zero_division=0)
    result = {"accuracy": accuracy_score(prediction.label_ids, predicted),
              "macro_f1": float(f.mean())}
    for i, name in enumerate(LABELS):
        result.update({f"precision_{name}": float(p[i]),
                       f"recall_{name}": float(r[i]), f"f1_{name}": float(f[i])})
    return result


class MetricsLogger(TrainerCallback):
    def __init__(self, output):
        self.output = output

    def on_log(self, args, state, control, logs=None, **kwargs):
        if not logs:
            return
        record = {"step": state.global_step, "epoch": state.epoch, **logs}
        with (self.output / "metrics.jsonl").open("a", encoding="utf-8") as file:
            file.write(json.dumps(record, default=str) + "\n")
        # Explicit output also works in a plain console and when tqdm is collapsed.
        shown = [f"{k}={v:.5g}" for k, v in logs.items()
                 if isinstance(v, (int, float)) and k not in {"epoch"}]
        print(f"\nstep={state.global_step} epoch={state.epoch or 0:.2f} | "
              + " | ".join(shown), flush=True)


class WeightedTrainer(Trainer):
    def __init__(self, *args, class_weights=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.class_weights = class_weights
        # Custom loss returns mean loss, independent of Trainer's num_items_in_batch.
        self.model_accepts_loss_kwargs = False

    def compute_loss(self, model, inputs, return_outputs=False,
                     num_items_in_batch=None):
        labels = inputs["labels"]
        outputs = model(**{k: v for k, v in inputs.items() if k != "labels"})
        weights = self.class_weights.to(outputs.logits.device)
        loss = torch.nn.functional.cross_entropy(outputs.logits.float(), labels,
                                                  weight=weights)
        return (loss, outputs) if return_outputs else loss


def plot_history(history, output):
    frame = pd.DataFrame(history)
    frame.to_csv(output / "training_history.csv", index=False)
    fig, axes = plt.subplots(2, 2, figsize=(13, 9))
    def line(ax, column, label):
        if column in frame:
            part = frame.dropna(subset=[column])
            ax.plot(part["step"], part[column], marker=".", label=label)
    line(axes[0, 0], "loss", "Train loss (logging interval mean)")
    line(axes[0, 0], "eval_loss", "Validation loss")
    axes[0, 0].set_title("Cross-entropy loss")
    line(axes[0, 1], "eval_macro_f1", "Validation macro-F1")
    line(axes[0, 1], "eval_accuracy", "Validation accuracy")
    for name in LABELS:
        line(axes[0, 1], f"eval_f1_{name}", f"F1 {name}")
    axes[0, 1].set_title("Validation metrics")
    axes[0, 1].set_ylim(0, 1.02)
    line(axes[1, 0], "grad_norm", "Gradient norm before clipping (logged step)")
    axes[1, 0].axhline(MAX_GRAD_NORM, color="red", linestyle="--",
                       label="Gradient clipping threshold")
    axes[1, 0].set_title("Gradient norm: need not decrease monotonically")
    line(axes[1, 1], "learning_rate", "Learning rate")
    axes[1, 1].set_title("Learning-rate schedule")
    for ax in axes.flat:
        ax.set_xlabel("Optimizer step")
        ax.grid(alpha=0.25)
        if ax.get_legend_handles_labels()[0]:
            ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(output / "learning_curves.png", dpi=PLOT_DPI)
    return fig


def evaluate_test(trainer, test_dataset, test_frame, majority, output):
    # Length grouping is useful for training. Prediction rows must follow test_frame.
    trainer.args.group_by_length = False
    result = trainer.predict(test_dataset, metric_key_prefix="test")
    if not np.array_equal(result.label_ids, test_dataset.labels):
        raise RuntimeError("Test predictions do not match the dataset row order")
    logits = result.predictions[0] if isinstance(result.predictions, tuple) else result.predictions
    probabilities = torch.softmax(torch.as_tensor(logits, dtype=torch.float32), dim=-1).numpy()
    predicted = probabilities.argmax(axis=-1)
    print("\nTEST: best checkpoint selected by validation macro-F1")
    print(classification_report(result.label_ids, predicted, labels=range(len(LABELS)),
                                target_names=LABELS, digits=4, zero_division=0))
    baseline = np.full(len(result.label_ids), LABELS.index(majority))
    baseline_f1 = precision_recall_fscore_support(result.label_ids, baseline,
                   labels=range(len(LABELS)), average="macro", zero_division=0)[2]
    write_json(output / "test_metrics.json", {**result.metrics,
        "majority_baseline_accuracy": accuracy_score(result.label_ids, baseline),
        "majority_baseline_macro_f1": baseline_f1})
    write_json(output / "test_classification_report.json", classification_report(
        result.label_ids, predicted, labels=range(len(LABELS)), target_names=LABELS,
        output_dict=True, zero_division=0))
    exported = test_frame.drop(columns="group").copy()
    exported["predicted_label"] = [LABELS[i] for i in predicted]
    for i, label in enumerate(LABELS):
        exported[f"p_{label}"] = probabilities[:, i]
    exported.to_csv(output / "test_predictions.csv", index=False, encoding=CSV_ENCODING)
    matrix = confusion_matrix(result.label_ids, predicted, labels=range(len(LABELS)))
    pd.DataFrame(matrix, index=LABELS, columns=LABELS).to_csv(output / "confusion_matrix.csv")
    fig, ax = plt.subplots(figsize=(6, 5))
    ConfusionMatrixDisplay(matrix, display_labels=LABELS).plot(ax=ax, cmap="Blues", colorbar=False)
    ax.set_title("Test: best validation checkpoint")
    fig.tight_layout()
    fig.savefig(output / "confusion_matrix.png", dpi=PLOT_DPI)


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dataset", type=Path, default=DATASET_PATH)
    parser.add_argument("--model", default=MODEL_PATH, help="Hugging Face model ID or local checkpoint")
    parser.add_argument("--output-root", type=Path, default=OUTPUT_ROOT)
    parser.add_argument("--run-name", default=RUN_NAME)
    parser.add_argument("--epochs", type=int, default=EPOCHS)
    parser.add_argument("--precision", choices=("auto", "bf16", "fp16", "fp32"), default=PRECISION)
    parser.add_argument("--resume-from-checkpoint", default=RESUME_FROM_CHECKPOINT)
    parser.add_argument("--show-plots", action="store_true", default=SHOW_PLOTS)
    options = parser.parse_args()
    if options.epochs < 1:
        parser.error("--epochs must be positive")
    return options


def main():
    options = parse_args()
    set_seed(SEED)
    if EVAL_SAVE_STRATEGY not in {"epoch", "steps"}:
        raise ValueError("EVAL_SAVE_STRATEGY must be epoch or steps")
    output = options.output_root / (options.run_name or datetime.now().strftime("finbert_%Y%m%d_%H%M%S_%f"))
    if output.exists() and any(output.iterdir()) and options.resume_from_checkpoint is None:
        raise ValueError(f"Output directory is not empty: {output}; change RUN_NAME")
    splits = load_and_split(options.dataset)
    output.mkdir(parents=True, exist_ok=True)
    config = {k: v for k, v in globals().items() if k.isupper() and not k.startswith("_")}
    config.update(
        DATASET_PATH=options.dataset.resolve(), MODEL_PATH=options.model, OUTPUT_ROOT=output.parent,
        RUN_NAME=output.name, EPOCHS=options.epochs, PRECISION=options.precision,
        RESUME_FROM_CHECKPOINT=options.resume_from_checkpoint, SHOW_PLOTS=options.show_plots,
        GROUP_BY_LENGTH=True,
    )
    write_json(output / "run_config.json", config)
    write_json(output / "versions.json", {"torch": torch.__version__,
                                         "transformers": transformers.__version__})
    print(f"Output: {output}")
    for name, part in splits.items():
        part.to_csv(output / f"{name}_split.csv", index=False, encoding=CSV_ENCODING)
        print(f"{name}: {len(part)} | {part[LABEL_COLUMN].value_counts().to_dict()}")
    print("Random grouped split; no publication dates are available in this CSV.")

    tokenizer = AutoTokenizer.from_pretrained(options.model)
    if MAX_LENGTH > tokenizer.model_max_length:
        raise ValueError("MAX_LENGTH exceeds tokenizer limit")
    # Measure true truncation on TRAIN; never use test metrics for model selection.
    lengths = []
    texts = splits["train"][TEXT_COLUMN].tolist()
    for start in range(0, len(texts), TOKENIZATION_BATCH_SIZE):
        batch = tokenizer(texts[start:start + TOKENIZATION_BATCH_SIZE],
                          truncation=False, verbose=False)
        lengths.extend(map(len, batch["input_ids"]))
    print(f"Train texts truncated at {MAX_LENGTH} tokens: "
          f"{np.mean(np.asarray(lengths) > MAX_LENGTH):.2%}")
    datasets = {name: NewsDataset(part, tokenizer) for name, part in splits.items()}
    model = BertForSequenceClassification.from_pretrained(
        options.model, num_labels=len(LABELS),
        id2label={i: label for i, label in enumerate(LABELS)},
        label2id={label: i for i, label in enumerate(LABELS)},
        ignore_mismatched_sizes=True,
    )
    if model.config.model_type != "bert":
        raise ValueError("This script expects a BERT/FinBERT checkpoint")
    if MAX_LENGTH > model.config.max_position_embeddings:
        raise ValueError("MAX_LENGTH exceeds model positional embedding limit")
    # Replace old sentiment semantics even when the checkpoint also has 3 labels.
    torch.nn.init.normal_(model.classifier.weight, mean=0.0,
                          std=model.config.initializer_range)
    torch.nn.init.zeros_(model.classifier.bias)
    for parameter in model.parameters():
        parameter.requires_grad_(True)
    print(f"Trainable parameters: {sum(p.numel() for p in model.parameters() if p.requires_grad):,}")
    cuda = torch.cuda.is_available()
    mps = torch.backends.mps.is_available()
    precision = options.precision
    if precision == "auto":
        precision = "bf16" if cuda and torch.cuda.is_bf16_supported() else ("fp16" if cuda else "fp32")
    if not (cuda or mps) and precision != "fp32":
        raise ValueError("Use --precision fp32 on CPU")
    if cuda and precision == "bf16" and not torch.cuda.is_bf16_supported():
        raise ValueError("This GPU does not support bf16; choose fp16/fp32")
    args = TrainingArguments(
        output_dir=str(output / "checkpoints"),
        num_train_epochs=options.epochs, learning_rate=LEARNING_RATE,
        per_device_train_batch_size=TRAIN_BATCH_SIZE,
        per_device_eval_batch_size=EVAL_BATCH_SIZE,
        gradient_accumulation_steps=GRADIENT_ACCUMULATION_STEPS,
        weight_decay=WEIGHT_DECAY, warmup_ratio=WARMUP_RATIO,
        lr_scheduler_type=LR_SCHEDULER, optim=OPTIMIZER,
        adam_beta1=ADAM_BETA1, adam_beta2=ADAM_BETA2, adam_epsilon=ADAM_EPSILON,
        max_grad_norm=MAX_GRAD_NORM,
        fp16=precision == "fp16", bf16=precision == "bf16",
        gradient_checkpointing=GRADIENT_CHECKPOINTING,
        eval_strategy=EVAL_SAVE_STRATEGY, save_strategy=EVAL_SAVE_STRATEGY,
        eval_steps=EVAL_SAVE_STEPS, save_steps=EVAL_SAVE_STEPS,
        logging_strategy="steps", logging_steps=LOGGING_STEPS, logging_first_step=True,
        load_best_model_at_end=True, metric_for_best_model="macro_f1",
        greater_is_better=True, save_total_limit=SAVE_TOTAL_LIMIT,
        seed=SEED, data_seed=SEED, full_determinism=FULL_DETERMINISM,
        dataloader_num_workers=NUM_WORKERS, dataloader_pin_memory=cuda,
        group_by_length=True,
        report_to="none", disable_tqdm=not sys.stderr.isatty(),
    )
    print(f"Device: {args.device} | precision: {precision}", flush=True)
    trainer_kwargs = dict(
        model=model, args=args, train_dataset=datasets["train"],
        eval_dataset=datasets["validation"], compute_metrics=compute_metrics,
        data_collator=DataCollatorWithPadding(tokenizer),
        callbacks=[MetricsLogger(output), EarlyStoppingCallback(
            early_stopping_patience=EARLY_STOPPING_PATIENCE,
            early_stopping_threshold=EARLY_STOPPING_THRESHOLD)],
    )
    tokenizer_arg = "processing_class" if "processing_class" in inspect.signature(Trainer.__init__).parameters else "tokenizer"
    trainer_kwargs[tokenizer_arg] = tokenizer
    if CLASS_WEIGHTS:
        counts = splits["train"][LABEL_COLUMN].value_counts().reindex(LABELS)
        weights = torch.tensor(len(splits["train"]) / (len(LABELS) * counts.to_numpy()), dtype=torch.float32)
        print(f"Class weights: {dict(zip(LABELS, weights.tolist()))}")
        trainer = WeightedTrainer(**trainer_kwargs, class_weights=weights)
    else:
        trainer = Trainer(**trainer_kwargs)
    try:
        trainer.train(resume_from_checkpoint=options.resume_from_checkpoint)
    except KeyboardInterrupt:
        trainer.save_model(str(output / "interrupted_model"))
        tokenizer.save_pretrained(output / "interrupted_model")
        print("Interrupted weights saved. Resume TRAINING from an epoch/step checkpoint,")
        print("not from interrupted_model (it contains weights/tokenizer only).")
        return
    finally:
        # Also retain useful curves if training fails or is interrupted.
        if trainer.state.log_history:
            plot_history(trainer.state.log_history, output)

    best_dir = output / "best_model"
    trainer.save_model(str(best_dir))
    tokenizer.save_pretrained(best_dir)
    write_json(output / "best_checkpoint.json", {
        "checkpoint": trainer.state.best_model_checkpoint,
        "validation_macro_f1": trainer.state.best_metric,
    })
    majority = splits["train"][LABEL_COLUMN].mode().iat[0]
    evaluate_test(trainer, datasets["test"], splits["test"], majority, output)
    print(f"\nBest model: {best_dir}\nCurves and metrics: {output}")
    if options.show_plots:
        plt.show()
    else:
        plt.close("all")


if __name__ == "__main__":
    main()
