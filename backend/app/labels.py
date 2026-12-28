"""Labels: which shelf an item is on inside the one library (docs/architecture.md).

hmart and hmfood were separate deployments of this software; since 6.44.0
they are the `art` and `food` labels of HMfoto. The
words are the profile's (`profiles.labels`), an item carries at most one, and
every writer goes through `apply` so the single edit, the bulk edit and HMC's
routing cannot disagree about what a label is.

A label in the profile's `ocr_labels` is READ FOR TEXT whatever the OCR
switch: labelling an item Food queues a text pass over Food items still
without words (`queue_reads`).
"""
from typing import Iterable, Optional

from app import ocr_settings, profiles


def parse(value: Optional[str]) -> Optional[str]:
    """A label as sent: "" clears (None), a word not in the profile is ValueError."""
    word = (value or "").strip().lower()
    if not word:
        return None
    if word not in profiles.labels():
        raise ValueError(f"label must be one of {', '.join(profiles.labels()) or 'none'}")
    return word


def apply(meme, label: Optional[str]) -> bool:
    """Put `meme` on `label` (already parsed). True when that changed it."""
    if meme.label == label:
        return False
    meme.label = label
    return True


async def queue_reads(db, labels: Iterable[Optional[str]], created_by=None) -> bool:
    """Queue a text pass for each label that is read for text, when HMC has a
    reader. The caller commits and calls `jobs.wake()`. True when one was queued."""
    queued = False
    for label in {l for l in labels if profiles.reads_text(l)}:
        if ocr_settings.model(label):
            queued = bool(await ocr_settings.queue_backfill(db, created_by, label)) or queued
    return queued
