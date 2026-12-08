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

FROZEN = getattr(sys, "frozen", False)
BASE = Path(sys.executable).parent if FROZEN else Path(__file__).resolve().parent
DATA = Path(os.environ.get("APPDATA", str(BASE))) / "GameTranslate"
DATA.mkdir(parents=True, exist_ok=True)
CFG_PATH = DATA / "config.json"
LOG_PATH = DATA / "log_py.txt"

DEFAULTS = {
    "gemini_api_key": "",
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
        cfg["gemini_api_key"] = stored.get("gemini_api_key", "")
        cfg["model"] = "screen"
        cfg["ocr_region"] = stored.get("ocr_region", cfg["ocr_region"])
        adv = stored.get("advanced", {})
        cfg.update(adv)
        cfg["_advanced"] = adv
    except Exception:
        pass
    return cfg


def save_cfg(cfg):
    data = {"gemini_api_key": cfg["gemini_api_key"], "model": "screen", "ocr_region": cfg.get("ocr_region", DEFAULTS["ocr_region"])}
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


# ---------------- الترجمة (Gemini Flash-Lite) ----------------
class Translator:
    def __init__(self):
        self.cache = {}
        self.last = ""
        self.client = None
        self.key = ""
        self.request_count = 0
        self.last_metrics = {}

    def translate(self, key, game, terms, text, on_partial=None):
        ck = game + "|" + text
        if ck in self.cache:
            return self.cache[ck]
        if not key:
            raise RuntimeError("أدخل مفتاح Gemini API أولاً")

        from google import genai
        from google.genai import types

        if self.client is None or self.key != key:
            self.client = genai.Client(api_key=key)
            self.key = key

        low = text.lower()
        rel = [f"{k}={v}" for k, v in terms.items() if k.lower() in low]
        system = (
            "Translate this video-game subtitle into concise, natural Saudi-leaning colloquial Arabic (white Saudi dialect). "
            "Use everyday Saudi wording such as وش، أبغى، تبي، الحين، مو، and عشان when they fit naturally. "
            "Avoid formal MSA, Egyptian or Levantine wording, and literal translation. Preserve the full meaning, tone, humor, and sarcasm. "
            "Keep names unchanged. Do not explain, add details, or merge subtitles. Return only the Arabic dialogue. "
            f"Game: {game}. "
            + ("Use these game terms consistently: " + ", ".join(rel) + ". " if rel else "")
        )

        out = ""
        self.request_count += 1
        # Alternate request styles to compare real latency on the user's connection.
        mode = "stream" if self.request_count % 2 == 1 else "nonstream"
        request_started = time.perf_counter()
        first_token_s = None
        try:
            request_config = types.GenerateContentConfig(
                system_instruction=system,
                max_output_tokens=72,
                thinking_config=types.ThinkingConfig(
                    thinking_level=types.ThinkingLevel.MINIMAL,
                ),
            )
            if mode == "stream":
                stream = self.client.models.generate_content_stream(
                    model="gemini-3.5-flash-lite",
                    contents=text,
                    config=request_config,
                )
                for chunk in stream:
                    piece = getattr(chunk, "text", None) or ""
                    if piece:
                        if first_token_s is None:
                            first_token_s = time.perf_counter() - request_started
                        out += piece
                        if on_partial:
                            on_partial(out)
            else:
                response = self.client.models.generate_content(
                    model="gemini-3.5-flash-lite",
                    contents=text,
                    config=request_config,
                )
                out = getattr(response, "text", None) or ""
                first_token_s = time.perf_counter() - request_started
        except Exception as e:
            raise RuntimeError(f"Gemini API: {str(e)[:600]}") from e

        total_s = time.perf_counter() - request_started
        self.last_metrics = {
            "mode": mode,
            "first_token_s": first_token_s,
            "total_s": total_s,
        }
        out = out.strip()
        if not out:
            raise RuntimeError("Gemini أعاد ترجمة فارغة")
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

    def _translator_thread(self, cfg, ev, tq, tr):
        show = cfg["show_seconds"]
        result_lock = threading.Lock()
        completed = {}
        next_to_show = [0]

        def tr_worker(worker_id):
            while not ev.is_set():
                try:
                    seq, text, game, terms, ocr_s = tq.get(timeout=0.2)
                except queue.Empty:
                    continue
                t1 = time.perf_counter()
                try:
                    # Do not stream partial results from concurrent workers:
                    # completed subtitles are displayed in their original order.
                    ar = tr.translate(cfg["gemini_api_key"], game, terms, text, None)
                    tr_s = time.perf_counter() - t1
                    metrics = tr.last_metrics
                    log(
                        f"Gemini worker={worker_id} mode={metrics.get('mode', 'unknown')} "
                        f"total={metrics.get('total_s', tr_s):.2f}s "
                        f"first={metrics.get('first_token_s') or 0:.2f}s: {ar}"
                    )
                    result = ar
                except Exception as e:
                    tr_s = time.perf_counter() - t1
                    log(f"translate error: {e}")
                    result = "(تعذرت الترجمة) " + text

                # Two requests can finish in either order. Buffer results and
                # release them to the overlay strictly in subtitle order.
                with result_lock:
                    completed[seq] = result
                    while next_to_show[0] in completed:
                        ready = completed.pop(next_to_show[0])
                        self.ui_q.put(("sub", ready, show))
                        next_to_show[0] += 1
                self.status(f"شغّال ✓ | آخر ترجمة {tr_s:.1f}ث")

        for worker_id in range(2):
            threading.Thread(target=tr_worker, args=(worker_id + 1,), daemon=True).start()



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
            tq = queue.Queue()
            tr = Translator()
            self._translator_thread(cfg, ev, tq, tr)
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
                self.status("OCR جاهز ✓ | راقب الترجمة أسفل الشاشة")
                self.ui_q.put(("sub", "قارئ الترجمة جاهز ✓", 2))

                candidate = ""
                stable_count = 0
                recent_sent = {}
                last_status = time.time()
                ocr_time_total = 0.0
                ocr_time_count = 0

                while not ev.is_set():
                    started = time.perf_counter()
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
                        if line and score >= 0.38:
                            lines.append(line)
                    found = " ".join(lines).strip()
                    normalized = re.sub(r"[^a-z0-9']+", " ", found.lower()).strip()

                    if normalized and len(normalized) >= 3:
                        if normalized == candidate:
                            stable_count += 1
                        else:
                            candidate = normalized
                            stable_count = 1

                        now = time.time()
                        recent_sent = {k: v for k, v in recent_sent.items() if now - v < 45}
                        near_duplicate = any(
                            difflib.SequenceMatcher(None, normalized, old).ratio() >= 0.97
                            for old in recent_sent
                        )
                        if stable_count >= 2 and normalized not in recent_sent and not near_duplicate:
                            game, terms = self.glossary.for_exe(foreground_exe())
                            # لا تحذف الجمل المنتظرة: ترجمة Gemini قد تستغرق عدة ثوانٍ،
                            # وحذف الطابور هنا كان يُسقط كل جملة تصل أثناء ترجمة الجملة السابقة.
                            tq.put((subtitle_seq, found, game, terms, 0.0))
                            subtitle_seq += 1
                            recent_sent[normalized] = now
                            log(f"OCR subtitle queued ({tq.qsize()} waiting): {found}")
                    else:
                        candidate = ""
                        stable_count = 0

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
        if not cfg.get("gemini_api_key"):
            self.status("أدخل مفتاح Gemini API أولاً")
            self.ui_q.put(("stopped",))
            return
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

        tk.Label(r, text=":مفتاح Gemini API", font=f, anchor="e").pack(fill="x", padx=20, pady=(15, 2))
        self.key_var = tk.StringVar(value=self.cfg["gemini_api_key"])
        self.key_var.trace_add("write", self.save_settings)
        tk.Entry(r, textvariable=self.key_var, show="*", font=f).pack(fill="x", padx=20)

        tk.Label(r, text="مصدر الترجمة: قراءة النص المكتوب داخل اللعبة (OCR)", font=f, anchor="e").pack(fill="x", padx=20, pady=(10, 4))
        self.area_btn = tk.Button(r, text="تحديد منطقة الترجمة على الشاشة", font=f, command=self.select_ocr_region)
        self.area_btn.pack(fill="x", padx=20, pady=4)

        self.btn = tk.Button(r, text="تشغيل الترجمة", font=("Segoe UI", 13, "bold"), command=self.toggle, height=2)
        self.btn.pack(fill="x", padx=20, pady=10)

        self.status_var = tk.StringVar(value="الحالة: متوقف")
        tk.Label(r, textvariable=self.status_var, font=f, wraplength=400, justify="right", anchor="e").pack(fill="x", padx=20)
        tk.Label(r, text="حدّد مكان الترجمة مرة واحدة. يعمل أفضل مع Borderless Windowed.",
                 font=("Segoe UI", 9), wraplength=400, justify="right", anchor="e", fg="#555").pack(fill="x", padx=20, pady=(10, 0))

        # نافذة الترجمة
        o = self.overlay = tk.Toplevel(r)
        o.overrideredirect(True)
        o.attributes("-topmost", True)
        o.attributes("-alpha", 0.85)
        o.configure(bg="black")
        sw, sh = r.winfo_screenwidth(), r.winfo_screenheight()
        w, h = int(sw * 0.7), 150
        o.geometry(f"{w}x{h}+{(sw - w) // 2}+{sh - h - 90}")
        self.sub_label = tk.Label(o, text="", fg="white", bg="black", font=("Segoe UI", 24, "bold"),
                                  wraplength=w - 40, justify="right", anchor="e")
        self.sub_label.pack(fill="both", expand=True, padx=20, pady=8)
        o.withdraw()

        r.protocol("WM_DELETE_WINDOW", self.close)
        r.after(100, self.poll)


    def select_ocr_region(self):
        if self.running:
            self.status_var.set("أوقف الترجمة أولاً لتحديد المنطقة")
            return
        self.root.withdraw()
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.attributes("-alpha", 0.28)
        win.configure(bg="black")
        win.geometry(f"{sw}x{sh}+0+0")
        canvas = tk.Canvas(win, bg="black", highlightthickness=0, cursor="cross")
        canvas.pack(fill="both", expand=True)
        canvas.create_text(24, 24, anchor="nw", fill="white",
                           text="اسحب بالماوس لتحديد مكان ظهور الترجمة داخل اللعبة — ESC للإلغاء",
                           font=("Segoe UI", 16, "bold"))
        state = {"x": 0, "y": 0, "rect": None}

        def start(event):
            state["x"], state["y"] = event.x, event.y
            if state["rect"]:
                canvas.delete(state["rect"])
            state["rect"] = canvas.create_rectangle(event.x, event.y, event.x, event.y,
                                                     outline="#00ff66", width=3)

        def move(event):
            if state["rect"]:
                canvas.coords(state["rect"], state["x"], state["y"], event.x, event.y)

        def finish(event):
            x1, x2 = sorted((state["x"], event.x))
            y1, y2 = sorted((state["y"], event.y))
            if x2 - x1 >= 100 and y2 - y1 >= 50:
                self.cfg["ocr_region"] = {
                    "x": x1 / sw, "y": y1 / sh,
                    "w": (x2 - x1) / sw, "h": (y2 - y1) / sh,
                }
                save_cfg(self.cfg)
                self.status_var.set("تم حفظ منطقة الترجمة")
            else:
                self.status_var.set("المنطقة صغيرة جداً؛ حاول مرة ثانية")
            win.destroy()
            self.root.deiconify()

        def cancel(_event=None):
            win.destroy()
            self.root.deiconify()

        canvas.bind("<ButtonPress-1>", start)
        canvas.bind("<B1-Motion>", move)
        canvas.bind("<ButtonRelease-1>", finish)
        win.bind("<Escape>", cancel)
        win.focus_force()

    def save_settings(self, *_):
        self.cfg["gemini_api_key"] = self.key_var.get().strip()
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
                elif m[0] == "sub":
                    self.sub_label.config(text=m[1])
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
