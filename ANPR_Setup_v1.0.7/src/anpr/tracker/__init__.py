"""Multi-object trackers for ANPR streaming."""

# Kamera akışında araçları kareler arasında eşleştiren takip araçlarını paketler.

from anpr.tracker.iou import IoUTracker

__all__ = ["IoUTracker"]
