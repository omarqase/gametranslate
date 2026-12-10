# GameTranslate - OCR subtitles from games and translate them to Arabic
import os
import sys
import json
import time
import queue
import ctypes
import threading
import traceback
import re
import difflib
from pathlib import Path

import numpy as np
import tkinter as tk

# The packaged Windows app has no console stdout; prevent tqdm from writing to None.
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")

FROZEN = getattr(sys, "frozen", False)
BASE = Path(sys.executable).parent if FROZEN else Path(__file__).resolve().parent
DATA = Path(os.environ.get("APPDATA", str(BASE))) / "GameTranslate"
DATA.mkdir(parents=True, exist_ok=True)
CFG_PATH = DATA / "config.json"
LOG_PATH = DATA / "log_py.txt"

DEFAULTS = {
    "future_api_key": "",
    "model": "screen",
    "ocr_region": {"x": 0.0, "y": 0.62, "w": 1.0, "h": 0.38},
    "threads": 4,
    "vad_threshold": 0.01,
    "silence_ms": 250,
    "show_seconds": 6,
}


def log(msg):
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(time.strftime("%H:%M:%S ") + str(msg) + "\n")
    except Exception:
        pass


def load_cfg():
    cfg = dict(DEFAULTS)
    try:
        stored = json.loads(CFG_PATH.read_text(encoding="utf-8"))
        cfg["future_api_key"] = stored.get("future_api_key", "")
        cfg["model"] = "screen"
        cfg["ocr_region"] = stored.get("ocr_region", cfg["ocr_region"])
        adv = stored.get("advanced", {})
        cfg.update(adv)
        cfg["_advanced"] = adv
    except Exception:
        pass
    return cfg


def save_cfg(cfg):
    data = {"future_api_key": cfg.get("future_api_key", ""), "model": "screen", "ocr_region": cfg.get("ocr_region", DEFAULTS["ocr_region"])}
    if cfg.get("_advanced"):
        data["advanced"] = cfg["_advanced"]
    try:
        CFG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        log(f"save_cfg failed: {e}")


# ---------------- القاموس واكتشاف اللعبة ----------------
class Glossary:
    def __init__(self):
        data = None
        for p in (DATA / "glossary.json", BASE / "glossary.json"):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                break
            except Exception:
                continue
        data = data or {"general": {}, "games": {}}
        self.general = data.get("general", {})
        self.games = data.get("games", {})

    def for_exe(self, exe):
        exe = (exe or "").lower()
        name = "غير معروفة"
        terms = dict(self.general)
        for g, info in self.games.items():
            if exe in [e.lower() for e in info.get("exe", [])]:
                name = g
                terms.update(info.get("terms", {}))
        return name, terms


def foreground_exe():
    try:
        import psutil
        u = ctypes.windll.user32
        hwnd = u.GetForegroundWindow()
        pid = ctypes.c_ulong(0)
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return psutil.Process(pid.value).name()
    except Exception:
        return ""


# ---------------- الترجمة المحلية (OPUS-MT English -> Arabic) ----------------
class Translator:
    MODEL_REPO = "Unbakedcookie/live-translator-models"
    MODEL_FILE = "opus-mt-en-ar.zip"
    MODEL_REVISION = "50473df5681764ebdef107dd78f7d21da66c28a7"

    def __init__(self):
        self.cache = {}
        self.last = ""
        self.model = None
        self.source_spm = None
        self.target_spm = None
        self.last_metrics = {}

    def load(self):
        if self.model is not None:
            return

        load_started = time.perf_counter()
        import shutil
        import zipfile
        import ctranslate2
        from huggingface_hub import hf_hub_download
        from huggingface_hub.utils import disable_progress_bars
        disable_progress_bars()
        import sentencepiece as spm
        log(f"OPUS-MT imports ready in {time.perf_counter() - load_started:.2f}s")

        models_dir = DATA / "models"
        models_dir.mkdir(parents=True, exist_ok=True)
        model_dir = models_dir / "opus-mt-en-ar"
        model_bin = next(model_dir.rglob("model.bin"), None) if model_dir.exists() else None

        if model_bin is None:
            stage_started = time.perf_counter()
            archive = hf_hub_download(
                repo_id=self.MODEL_REPO,
                filename=self.MODEL_FILE,
                revision=self.MODEL_REVISION,
                cache_dir=str(DATA / "hf_cache"),
            )
            log(f"OPUS-MT archive download/cache ready in {time.perf_counter() - stage_started:.2f}s")
            stage_started = time.perf_counter()
            extract_dir = models_dir / "opus-mt-en-ar-extract"
            if extract_dir.exists():
                shutil.rmtree(extract_dir)
            extract_dir.mkdir(parents=True, exist_ok=True)

            with zipfile.ZipFile(archive, "r") as zf:
                root = extract_dir.resolve()
                for member in zf.infolist():
                    target = (extract_dir / member.filename).resolve()
                    if target != root and root not in target.parents:
                        raise RuntimeError("Invalid path inside translation model archive")
                zf.extractall(extract_dir)

            model_bin = next(extract_dir.rglob("model.bin"), None)
            if model_bin is None:
                raise RuntimeError("OPUS-MT archive does not contain model.bin")
            source_dir = model_bin.parent
            if model_dir.exists():
                shutil.rmtree(model_dir)
            shutil.move(str(source_dir), str(model_dir))
            shutil.rmtree(extract_dir, ignore_errors=True)
            model_bin = model_dir / "model.bin"
            log(f"OPUS-MT archive extraction/install in {time.perf_counter() - stage_started:.2f}s")
        else:
            log("OPUS-MT model files already extracted; skipping download/extraction")

        stage_started = time.perf_counter()
        required = ("config.json", "model.bin", "shared_vocabulary.json", "source.spm", "target.spm")
        missing = [name for name in required if not (model_dir / name).is_file()]
        if missing:
            raise RuntimeError("ملفات نموذج OPUS-MT ناقصة: " + ", ".join(missing))

        self.source_spm = spm.SentencePieceProcessor(model_file=str(model_dir / "source.spm"))
        self.target_spm = spm.SentencePieceProcessor(model_file=str(model_dir / "target.spm"))
        log(f"OPUS-MT SentencePiece ready in {time.perf_counter() - stage_started:.2f}s")
        stage_started = time.perf_counter()
        self.model = ctranslate2.Translator(
            str(model_dir),
            device="cpu",
            compute_type="int8",
            inter_threads=1,
            intra_threads=max(1, min(4, os.cpu_count() or 2)),
        )
        log(f"OPUS-MT CTranslate2 model initialized in {time.perf_counter() - stage_started:.2f}s")
        log(f"OPUS-MT total load time {time.perf_counter() - load_started:.2f}s")

    def translate(self, game, terms, text):
        ck = game + "|" + text
        if ck in self.cache:
            return self.cache[ck]

        if self.model is None or self.source_spm is None or self.target_spm is None:
            self.load()

        request_started = time.perf_counter()
        try:
            source_tokens = self.source_spm.encode(text, out_type=str) + ["</s>"]
            result = self.model.translate_batch(
                [source_tokens],
                beam_size=1,
                max_decoding_length=128,
            )
            target_tokens = result[0].hypotheses[0]
            out = self.target_spm.decode_pieces(target_tokens).strip()
        except Exception as e:
            raise RuntimeError(f"OPUS-MT local translation: {str(e)[:500]}") from e

        total_s = time.perf_counter() - request_started
        self.last_metrics = {"mode": "local-int8-cpu", "total_s": total_s}
        if not out:
            raise RuntimeError("نموذج OPUS-MT أعاد ترجمة فارغة")

        # Apply game glossary only when an English term remains untranslated.
        for source, target in sorted(terms.items(), key=lambda item: len(item[0]), reverse=True):
            pattern = re.compile(r"(?<![A-Za-z0-9_])" + re.escape(source) + r"(?![A-Za-z0-9_])", re.IGNORECASE)
            out = pattern.sub(target, out)

        self.cache[ck] = out
        if len(self.cache) > 300:
            self.cache.clear()
            self.cache[ck] = out
        self.last = text
        return out

# ---------------- المحرك ----------------
class Engine:
    def __init__(self, ui_q):
        self.ui_q = ui_q
        self.stop_ev = threading.Event()
        self.glossary = Glossary()

    def status(self, s):
        self.ui_q.put(("status", s))

    def start(self, cfg):
        self.stop_ev = threading.Event()
        threading.Thread(target=self._run, args=(cfg, self.stop_ev), daemon=True).start()

    def stop(self):
        self.stop_ev.set()

    def _translator_thread(self, cfg, ev, tq, ready_event):
        show = cfg["show_seconds"]
        tr = Translator()
        self.status("جاري تجهيز نموذج الترجمة المحلي...")
        load_started = time.perf_counter()
        try:
            tr.load()
            log(f"OPUS-MT local model ready in {time.perf_counter() - load_started:.2f}s")
            ready_event.set()
        except Exception as e:
            log(f"local model load error: {traceback.format_exc()}")
            self.status(f"تعذر تجهيز نموذج الترجمة: {e}")
            self.ui_q.put(("stopped",))
            ev.set()
            ready_event.set()
            return

        while not ev.is_set():
            try:
                seq, text, game, terms, queued_at = tq.get(timeout=0.2)
            except queue.Empty:
                continue

            queue_wait_s = max(0.0, time.perf_counter() - queued_at) if queued_at else 0.0
            t1 = time.perf_counter()
            try:
                ar = tr.translate(game, terms, text)
                tr_s = time.perf_counter() - t1
                metrics = tr.last_metrics
                log(
                    f"OPUS-MT worker=1 mode={metrics.get('mode', 'local')} "
                    f"queue={queue_wait_s:.2f}s "
                    f"translate={metrics.get('total_s', tr_s):.3f}s: {ar}"
                )
                result = ar
            except Exception as e:
                tr_s = time.perf_counter() - t1
                log(f"local translate error: {e}")
                result = "(تعذرت الترجمة) " + text

            self.ui_q.put(("sub", result, show))
            self.status(f"شغّال ✓ | آخر ترجمة {tr_s:.2f}ث")

    def _run_screen(self, cfg, ev):
        try:
            self.status("جاري تجهيز قارئ الترجمة على الشاشة...")
            from mss import MSS
            from rapidocr import ModelType, RapidOCR
            import cv2

            # Subtitles are short English lines: use the lightweight PP-OCRv6
            # models, skip the 180-degree classifier, and never upscale the tiny ROI
            # to the detector's default 736px minimum side.
            ocr = RapidOCR(params={
                "Global.use_cls": False,
                "Det.model_type": ModelType.TINY,
                "Rec.model_type": ModelType.TINY,
                "Det.limit_type": "max",
                "Det.limit_side_len": 960,
                "EngineConfig.onnxruntime.intra_op_num_threads": max(1, min(4, os.cpu_count() or 4)),
                "EngineConfig.onnxruntime.inter_op_num_threads": 1,
                "EngineConfig.onnxruntime.enable_cpu_mem_arena": True,
            })
            monitor_region = cfg.get("ocr_region", DEFAULTS["ocr_region"])
            # Poll subtitles frequently; the wait below is only the remaining interval
            # after OCR finishes, not an extra delay added on top of OCR processing.
            interval = 0.16
            tq = queue.Queue(maxsize=1)
            translator_ready = threading.Event()
            subtitle_seq = 0

            with MSS() as sct:
                monitor = sct.primary_monitor
                monitor_left = int(monitor["left"])
                monitor_top = int(monitor["top"])
                monitor_width = int(monitor["width"])
                monitor_height = int(monitor["height"])
                left = monitor_left + int(monitor_width * float(monitor_region.get("x", 0)))
                top = monitor_top + int(monitor_height * float(monitor_region.get("y", 0.62)))
                width = max(100, int(monitor_width * float(monitor_region.get("w", 1))))
                height = max(70, int(monitor_height * float(monitor_region.get("h", 0.38))))
                region = {
                    "left": left, "top": top,
                    "width": max(1, min(width, monitor_left + monitor_width - left)),
                    "height": max(1, min(height, monitor_top + monitor_height - top)),
                }
                log(f"OCR region: {region}")
                candidate = ""
                stable_count = 0
                recent_sent = {}
                last_status = time.time()
                ocr_time_total = 0.0
                ocr_time_count = 0

                self.status("قارئ الشاشة يعمل؛ جاري تجهيز نموذج الترجمة بالخلفية...")
                threading.Thread(
                    target=self._translator_thread,
                    args=(cfg, ev, tq, translator_ready),
                    daemon=True,
                ).start()
                candidate_changed_at = 0.0
                self.status("قراءة النص من الشاشة | تجهيز المترجم بالخلفية")

                while not ev.is_set():
                    started = time.perf_counter()

                    exe = foreground_exe()
                    game, terms = self.glossary.for_exe(exe)

                    shot = sct.grab(region)
                    frame = np.asarray(shot)
                    frame = cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)

                    # لا تكبّر الصورة؛ تكبيرها ثم إعادة RapidOCR لتكبير الضلع القصير
                    # كان يضاعف حجم الإدخال بلا فائدة ويستهلك وقتاً كبيراً.
                    ocr_started = time.perf_counter()
                    result = ocr(frame)
                    ocr_elapsed = time.perf_counter() - ocr_started
                    model_elapsed = getattr(result, "elapse", None)
                    if model_elapsed:
                        log(f"OCR stages: {model_elapsed}")
                    ocr_time_total += ocr_elapsed
                    ocr_time_count += 1
                    texts = getattr(result, "txts", None) or []
                    scores = getattr(result, "scores", None) or []
                    lines = []
                    for i, line in enumerate(texts):
                        score = float(scores[i]) if i < len(scores) else 1.0
                        line = re.sub(r"\s+", " ", str(line)).strip()
                        if not line or score < 0.45:
                            continue

                        # Reject desktop/UI text and OCR garbage before it reaches OPUS-MT.
                        if len(line) > 140 or any(ch.isalpha() and not ch.isascii() for ch in line):
                            continue
                        if re.search(r"(https?://|www\.|[a-z0-9-]+\.(com|net|org|io)\b)", line, re.IGNORECASE):
                            continue
                        if re.search(
                            r"type here to search|partly sunny|search the web|"
                            r"^\s*(subscribe|subscribers|up next|autoplay|reply|forward|"
                            r"comments?|share|like|notification|sign in|log in)\b|"
                            r"subscribe\s+\d[\d.,kmb]*\s+subscribers|"
                            r"up next\s+autoplay|reply\s+forward|"
                            r"\b\d+\s*(seconds?|minutes?|hours?)\s+ago\b|"
                            r"can't reach this|make sure the web address|ok cancel",
                            line,
                            re.IGNORECASE,
                        ):
                            continue
                        letters = re.findall(r"[A-Za-z]", line)
                        words = re.findall(r"[A-Za-z]{2,}", line)
                        if len(letters) < 2 or not words:
                            continue
                        if len(letters) / max(1, len(re.sub(r"\s", "", line))) < 0.55:
                            continue

                        lines.append(line)
                    found = " ".join(lines).strip()
                    normalized = re.sub(r"[^a-z0-9']+", " ", found.lower()).strip()

                    if normalized and len(normalized) >= 3:
                        now_perf = time.perf_counter()
                        if normalized == candidate:
                            stable_count += 1
                        else:
                            candidate = normalized
                            stable_count = 1
                            candidate_changed_at = now_perf

                        now = time.time()
                        recent_sent = {k: v for k, v in recent_sent.items() if now - v < 45}
                        near_duplicate = any(
                            difflib.SequenceMatcher(None, normalized, old).ratio() >= 0.97
                            for old in recent_sent
                        )
                        # Wait until the subtitle stops changing; avoid translating every partial word.
                        settled = now_perf - candidate_changed_at >= 0.65
                        if stable_count >= 2 and settled and normalized not in recent_sent and not near_duplicate:
                            item = (subtitle_seq, found, game, terms, time.perf_counter())
                            # Keep only the newest pending subtitle while the model is loading/busy.
                            try:
                                tq.put_nowait(item)
                            except queue.Full:
                                try:
                                    tq.get_nowait()
                                except queue.Empty:
                                    pass
                                tq.put_nowait(item)
                            subtitle_seq += 1
                            recent_sent[normalized] = now
                            log(f"OCR subtitle queued ({tq.qsize()} waiting): {found}")
                    else:
                        candidate = ""
                        stable_count = 0
                        candidate_changed_at = 0.0

                    if time.time() - last_status >= 10:
                        avg_ocr_ms = (ocr_time_total / max(1, ocr_time_count)) * 1000
                        log(f"OCR performance: avg {avg_ocr_ms:.0f}ms/frame")
                        ocr_time_total = 0.0
                        ocr_time_count = 0
                        self.status("شغّال ✓ | قراءة الترجمة من الشاشة")
                        last_status = time.time()

                    elapsed = time.perf_counter() - started
                    if elapsed < interval:
                        ev.wait(interval - elapsed)

        except Exception as e:
            log("SCREEN OCR ERROR: " + traceback.format_exc())
            self.status(f"خطأ OCR: {e}")
            self.ui_q.put(("stopped",))
        finally:
            log("screen OCR worker ended")

    def _run(self, cfg, ev):
        self._run_screen(cfg, ev)


# ---------------- الواجهة ----------------
def make_clickthrough(win):
    try:
        u = ctypes.windll.user32
        u.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        u.GetAncestor.restype = ctypes.c_void_p
        u.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        u.SetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
        win.update_idletasks()
        hwnd = u.GetAncestor(win.winfo_id(), 2)
        style = u.GetWindowLongW(hwnd, -20)
        u.SetWindowLongW(hwnd, -20, style | 0x80000 | 0x20 | 0x80 | 0x08000000)
        u.SetWindowDisplayAffinity(hwnd, 0x00000011)
    except Exception as e:
        log(f"clickthrough failed: {e}")


class App:
    def __init__(self):
        self.cfg = load_cfg()
        self.ui_q = queue.Queue()
        self.engine = Engine(self.ui_q)
        self.running = False
        self.hide_at = 0.0
        self.ct_done = False

        r = self.root = tk.Tk()
        r.title("GameTranslate - مترجم الألعاب")
        r.geometry("440x420")
        r.resizable(False, False)
        f = ("Segoe UI", 11)

        tk.Label(r, text=":مفتاح API (قريباً)", font=f, anchor="e").pack(fill="x", padx=20, pady=(15, 2))
        self.key_var = tk.StringVar(value=self.cfg.get("future_api_key", ""))
        self.key_var.trace_add("write", self.save_settings)
        tk.Entry(r, textvariable=self.key_var, show="*", font=f).pack(fill="x", padx=20)

        tk.Label(r, text="محرك الترجمة: OPUS-MT محلي (English → Arabic)", font=f, anchor="e").pack(fill="x", padx=20, pady=(10, 4))
        tk.Label(r, text="مصدر الترجمة: قراءة النص المكتوب داخل اللعبة (OCR)", font=f, anchor="e").pack(fill="x", padx=20, pady=(4, 4))
        self.btn = tk.Button(r, text="تشغيل الترجمة", font=("Segoe UI", 13, "bold"), command=self.toggle, height=2)
        self.btn.pack(fill="x", padx=20, pady=10)

        self.status_var = tk.StringVar(value="الحالة: متوقف")
        tk.Label(r, textvariable=self.status_var, font=f, wraplength=400, justify="right", anchor="e").pack(fill="x", padx=20)
        # نافذة الترجمة
        o = self.overlay = tk.Toplevel(r)
        o.overrideredirect(True)
        o.attributes("-topmost", True)
        o.attributes("-alpha", 0.85)
        # Make the overlay window transparent; only the subtitle label keeps a black background.
        o.configure(bg="#ff00ff")
        o.attributes("-transparentcolor", "#ff00ff")
        sw, sh = r.winfo_screenwidth(), r.winfo_screenheight()
        self.overlay_screen_width = sw
        self.overlay_screen_height = sh
        self.overlay_width = int(sw * 0.50)
        self.overlay_height = int(sh * 0.40)
        self.overlay_x = (sw - self.overlay_width) // 2
        self.overlay_y = sh - self.overlay_height
        o.geometry(f"{self.overlay_width}x{self.overlay_height}+{self.overlay_x}+{self.overlay_y}")
        self.sub_label = tk.Label(o, text="", fg="white", bg="black", font=("Segoe UI", 24, "bold"),
                                  wraplength=self.overlay_width - 16, justify="center", anchor="s")
        self.sub_label.pack(side="bottom", padx=8, pady=(0, 24))
        o.withdraw()

        r.protocol("WM_DELETE_WINDOW", self.close)
        r.after(100, self.poll)


    def save_settings(self, *_):
        self.cfg["future_api_key"] = self.key_var.get().strip()
        self.cfg["model"] = "screen"
        save_cfg(self.cfg)

    def toggle(self):
        if self.running:
            self.engine.stop()
            self.set_stopped("متوقف")
        else:
            self.save_settings()
            self.running = True
            self.btn.config(text="إيقاف الترجمة")
            self.engine.start(self.cfg)

    def set_stopped(self, text):
        self.running = False
        self.btn.config(text="تشغيل الترجمة")
        self.status_var.set("الحالة: " + text)

    def poll(self):
        try:
            while True:
                m = self.ui_q.get_nowait()
                if m[0] == "status":
                    self.status_var.set("الحالة: " + m[1])
                elif m[0] == "stopped":
                    self.running = False
                    self.btn.config(text="تشغيل الترجمة")
                elif m[0] == "hide":
                    self.overlay.withdraw()
                    self.hide_at = 0.0
                elif m[0] == "sub":
                    self.sub_label.config(text=m[1], wraplength=self.overlay_width - 16)
                    self.overlay.geometry(
                        f"{self.overlay_width}x{self.overlay_height}+{self.overlay_x}+{self.overlay_y}"
                    )
                    self.overlay.deiconify()
                    self.overlay.attributes("-topmost", True)
                    self.overlay.lift()
                    if not self.ct_done:
                        make_clickthrough(self.overlay)
                        self.ct_done = True
                    self.hide_at = time.time() + float(m[2])
        except queue.Empty:
            pass
        if self.hide_at and time.time() > self.hide_at:
            self.overlay.withdraw()
            self.hide_at = 0.0
        self.root.after(100, self.poll)

    def close(self):
        self.engine.stop()
        self.root.destroy()
        os._exit(0)

    def run(self):
        log("app started")
        self.root.mainloop()


if __name__ == "__main__":
    try:
        App().run()
    except Exception:
        log("FATAL: " + traceback.format_exc())
        raise
