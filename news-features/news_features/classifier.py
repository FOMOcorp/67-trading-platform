from pathlib import Path
from threading import Lock

import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer

MAX_LENGTH = 256
LABELS = frozenset({"bullish", "neutral", "bearish"})


class CryptoClassifier:
    def __init__(self, path: Path):
        self.lock = Lock()
        torch.set_num_threads(min(4, torch.get_num_threads()))
        self.tokenizer = AutoTokenizer.from_pretrained(path, local_files_only=True)
        self.model = AutoModelForSequenceClassification.from_pretrained(
            path, local_files_only=True, use_safetensors=True,
        ).eval()
        self.labels = self.model.config.id2label
        if len(self.labels) != len(LABELS) or set(self.labels.values()) != LABELS:
            raise ValueError("CryptoBERT must expose bullish, neutral and bearish labels")

    @torch.inference_mode()
    def predict(self, texts: list[str]) -> list[str]:
        with self.lock:
            tokens = self.tokenizer(
                texts, padding=True, truncation=True, max_length=MAX_LENGTH, return_tensors="pt",
            )
            ids = self.model(**tokens).logits.argmax(dim=-1).tolist()
        return [self.labels[label_id] for label_id in ids]
