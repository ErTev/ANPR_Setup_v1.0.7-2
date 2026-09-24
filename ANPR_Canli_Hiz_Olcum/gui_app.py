from __future__ import annotations

import queue
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any

import cv2
from PIL import Image, ImageTk

from app import LiveMetrics, load_settings, parse_source, raw_to_box


BG = "#0b1220"
CARD = "#121d30"
CARD_2 = "#17243a"
TEXT = "#edf4ff"
MUTED = "#91a4bf"
CYAN = "#24d6e8"
GREEN = "#43e08d"
RED = "#ff657a"
YELLOW = "#ffc857"


class AnprBenchmarkGui:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.settings = load_settings()
        self.stop_event = threading.Event()
        self.reset_event = threading.Event()
        self.worker: threading.Thread | None = None
        self.events: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=4)
        self.photo: ImageTk.PhotoImage | None = None
        self.running = False

        root.title("ANPR Canlı Model Hız Ölçümü")
        root.geometry("1440x880")
        root.minsize(1080, 720)
        root.configure(bg=BG)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self._build_styles()
        self._build_ui()
        self._clear_metrics()
        self.root.after(50, self._poll_events)

    def _build_styles(self) -> None:
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("TEntry", fieldbackground="#0d1727", foreground=TEXT, padding=9)
        style.configure("TCombobox", fieldbackground="#0d1727", foreground=TEXT, padding=8)
        style.configure("Start.TButton", background=GREEN, foreground="#06130d", padding=(18, 10), font=("Segoe UI", 10, "bold"))
        style.map("Start.TButton", background=[("active", "#6aeba6"), ("disabled", "#29483a")])
        style.configure("Stop.TButton", background=RED, foreground="white", padding=(18, 10), font=("Segoe UI", 10, "bold"))
        style.map("Stop.TButton", background=[("active", "#ff8191"), ("disabled", "#482932")])
        style.configure("Reset.TButton", background="#263650", foreground=TEXT, padding=(18, 10), font=("Segoe UI", 10, "bold"))

    def _label(self, parent: tk.Widget, text: str, size: int = 10, color: str = TEXT, bold: bool = False, **kwargs: Any) -> tk.Label:
        return tk.Label(parent, text=text, bg=kwargs.pop("bg", parent.cget("bg")), fg=color, font=("Segoe UI", size, "bold" if bold else "normal"), **kwargs)

    def _build_ui(self) -> None:
        header = tk.Frame(self.root, bg=BG, padx=26, pady=18)
        header.pack(fill="x")
        title_box = tk.Frame(header, bg=BG)
        title_box.pack(side="left")
        self._label(title_box, "ANPR CANLI HIZ ÖLÇÜMÜ", 20, TEXT, True).pack(anchor="w")
        self._label(title_box, "Cooldown yok • Kare atlama yok • Ana sistemden bağımsız", 10, MUTED).pack(anchor="w", pady=(4, 0))
        self.status_badge = self._label(header, "●  HAZIR", 10, MUTED, True, bg=CARD, padx=14, pady=8)
        self.status_badge.pack(side="right")

        controls = tk.Frame(self.root, bg=CARD, padx=20, pady=16)
        controls.pack(fill="x", padx=26, pady=(0, 16))
        source_box = tk.Frame(controls, bg=CARD)
        source_box.pack(side="left", fill="x", expand=True)
        self._label(source_box, "KAMERA KAYNAĞI", 9, MUTED, True).pack(anchor="w")
        source_row = tk.Frame(source_box, bg=CARD)
        source_row.pack(fill="x", pady=(6, 0))
        self.source_var = tk.StringVar(value=str(self.settings["camera_source"]))
        self.source_entry = ttk.Entry(source_row, textvariable=self.source_var, width=62)
        self.source_entry.pack(side="left", fill="x", expand=True)
        self._label(source_row, "USB için 0, 1… veya RTSP adresi", 9, MUTED).pack(side="left", padx=12)

        buttons = tk.Frame(controls, bg=CARD)
        buttons.pack(side="right", padx=(22, 0), pady=(18, 0))
        self.start_button = ttk.Button(buttons, text="▶  BAŞLAT", style="Start.TButton", command=self.start)
        self.start_button.pack(side="left", padx=4)
        self.stop_button = ttk.Button(buttons, text="■  DURDUR", style="Stop.TButton", command=self.stop, state="disabled")
        self.stop_button.pack(side="left", padx=4)
        ttk.Button(buttons, text="↻  SIFIRLA", style="Reset.TButton", command=self.reset).pack(side="left", padx=4)

        content = tk.Frame(self.root, bg=BG, padx=26)
        content.pack(fill="both", expand=True)
        self.video_card = tk.Frame(content, bg="#050a12", highlightbackground="#253650", highlightthickness=1)
        self.video_card.pack(side="left", fill="both", expand=True, padx=(0, 16))
        self.video_label = tk.Label(self.video_card, bg="#050a12", fg=MUTED, text="Kamera görüntüsü için BAŞLAT düğmesine basın", font=("Segoe UI", 13))
        self.video_label.pack(fill="both", expand=True)

        sidebar = tk.Frame(content, bg=BG, width=390)
        sidebar.pack(side="right", fill="y")
        sidebar.pack_propagate(False)
        self.detector_values = self._metric_card(sidebar, "PLAKA TESPİT MODELİ", CYAN, [
            ("Canlı hız", "detector_live_fps", "kare/sn"),
            ("Model kapasitesi", "detector_model_fps", "kare/sn"),
            ("Bulunan", "detections_per_second", "tespit/sn"),
            ("Ort. gecikme", "detector_avg_ms", "ms"),
            ("P95 gecikme", "detector_p95_ms", "ms"),
            ("Toplam", "detector_total", "kare / tespit"),
        ])
        self.ocr_values = self._metric_card(sidebar, "OCR MODELİ", GREEN, [
            ("Canlı hız", "ocr_live_fps", "kırpım/sn"),
            ("Model kapasitesi", "ocr_model_fps", "kırpım/sn"),
            ("Başarılı", "successful_ocr_per_second", "okuma/sn"),
            ("Ort. gecikme", "ocr_avg_ms", "ms"),
            ("P95 gecikme", "ocr_p95_ms", "ms"),
            ("Toplam", "ocr_total", "işlem / başarılı"),
        ])
        model_card = tk.Frame(sidebar, bg=CARD, padx=16, pady=13)
        model_card.pack(fill="x", pady=(12, 0))
        self._label(model_card, "KULLANILAN MODELLER", 9, MUTED, True).pack(anchor="w")
        self._label(model_card, str(self.settings["detector_model"]), 9, CYAN, bg=CARD, wraplength=350, justify="left").pack(anchor="w", pady=(8, 2))
        self._label(model_card, str(self.settings["ocr_model"]), 9, GREEN, bg=CARD, wraplength=350, justify="left").pack(anchor="w")

        footer = tk.Frame(self.root, bg=BG, padx=26, pady=12)
        footer.pack(fill="x")
        self.elapsed_label = self._label(footer, "Ölçüm süresi: 0.0 sn", 10, MUTED)
        self.elapsed_label.pack(side="left")
        self.last_plate_label = self._label(footer, "Son OCR: —", 11, YELLOW, True)
        self.last_plate_label.pack(side="right")

    def _metric_card(self, parent: tk.Widget, title: str, accent: str, rows: list[tuple[str, str, str]]) -> dict[str, tk.Label]:
        card = tk.Frame(parent, bg=CARD, padx=16, pady=14)
        card.pack(fill="x", pady=(0, 12))
        tk.Frame(card, bg=accent, height=3).pack(fill="x", pady=(0, 12))
        self._label(card, title, 12, accent, True).pack(anchor="w", pady=(0, 8))
        values: dict[str, tk.Label] = {}
        for label, key, unit in rows:
            row = tk.Frame(card, bg=CARD_2, padx=11, pady=7)
            row.pack(fill="x", pady=2)
            self._label(row, label, 9, MUTED, bg=CARD_2).pack(side="left")
            value = self._label(row, f"0.0 {unit}", 10, TEXT, True, bg=CARD_2)
            value.pack(side="right")
            values[key] = value
        return values

    def _set_status(self, text: str, color: str) -> None:
        self.status_badge.configure(text=text, fg=color)

    def start(self) -> None:
        if self.running:
            return
        source_text = self.source_var.get().strip()
        if not source_text:
            messagebox.showwarning("Kamera kaynağı", "USB kamera numarası veya RTSP adresi girin.")
            return
        self.running = True
        self.stop_event.clear()
        self.reset_event.clear()
        self.start_button.configure(state="disabled")
        self.stop_button.configure(state="normal")
        self.source_entry.configure(state="disabled")
        self._set_status("●  MODELLER YÜKLENİYOR", YELLOW)
        self.worker = threading.Thread(target=self._worker, args=(parse_source(source_text),), daemon=True)
        self.worker.start()

    def stop(self) -> None:
        self.stop_event.set()
        self._set_status("●  DURDURULUYOR", YELLOW)

    def reset(self) -> None:
        self.reset_event.set()
        self._clear_metrics()

    def close(self) -> None:
        self.stop_event.set()
        self.root.after(100, self.root.destroy)

    def _put_event(self, kind: str, payload: Any) -> None:
        try:
            self.events.put_nowait((kind, payload))
        except queue.Full:
            try:
                self.events.get_nowait()
            except queue.Empty:
                pass
            try:
                self.events.put_nowait((kind, payload))
            except queue.Full:
                pass

    def _worker(self, source: int | str) -> None:
        capture: cv2.VideoCapture | None = None
        try:
            from fast_alpr.default_detector import LicensePlateDetector
            from fast_plate_ocr import LicensePlateRecognizer

            detector = LicensePlateDetector(
                detection_model=self.settings["detector_model"],
                conf_thresh=float(self.settings["confidence_threshold"]),
            )
            reader = LicensePlateRecognizer(
                hub_ocr_model=self.settings["ocr_model"],
                device=self.settings["ocr_device"],
            )
            capture = cv2.VideoCapture(source)
            capture.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            if not capture.isOpened():
                raise RuntimeError(f"Kamera açılamadı: {source}")
            self._put_event("status", ("●  CANLI ÖLÇÜM", GREEN))
            metrics = LiveMetrics()

            while not self.stop_event.is_set():
                if self.reset_event.is_set():
                    metrics = LiveMetrics()
                    self.reset_event.clear()
                ok, frame = capture.read()
                if not ok or frame is None:
                    time.sleep(0.04)
                    continue

                started = time.perf_counter()
                detections = detector.predict(frame)
                elapsed = time.perf_counter() - started
                if detections and isinstance(detections[0], list):
                    detections = detections[0]
                now = time.perf_counter()
                metrics.record_detector(elapsed, len(detections), now)
                height, width = frame.shape[:2]
                last_text = ""

                for raw in detections:
                    x1, y1, x2, y2, confidence = raw_to_box(raw, width, height)
                    if x2 <= x1 or y2 <= y1:
                        continue
                    crop = frame[y1:y2, x1:x2]
                    started = time.perf_counter()
                    results = reader.run(crop, return_confidence=True)
                    elapsed = time.perf_counter() - started
                    text = str(results[0].plate).strip() if results and results[0].plate else ""
                    metrics.record_ocr(elapsed, bool(text), time.perf_counter())
                    if text:
                        last_text = text
                    cv2.rectangle(frame, (x1, y1), (x2, y2), (67, 224, 141), 2)
                    cv2.putText(frame, f"{text or 'OCR yok'}  {confidence:.2f}", (x1, max(22, y1 - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.65, (67, 224, 141), 2, cv2.LINE_AA)

                self._put_event("frame", (frame, metrics.snapshot(time.perf_counter()), last_text))
        except Exception as exc:
            self._put_event("error", str(exc))
        finally:
            if capture is not None:
                capture.release()
            self._put_event("stopped", None)

    def _poll_events(self) -> None:
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "frame":
                    frame, snapshot, last_text = payload
                    self._show_frame(frame)
                    self._show_metrics(snapshot)
                    if last_text:
                        self.last_plate_label.configure(text=f"Son OCR: {last_text}")
                elif kind == "status":
                    self._set_status(*payload)
                elif kind == "error":
                    messagebox.showerror("ANPR hız ölçümü", payload)
                elif kind == "stopped":
                    self.running = False
                    self.start_button.configure(state="normal")
                    self.stop_button.configure(state="disabled")
                    self.source_entry.configure(state="normal")
                    self._set_status("●  DURDU", MUTED)
        except queue.Empty:
            pass
        self.root.after(50, self._poll_events)

    def _show_frame(self, frame: Any) -> None:
        available_w = max(self.video_label.winfo_width(), 640)
        available_h = max(self.video_label.winfo_height(), 420)
        h, w = frame.shape[:2]
        scale = min(available_w / w, available_h / h)
        resized = cv2.resize(frame, (max(1, int(w * scale)), max(1, int(h * scale))))
        rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB)
        self.photo = ImageTk.PhotoImage(Image.fromarray(rgb))
        self.video_label.configure(image=self.photo, text="")

    def _show_metrics(self, data: dict[str, float | int]) -> None:
        units = {
            "detector_live_fps": "kare/sn", "detector_model_fps": "kare/sn",
            "detections_per_second": "tespit/sn", "detector_avg_ms": "ms", "detector_p95_ms": "ms",
            "ocr_live_fps": "kırpım/sn", "ocr_model_fps": "kırpım/sn",
            "successful_ocr_per_second": "okuma/sn", "ocr_avg_ms": "ms", "ocr_p95_ms": "ms",
        }
        for key, label in {**self.detector_values, **self.ocr_values}.items():
            if key == "detector_total":
                label.configure(text=f"{data['detector_calls']} / {data['detection_count']}")
            elif key == "ocr_total":
                label.configure(text=f"{data['ocr_calls']} / {data['successful_ocr']}")
            else:
                label.configure(text=f"{float(data[key]):.1f} {units[key]}")
        self.elapsed_label.configure(text=f"Ölçüm süresi: {float(data['elapsed']):.1f} sn")

    def _clear_metrics(self) -> None:
        for key, label in {**getattr(self, "detector_values", {}), **getattr(self, "ocr_values", {})}.items():
            label.configure(text="0 / 0" if key.endswith("total") else "0.0")
        if hasattr(self, "elapsed_label"):
            self.elapsed_label.configure(text="Ölçüm süresi: 0.0 sn")
            self.last_plate_label.configure(text="Son OCR: —")


def main() -> None:
    root = tk.Tk()
    AnprBenchmarkGui(root)
    root.mainloop()


if __name__ == "__main__":
    main()
