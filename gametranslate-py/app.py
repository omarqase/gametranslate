# GameTranslate (Python) - ترجمة صوت النظام إلى عربي واقعي مع واجهة بسيطة
import os
import sys
import json
import time
import queue
import ctypes
import threading
import traceback
import re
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
            "Translate this video-game dialogue into concise, natural Arabic. "
            "Do not translate literally. Preserve the speaker's tone, intent, and meaning. "
            f"Game: {game}. "
            + ("Use these game terms consistently: " + ", ".join(rel) + ". " if rel else "")
            + ("Previous subtitle for context only: " + self.last + ". " if self.last else "")
            + "The input is the NEW subtitle, not a continuation of the previous one. If it starts with a speaker name such as Detch:, keep that name unchanged and translate only the dialogue. Do not merge subtitles. Do not add explanations or information. Return only the Arabic translation."
        )

        out = ""
        try:
            stream = self.client.models.generate_content_stream(
                model="gemini-3.5-flash-lite",
                contents=text,
                config=types.GenerateContentConfig(
                    system_instruction=system,
                    max_output_tokens=128,
                ),
            )
            for chunk in stream:
                piece = getattr(chunk, "text", None) or ""
                if piece:
                    out += piece
                    if on_partial:
                        on_partial(out)
        except Exception as e:
            raise RuntimeError(f"Gemini API: {str(e)[:600]}") from e

        out = out.strip()
        if not out:
            raise RuntimeError("Gemini أعاد ترجمة فارغة")
        self.cache[ck] = out
        if len(self.cache) > 300:
            self.cache.clear()
            self.cache[ck] = out
        self.last = text
        return out

# ---------------- كشف الكلام ----------------
class Segmenter:
    FRAME = 480          # 30ms @16k
    PRE = 3200           # 200ms
    MIN = 6400           # 400ms
    MAXLEN = 16000 * 4   # 4s

    def __init__(self, thr, sil_ms):
        self.thr = thr
        self.end = 16 * sil_ms
        self.pending = np.zeros(0, np.float32)
        self.pre = np.zeros(0, np.float32)
        self.speech = []
        self.n = 0
        self.in_sp = False
        self.sil = 0

    def push(self, x):
        out = []
        self.pending = np.concatenate([self.pending, x])
        nf = len(self.pending) // self.FRAME
        for i in range(nf):
            fr = self.pending[i * self.FRAME:(i + 1) * self.FRAME]
            voiced = float(np.sqrt(np.mean(fr * fr))) > self.thr
            if not self.in_sp:
                if voiced:
                    self.in_sp = True
                    self.speech = [self.pre, fr]
                    self.n = len(self.pre) + len(fr)
                    self.sil = 0
                else:
                    self.pre = np.concatenate([self.pre, fr])[-self.PRE:]
            else:
                self.speech.append(fr)
                self.n += len(fr)
                self.sil = 0 if voiced else self.sil + len(fr)
                if self.sil >= self.end or self.n >= self.MAXLEN:
                    if self.n - self.sil >= self.MIN:
                        out.append(np.concatenate(self.speech))
                    self.speech = []
                    self.n = 0
                    self.in_sp = False
                    self.sil = 0
                    self.pre = np.zeros(0, np.float32)
        self.pending = self.pending[nf * self.FRAME:]
        return out


# ---------------- التقاط صوت النظام (WASAPI loopback) ----------------
class Capture:
    def __init__(self, q):
        self.q = q
        self.p = None
        self.stream = None

    def start(self):
        import pyaudiowpatch as pyaudio
        self.pa = pyaudio
        self.p = pyaudio.PyAudio()
        dev = self.p.get_default_wasapi_loopback()
        self.ch = int(dev["maxInputChannels"])
        self.sr = int(dev["defaultSampleRate"])
        log(f"device: {dev['name']} sr={self.sr} ch={self.ch}")
        self.stream = self.p.open(
            format=pyaudio.paInt16,
            channels=self.ch,
            rate=self.sr,
            frames_per_buffer=2048,
            input=True,
            input_device_index=dev["index"],
            stream_callback=self._cb,
        )

    def _cb(self, in_data, frame_count, time_info, status):
        a = np.frombuffer(in_data, dtype=np.int16).astype(np.float32) / 32768.0
        if self.ch > 1:
            a = a[: len(a) // self.ch * self.ch].reshape(-1, self.ch).mean(axis=1)
        if self.sr != 16000:
            if self.sr % 16000 == 0:
                k = self.sr // 16000
                a = a[: len(a) // k * k].reshape(-1, k).mean(axis=1)
            else:
                n_out = int(len(a) * 16000 / self.sr)
                if n_out > 0:
                    a = np.interp(np.linspace(0, len(a) - 1, n_out), np.arange(len(a)), a)
        self.q.put(a.astype(np.float32))
        return (None, self.pa.paContinue)

    def stop(self):
        try:
            if self.stream:
                self.stream.stop_stream()
                self.stream.close()
            if self.p:
                self.p.terminate()
        except Exception as e:
            log(f"capture stop: {e}")


JUNK = {"you", "thanks for watching", "thank you for watching", "subscribe", "thank you"}


def is_junk(t):
    t = t.strip()
    if len(t) < 2:
        return True
    if (t.startswith("[") and t.endswith("]")) or (t.startswith("(") and t.endswith(")")):
        return True
    return t.lower().strip(" .!?,") in JUNK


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

        def tr_worker():
            while not ev.is_set():
                try:
                    text, game, terms, asr_s = tq.get(timeout=0.2)
                except queue.Empty:
                    continue
                t1 = time.time()
                first = [None]

                def part(x):
                    if first[0] is None:
                        first[0] = time.time() - t1
                    self.ui_q.put(("sub", x, show))

                try:
                    ar = tr.translate(cfg["gemini_api_key"], game, terms, text, part)
                    tr_s = time.time() - t1
                    log(f"tr {tr_s:.1f}s (first {first[0] or 0:.1f}s): {ar}")
                    self.status(f"شغّال ✓ | آخر جملة: التعرف {asr_s:.1f}ث + الترجمة {tr_s:.1f}ث")
                    self.ui_q.put(("sub", ar, show))
                except Exception as e:
                    log(f"translate error: {e}")
                    self.status(f"تعذرت الترجمة: {e}")
                    self.ui_q.put(("sub", "(تعذرت الترجمة) " + text, show))

        threading.Thread(target=tr_worker, daemon=True).start()


    def _run_vosk(self, cfg, ev):
        cap = None
        try:
            self.status("جاري تحميل الموديل...")

            import os
            import sys
            from pathlib import Path

            if getattr(sys, "frozen", False):
                internal = Path(sys.executable).parent / "_internal"
                vosk_dir = internal / "vosk"

                if vosk_dir.exists():
                    self._vosk_dll_handle = os.add_dll_directory(str(vosk_dir))

            from vosk import Model, KaldiRecognizer, SetLogLevel

            SetLogLevel(-1)
            model = Model(str(BASE / "models" / "vosk"))
            rec = KaldiRecognizer(model, 16000)

            log("vosk model loaded")

            q = queue.Queue()
            tq = queue.Queue()
            tr = Translator()


            self._translator_thread(cfg, ev, tq, tr)
            cap = Capture(q)
            cap.start()

            self.status("شغّال ✓ (وضع لحظي) - شغّل الفيديو أو اللعبة")
            self.ui_q.put(("sub", "المترجم جاهز ✓", 3))

            idle = float(cfg.get("vosk_idle", 0.3))
            last_partial, last_change = "", time.time()
            skip = {"the", "a", "uh", "huh", "hmm", "um", "oh", "ah"}

            def emit(text):
                text = text.strip()
                if len(text) < 3 or text.lower() in skip:
                    return

                log(f"vosk: {text}")
                game, terms = self.glossary.for_exe(foreground_exe())

                while tq.qsize() > 2:
                    tq.get_nowait()

                tq.put((text, game, terms, 0.0))

            while not ev.is_set():
                try:
                    chunk = q.get(timeout=0.1)
                except queue.Empty:
                    chunk = None

                if chunk is not None:
                    pcm = (np.clip(chunk, -1, 1) * 32767).astype(np.int16).tobytes()

                    if rec.AcceptWaveform(pcm):
                        emit(json.loads(rec.Result()).get("text", ""))
                        last_partial = ""
                        continue

                    part = json.loads(rec.PartialResult()).get("partial", "").strip()

                    if part != last_partial:
                        last_partial, last_change = part, time.time()

                if last_partial and time.time() - last_change >= idle:
                    emit(json.loads(rec.FinalResult()).get("text", ""))
                    rec.Reset()
                    last_partial = ""

        except Exception as e:
            log("ERROR: " + traceback.format_exc())
            self.status(f"خطأ: {e}")
            self.ui_q.put(("stopped",))

        finally:
            if cap:
                cap.stop()
            log("worker ended")


    def _run_sherpa(self, cfg, ev):
        cap = None
        try:
            self.status("جاري تحميل Sherpa-ONNX...")
            import sherpa_onnx
            from huggingface_hub import snapshot_download

            model_name = "sherpa-zipformer-en"
            bundled_dir = BASE / "models" / model_name
            data_dir = DATA / "models" / model_name
            model_files = [
                "encoder-epoch-99-avg-1-chunk-16-left-128.int8.onnx",
                "decoder-epoch-99-avg-1-chunk-16-left-128.int8.onnx",
                "joiner-epoch-99-avg-1-chunk-16-left-128.int8.onnx",
                "tokens.txt",
            ]

            def model_is_ready(folder):
                return all((folder / name).is_file() for name in model_files)

            model_dir = bundled_dir if model_is_ready(bundled_dir) else data_dir
            if not model_is_ready(model_dir):
                model_dir.mkdir(parents=True, exist_ok=True)
                self.status("تنزيل نموذج التعرف لأول مرة (حوالي 72MB)...")
                log(f"downloading sherpa model to {model_dir}")
                snapshot_download(
                    repo_id="csukuangfj/sherpa-onnx-streaming-zipformer-en-2023-06-26",
                    local_dir=str(model_dir),
                    allow_patterns=model_files,
                )
            if not model_is_ready(model_dir):
                raise RuntimeError("تنزيل نموذج Sherpa لم يكتمل. افحص الاتصال ثم أعد التشغيل.")
            log(f"sherpa model directory: {model_dir}")

            encoder = model_dir / "encoder-epoch-99-avg-1-chunk-16-left-128.int8.onnx"
            decoder = model_dir / "decoder-epoch-99-avg-1-chunk-16-left-128.int8.onnx"
            joiner = model_dir / "joiner-epoch-99-avg-1-chunk-16-left-128.int8.onnx"
            tokens = model_dir / "tokens.txt"
            if not all((encoder.is_file(), decoder.is_file(), joiner.is_file(), tokens.is_file())):
                raise RuntimeError("ملفات نموذج Sherpa غير مكتملة؛ احذف مجلد models/sherpa-zipformer-en وأعد التشغيل")

            threads = max(1, min(int(cfg.get("threads", 4)), os.cpu_count() or 4))
            recognizer = sherpa_onnx.OnlineRecognizer.from_transducer(
                tokens=str(tokens),
                encoder=str(encoder),
                decoder=str(decoder),
                joiner=str(joiner),
                num_threads=threads,
                sample_rate=16000,
                enable_endpoint_detection=True,
                rule1_min_trailing_silence=0.9,
                rule2_min_trailing_silence=0.55,
                rule3_min_utterance_length=20.0,
                decoding_method="greedy_search",
                provider="cpu",
            )
            stream = recognizer.create_stream()
            log("sherpa zipformer loaded")

            q = queue.Queue()
            tq = queue.Queue()
            tr = Translator()
            self._translator_thread(cfg, ev, tq, tr)
            cap = Capture(q)
            cap.start()
            self.status("شغّال ✓ (Sherpa Streaming) - شغّل اللعبة")
            self.ui_q.put(("sub", "المترجم جاهز ✓", 3))

            def emit(text):
                text = (text or "").strip()
                if len(text) < 3 or is_junk(text):
                    return
                log(f"sherpa: {text}")
                game, terms = self.glossary.for_exe(foreground_exe())
                while tq.qsize() > 2:
                    try:
                        tq.get_nowait()
                    except queue.Empty:
                        break
                tq.put((text, game, terms, 0.0))

            while not ev.is_set():
                try:
                    chunk = q.get(timeout=0.1)
                except queue.Empty:
                    continue
                if q.qsize() > 400:
                    log("audio backlog dropped")
                    while not q.empty():
                        try:
                            q.get_nowait()
                        except queue.Empty:
                            break
                    stream = recognizer.create_stream()
                    continue

                stream.accept_waveform(16000, chunk)
                while recognizer.is_ready(stream):
                    recognizer.decode_stream(stream)
                if recognizer.is_endpoint(stream):
                    result = recognizer.get_result_all(stream)
                    emit(result.text)
                    recognizer.reset(stream)

        except Exception as e:
            log("SHERPA ERROR: " + traceback.format_exc())
            self.status(f"خطأ Sherpa: {e}")
            self.ui_q.put(("stopped",))
        finally:
            if cap:
                cap.stop()
            log("sherpa worker ended")



    def _run_screen(self, cfg, ev):
        try:
            self.status("جاري تجهيز قارئ الترجمة على الشاشة...")
            from mss import MSS
            from rapidocr import RapidOCR
            import cv2

            ocr = RapidOCR()
            monitor_region = cfg.get("ocr_region", DEFAULTS["ocr_region"])
            interval = 0.32
            tq = queue.Queue()
            tr = Translator()
            self._translator_thread(cfg, ev, tq, tr)

            with MSS() as sct:
                monitor = sct.primary_monitor
                left = monitor.left + int(monitor.width * float(monitor_region.get("x", 0)))
                top = monitor.top + int(monitor.height * float(monitor_region.get("y", 0.62)))
                width = max(100, int(monitor.width * float(monitor_region.get("w", 1))))
                height = max(70, int(monitor.height * float(monitor_region.get("h", 0.38))))
                region = {
                    "left": left, "top": top,
                    "width": min(width, monitor.left + monitor.width - left),
                    "height": min(height, monitor.top + monitor.height - top),
                }
                log(f"OCR region: {region}")
                self.status("OCR جاهز ✓ | راقب الترجمة أسفل الشاشة")
                self.ui_q.put(("sub", "قارئ الترجمة جاهز ✓", 2))

                candidate = ""
                stable_count = 0
                recent_sent = {}
                last_status = time.time()

                while not ev.is_set():
                    started = time.time()
                    shot = sct.grab(region)
                    frame = np.asarray(shot)
                    frame = cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)

                    # تكبير بسيط يساعد على قراءة الخطوط الصغيرة دون حفظ صور مؤقتة.
                    if frame.shape[1] < 1500:
                        frame = cv2.resize(frame, None, fx=1.35, fy=1.35, interpolation=cv2.INTER_CUBIC)

                    result = ocr(frame)
                    texts = getattr(result, "txts", None) or []
                    scores = getattr(result, "scores", None) or []
                    lines = []
                    for i, line in enumerate(texts):
                        score = float(scores[i]) if i < len(scores) else 1.0
                        line = re.sub(r"\\s+", " ", str(line)).strip()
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
                        if stable_count >= 2 and normalized not in recent_sent:
                            game, terms = self.glossary.for_exe(foreground_exe())
                            while not tq.empty():
                                try:
                                    tq.get_nowait()
                                except queue.Empty:
                                    break
                            tq.put((found, game, terms, 0.0))
                            recent_sent[normalized] = now
                            log(f"OCR subtitle: {found}")
                    else:
                        candidate = ""
                        stable_count = 0

                    if time.time() - last_status >= 10:
                        self.status("شغّال ✓ | قراءة الترجمة من الشاشة")
                        last_status = time.time()

                    elapsed = time.time() - started
                    if elapsed < interval:
                        ev.wait(interval - elapsed)

        except Exception as e:
            log("SCREEN OCR ERROR: " + traceback.format_exc())
            self.status(f"خطأ OCR: {e}")
            self.ui_q.put(("stopped",))
        finally:
            log("screen OCR worker ended")

    def _run(self, cfg, ev):
        cap = None
        try:
            if not cfg["gemini_api_key"]:
                self.status("أدخل مفتاح Gemini API أولاً")
                self.ui_q.put(("stopped",))
                return
            return self._run_screen(cfg, ev)
            if cfg["model"] == "sherpa":
                return self._run_sherpa(cfg, ev)
            if cfg["model"] == "vosk":
                return self._run_vosk(cfg, ev)
            self.status("جاري تحميل الموديل...")
            from faster_whisper import WhisperModel
            mdir = BASE / "models" / cfg["model"]
            log(f"loading model {mdir}")
            model = WhisperModel(str(mdir), device="cpu", compute_type="int8", cpu_threads=int(cfg["threads"]))
            log("model loaded")
            is_en = cfg["model"].endswith(".en")
            self.status("جاري تسخين الموديل...")
            list(model.transcribe(np.zeros(16000, np.float32), language="en" if is_en else None,
                                  beam_size=1, without_timestamps=True)[0])
            log("warm-up done")

            q = queue.Queue()
            tq = queue.Queue()
            tr = Translator()
            show = cfg["show_seconds"]

            self._translator_thread(cfg, ev, tq, tr)

            cap = Capture(q)
            cap.start()
            seg = Segmenter(cfg["vad_threshold"], cfg["silence_ms"])
            self.status("شغّال ✓ - شغّل الفيديو أو اللعبة وراح تظهر الترجمة أسفل الشاشة")
            self.ui_q.put(("sub", "المترجم جاهز ✓", 3))

            chunks, peak, last = 0, 0.0, time.time()
            lang, since = ('en' if is_en else None), 0
            while not ev.is_set():
                if time.time() - last >= 10:
                    log(f"audio: chunks={chunks} peak={peak:.4f}")
                    peak, last = 0.0, time.time()
                try:
                    chunk = q.get(timeout=0.2)
                except queue.Empty:
                    continue
                if q.qsize() > 400:
                    log("backlog dropped")
                    while not q.empty():
                        q.get_nowait()
                    seg = Segmenter(cfg["vad_threshold"], cfg["silence_ms"])
                    continue
                chunks += 1
                if len(chunk):
                    peak = max(peak, float(np.max(np.abs(chunk))))
                for utt in seg.push(chunk):
                    t0 = time.time()
                    segs, info = model.transcribe(
                        utt, language=lang, beam_size=1, best_of=1, temperature=0.0,
                        condition_on_previous_text=False, vad_filter=False, without_timestamps=True,
                    )
                    text = " ".join(s.text.strip() for s in segs if s.no_speech_prob < 0.6).strip()
                    # نثبّت اللغة بعد أول كشف واثق لتوفير وقت، ونعيد الكشف كل 10 جمل
                    if not is_en:
                        if lang is None and info.language_probability > 0.7:
                            lang, since = info.language, 0
                        else:
                            since += 1
                            if since >= 10:
                                lang = None
                    asr_s = time.time() - t0
                    log(f"asr {asr_s:.1f}s ({len(utt) / 16000:.1f}s audio, {info.language}): {text}")
                    if not text or is_junk(text):
                        continue
                    game, terms = self.glossary.for_exe(foreground_exe())
                    while tq.qsize() > 2:
                        tq.get_nowait()
                    tq.put((text, game, terms, asr_s))
        except Exception as e:
            log("ERROR: " + traceback.format_exc())
            self.status(f"خطأ: {e}")
            self.ui_q.put(("stopped",))
        finally:
            if cap:
                cap.stop()
            log("worker ended")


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
