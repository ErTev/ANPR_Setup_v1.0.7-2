"""Temporal exact-plate voting per track ID.

Reads are sorted by confidence and only the best ``top_k`` candidates vote.
The most frequent exact plate wins; equal counts are resolved by the summed
confidence of each plate. A multi-read vote needs at least two matching reads.
"""

# Aynı araçtan gelen birden çok OCR sonucunu oylayarak kararlı sonuç üretir.
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass


@dataclass(slots=True)
# zamansal OCR oylaması içinde kullanılan _TrackHistory veri veya işlem bileşenidir.
class _TrackHistory:
    reads: deque[tuple[str, float]]
    confirmed: str | None = None


# zamansal OCR oylaması içinde kullanılan TemporalVoter veri veya işlem bileşenidir.
class TemporalVoter:
    # zamansal OCR oylaması bileşeninin başlangıç ayarlarını ve çalışma durumunu oluşturur.
    def __init__(
        self,
        *,
        window: int = 8,
        min_dwell: int = 5,
        top_k: int = 3,
    ) -> None:
        self._window = 0
        self._min_dwell = 0
        self._top_k = 0
        self._tracks: dict[int, _TrackHistory] = defaultdict(self._new_history)
        self.configure(window=window, min_dwell=min_dwell, top_k=top_k)

    def configure(self, *, window: int, min_dwell: int, top_k: int) -> None:
        """Apply the July temporal-voting thresholds dynamically."""
        if window < min_dwell:
            raise ValueError("window must be >= min_dwell")
        if min_dwell < 1:
            raise ValueError("min_dwell must be >= 1")
        if not 1 <= top_k <= min_dwell:
            raise ValueError("top_k must be between 1 and min_dwell")
        if (
            window == self._window
            and min_dwell == self._min_dwell
            and top_k == self._top_k
        ):
            return

        old_tracks = dict(self._tracks)
        self._window = window
        self._min_dwell = min_dwell
        self._top_k = top_k
        self._tracks = defaultdict(self._new_history)
        for track_id, history in old_tracks.items():
            self._tracks[track_id] = _TrackHistory(
                reads=deque(history.reads, maxlen=self._window)
            )

    # zamansal OCR oylaması içindeki bu yardımcı adımı yürütür.
    def _new_history(self) -> _TrackHistory:
        return _TrackHistory(reads=deque(maxlen=self._window))

    # zamansal OCR oylaması için bu işlemi yürütür.
    def observe(self, track_id: int, text: str, confidence: float) -> str | None:
        """Record one read. Returns the confirmed plate when dwell ≥ min_dwell."""
        h = self._tracks[track_id]
        h.reads.append((text, confidence))
        if len(h.reads) < self._min_dwell:
            return None
        h.confirmed = _vote(h.reads, top_k=self._top_k)
        return h.confirmed

    # zamansal OCR oylaması için bu işlemi yürütür.
    def confirmed_for(self, track_id: int) -> str | None:
        h = self._tracks.get(track_id)
        return h.confirmed if h else None

    # zamansal OCR oylaması için bu işlemi yürütür.
    def forget(self, track_id: int) -> None:
        self._tracks.pop(track_id, None)


# zamansal OCR oylaması içindeki bu yardımcı adımı yürütür.
def _vote(reads: deque[tuple[str, float]], *, top_k: int) -> str | None:
    top = sorted(reads, key=lambda r: r[1], reverse=True)[:top_k]
    if not top:
        return None

    counts: dict[str, int] = defaultdict(int)
    confidence_totals: dict[str, float] = defaultdict(float)
    for text, confidence in top:
        counts[text] += 1
        confidence_totals[text] += confidence

    winner = max(
        counts,
        key=lambda plate: (counts[plate], confidence_totals[plate]),
    )
    minimum_support = 1 if top_k == 1 else 2
    return winner if counts[winner] >= minimum_support else None
