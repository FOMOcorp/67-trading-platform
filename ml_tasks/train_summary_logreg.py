# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "joblib>=1.4,<2",
#     "numpy>=1.26,<3",
#     "pandas>=2.2,<3",
#     "scikit-learn>=1.5,<2",
#     "torch>=2.6,<3",
#     "transformers>=4.57,<5",
# ]
# ///
"""Train BTCUSDT up/down logistic regression on frozen FinBERT summary vectors.

Run from the repository with:
    uv run ml_tasks/train_summary_logreg.py --horizon-minutes 60

The summary window (1h by default) looks backward from each snapshot. The
prediction horizon looks forward and is independent of the summary window.
Both prices must be closes at the exact requested UTC boundaries. Flat moves,
missing prices, and snapshots without a usable summary are excluded. This is a
retrospective evaluation that assumes each summary's inputs end at its window
boundary. The summary generation delay is outside the experiment.
"""

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import torch
from sklearn.dummy import DummyClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    balanced_accuracy_score,
    confusion_matrix,
    f1_score,
    roc_auc_score,
)
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from transformers import AutoModel, AutoTokenizer


DATA = Path(__file__).resolve().parents[1] / "data"
FINBERT = "ProsusAI/finbert"
FINBERT_REVISION = "0bc2ac10dda6929bcb1f77ccc43c7ec5c424f031"
SUMMARY_COLUMNS = {"1h": "summary_detail_1h", "4h": "summary_context_4h"}


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--summaries", type=Path, default=DATA / "snapshot_summaries.csv")
    parser.add_argument("--prices", type=Path, default=DATA / "BTCUSDT_dataset_1m.csv")
    parser.add_argument("--summary-window", choices=SUMMARY_COLUMNS, default="1h")
    parser.add_argument("--horizon-minutes", type=positive_int, default=60)
    parser.add_argument("--test-fraction", type=float, default=0.20)
    parser.add_argument("--model", default=FINBERT, help="Hugging Face model ID or local encoder directory")
    parser.add_argument("--revision", help="Hugging Face model revision")
    parser.add_argument("--device", choices=["auto", "cpu", "mps", "cuda"], default="auto")
    parser.add_argument("--batch-size", type=positive_int, default=32)
    parser.add_argument("--max-length", type=positive_int, default=384)
    parser.add_argument("--limit", type=positive_int, help="Use only the last N labeled rows for a quick run")
    parser.add_argument("--output-dir", type=Path, default=DATA / "summary_logreg",
                        help="Directory under which to save a new run")
    args = parser.parse_args()
    if not 0 < args.test_fraction < 1:
        parser.error("--test-fraction must be between 0 and 1")
    if args.revision is None and args.model == FINBERT:
        args.revision = FINBERT_REVISION
    return args


def load_examples(args):
    text_column = SUMMARY_COLUMNS[args.summary_window]
    status_column = f"{text_column}_status"
    window_end = f"window_end_{args.summary_window}"
    summaries = pd.read_csv(
        args.summaries,
        usecols=["snapshot_time", window_end, text_column, status_column],
        encoding="utf-8-sig",
    )
    summaries = summaries.loc[summaries[status_column].eq("ok")].copy()
    summaries["text"] = summaries[text_column].fillna("").str.strip()
    summaries = summaries.loc[summaries["text"].ne("")].copy()
    summaries["snapshot_time"] = pd.to_datetime(summaries["snapshot_time"], utc=True, format="ISO8601")
    end = pd.to_datetime(summaries[window_end], utc=True, format="ISO8601")
    if summaries["snapshot_time"].isna().any() or not end.eq(summaries["snapshot_time"]).all():
        raise ValueError(f"{window_end} must equal snapshot_time for each usable summary")
    if summaries["snapshot_time"].duplicated().any():
        raise ValueError("Duplicate usable snapshot_time in summary CSV")
    examples = summaries[["snapshot_time", "text"]].sort_values("snapshot_time").reset_index(drop=True)

    prices = pd.read_csv(args.prices, usecols=["available_at", "close"], dtype={"available_at": "int64"})
    close_times = pd.to_datetime(prices["available_at"], unit="ms", utc=True)
    if close_times.duplicated().any():
        raise ValueError("Duplicate available_at in price CSV. Supply prices for a single market.")
    close = pd.Series(prices["close"].to_numpy(dtype=float), index=close_times)
    close = close.loc[np.isfinite(close) & close.gt(0)]
    examples["target_time"] = examples["snapshot_time"] + pd.offsets.Minute(args.horizon_minutes)
    examples["close_at_snapshot"] = examples["snapshot_time"].map(close)
    examples["close_at_target"] = examples["target_time"].map(close)
    examples = examples.dropna(subset=["close_at_snapshot", "close_at_target"])
    examples = examples.loc[examples["close_at_target"].ne(examples["close_at_snapshot"])].copy()
    examples["return_pct"] = 100 * (examples["close_at_target"] / examples["close_at_snapshot"] - 1)
    examples["actual_up"] = examples["close_at_target"].gt(examples["close_at_snapshot"]).astype(int)
    return examples.tail(args.limit).reset_index(drop=True) if args.limit else examples.reset_index(drop=True)


def split_examples(examples, test_fraction):
    cut = int(len(examples) * (1 - test_fraction))
    if not 0 < cut < len(examples):
        raise ValueError("Too few labeled examples for a chronological split")
    test = examples.iloc[cut:].copy()
    train = examples.iloc[:cut]
    train = train.loc[train["target_time"].lt(test["snapshot_time"].iloc[0])].copy()
    if train["actual_up"].nunique() != 2 or test["actual_up"].nunique() != 2:
        raise ValueError("Choose a period with both directions in the training and test sets")
    return train, test


def select_device(requested):
    if requested != "auto":
        return torch.device(requested)
    if torch.cuda.is_available():
        return torch.device("cuda")
    if torch.backends.mps.is_available():
        return torch.device("mps")
    return torch.device("cpu")


@torch.inference_mode()
def encode(texts, tokenizer, encoder, device, batch_size, max_length):
    # Batches of similar lengths spend less compute on padding.
    order = np.argsort([len(text) for text in texts], kind="stable")
    vectors = np.empty((len(texts), encoder.config.hidden_size), dtype=np.float32)
    for batch_number, start in enumerate(range(0, len(texts), batch_size), start=1):
        indices = order[start:start + batch_size]
        tokens = tokenizer(
            [texts[index] for index in indices],
            padding=True,
            truncation=True,
            max_length=max_length,
            pad_to_multiple_of=16 if max_length % 16 == 0 else None,
            return_tensors="pt",
        ).to(device)
        hidden = encoder(**tokens).last_hidden_state.float()
        mask = tokens["attention_mask"].unsqueeze(-1)
        pooled = (hidden * mask).sum(dim=1) / mask.sum(dim=1)
        vectors[indices] = pooled.cpu().numpy()
        if batch_number == 1 or batch_number % 25 == 0 or start + batch_size >= len(texts):
            print(f"Encoded {min(start + batch_size, len(texts)):,}/{len(texts):,} summaries", flush=True)
    return vectors


def scores(classifier, features, actual):
    predicted = classifier.predict(features)
    probability_up = classifier.predict_proba(features)[:, 1]
    return {
        "accuracy": accuracy_score(actual, predicted),
        "balanced_accuracy": balanced_accuracy_score(actual, predicted),
        "f1_up": f1_score(actual, predicted, zero_division=0),
        "roc_auc": roc_auc_score(actual, probability_up),
        "confusion_matrix_down_up": confusion_matrix(actual, predicted, labels=[0, 1]).tolist(),
    }, predicted, probability_up


def main():
    args = parse_args()
    examples = load_examples(args)
    train, test = split_examples(examples, args.test_fraction)
    device = select_device(args.device)
    print(f"Train {len(train):,}, test {len(test):,}, device {device}", flush=True)

    if device.type == "cpu":
        torch.set_num_threads(min(torch.get_num_threads(), 6))
    dtype = torch.float32 if device.type == "cpu" else torch.float16
    tokenizer = AutoTokenizer.from_pretrained(args.model, revision=args.revision)
    encoder = AutoModel.from_pretrained(args.model, revision=args.revision, dtype=dtype)
    if not 2 <= args.max_length <= encoder.config.max_position_embeddings:
        raise ValueError(f"--max-length must be between 2 and {encoder.config.max_position_embeddings}")
    encoder.to(device).eval()
    texts = pd.concat([train["text"], test["text"]], ignore_index=True).tolist()
    features = encode(texts, tokenizer, encoder, device, args.batch_size, args.max_length)
    x_train, x_test = features[:len(train)], features[len(train):]
    y_train, y_test = train["actual_up"], test["actual_up"]

    classifier = make_pipeline(StandardScaler(), LogisticRegression(max_iter=1000))
    classifier.fit(x_train, y_train)
    baseline = DummyClassifier(strategy="most_frequent").fit(x_train, y_train)
    model_scores, predicted, probability_up = scores(classifier, x_test, y_test)
    baseline_scores, _, _ = scores(baseline, x_test, y_test)
    model_config = {
        "encoder": args.model,
        "revision": getattr(encoder.config, "_commit_hash", None) or args.revision,
        "pooling": "attention_mask_mean_last_hidden_state",
        "max_length": args.max_length,
        "encoder_dtype": str(dtype).removeprefix("torch."),
        "summary_window": args.summary_window,
        "summary_column": SUMMARY_COLUMNS[args.summary_window],
        "horizon_minutes": args.horizon_minutes,
        "labels": {0: "down", 1: "up"},
    }
    report = {
        **model_config,
        "train_rows": len(train),
        "test_rows": len(test),
        "purged_rows": len(examples) - len(train) - len(test),
        "train_start": train["snapshot_time"].iloc[0].isoformat(),
        "train_end": train["snapshot_time"].iloc[-1].isoformat(),
        "test_start": test["snapshot_time"].iloc[0].isoformat(),
        "test_end": test["snapshot_time"].iloc[-1].isoformat(),
        "device": str(device),
        "row_limit": args.limit,
        "logistic_regression": model_scores,
        "majority_baseline": baseline_scores,
    }
    output = args.output_dir / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    output.mkdir(parents=True)
    joblib.dump({"classifier": classifier, **model_config}, output / "model.joblib")
    test.drop(columns="text").assign(predicted_up=predicted, probability_up=probability_up).to_csv(
        output / "test_predictions.csv", index=False,
    )
    metrics = json.dumps(report, indent=2)
    (output / "metrics.json").write_text(metrics + "\n", encoding="utf-8")
    print(metrics)
    print(f"Results: {output}")


if __name__ == "__main__":
    main()
