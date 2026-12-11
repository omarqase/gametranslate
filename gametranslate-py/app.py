# GameTranslate - OCR subtitles from games and translate them to Arabic
import os
import sys
import uuid
import urllib.error
import urllib.request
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
import customtkinter as ctk

# The packaged Windows app has no console stdout; prevent tqdm from writing to None.
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")

FROZEN = getattr(sys, "frozen", False)
BASE = Path(sys.executable).parent if FROZEN else Path(__file__).resolve().parent
DATA = Path(os.environ.get("APPDATA", str(BASE))) / "GameTranslate"
DATA.mkdir(parents=True, exist_ok=True)
CFG_PATH = DATA / "config.json"
LOG_PATH = DATA / "log_py.txt"

DEFAULTS = {
    "license_code": "",
    "device_id": "",
    "server_url": "http://127.0.0.1:3000",
    "source_lang": "en",
    "model": "screen",
    "ocr_region": {"x": 0.25, "y": 0.60, "w": 0.50, "h": 0.40},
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
        cfg["license_code"] = stored.get("license_code", "")
        cfg["device_id"] = stored.get("device_id", "")
        cfg["server_url"] = stored.get("server_url", DEFAULTS["server_url"])
        cfg["source_lang"] = stored.get("source_lang", "en")
        cfg["model"] = "screen"
        cfg["ocr_region"] = stored.get("ocr_region", cfg["ocr_region"])
        adv = stored.get("advanced", {})
        cfg.update(adv)
        cfg["_advanced"] = adv
    except Exception:
        pass
    if not cfg.get("device_id"):
        cfg["device_id"] = uuid.uuid4().hex
    return cfg


def save_cfg(cfg):
    data = {
        "license_code": cfg.get("license_code", ""),
        "device_id": cfg.get("device_id", ""),
        "server_url": cfg.get("server_url", DEFAULTS["server_url"]),
        "source_lang": cfg.get("source_lang", "en"),
        "model": "screen",
        "ocr_region": cfg.get("ocr_region", DEFAULTS["ocr_region"]),
    }
    if cfg.get("_advanced"):
        data["advanced"] = cfg["_advanced"]
    try:
        CFG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        log(f"save_cfg failed: {e}")


class LicenseError(Exception):
    def __init__(self, message, status=0, data=None):
        super().__init__(message)
        self.status = status
        self.data = data or {}


class LicenseClient:
    def __init__(self, base_url):
        self.base_url = (base_url or DEFAULTS["server_url"]).rstrip("/")

    def _post(self, endpoint, payload):
        body = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + endpoint,
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            try:
                data = json.loads(error.read().decode("utf-8"))
            except Exception:
                data = {}
            raise LicenseError(data.get("error", "فشل طلب الترخيص."), error.code, data) from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise LicenseError("تعذر الاتصال بخادم الترخيص على " + self.base_url) from error

    def activate(self, code, device_id):
        return self._post("/api/activate-code", {"code": code, "deviceId": device_id})

    def consume(self, code, device_id, words):
        return self._post("/api/consume", {"code": code, "deviceId": device_id, "words": words})


def count_source_words(text):
    # CJK scripts have no spaces: count their characters as billing units.
    cjk_pattern = r"[\u3400-\u4dbf\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]"
    cjk = re.findall(cjk_pattern, text)
    non_cjk_text = re.sub(cjk_pattern, " ", text)
    other = re.findall(r"[^\W\d_]+(?:['’][^\W\d_]+)?", non_cjk_text, flags=re.UNICODE)
    return max(1, len(cjk) + len(other))

LATIN_OCR_LANGS = frozenset("""
af ast az bs ca cs cy da de en es et eu fi fr ga gl hr hu id is it ku la lb lt lv
mi ms mt nl no oc pl pt qu rm ro sk sl sq sv sw tl tr uz vi
""".split())


def valid_ocr_text(text, source_lang):
    text = str(text or "").strip()
    if len(text) < 3 or len(text) > 220:
        return False

    visible = [char for char in text if not char.isspace()]
    letters = [char for char in visible if char.isalpha()]
    digits = sum(char.isdigit() for char in visible)
    if len(letters) < 3 or len(letters) / max(1, len(visible)) < 0.62:
        return False
    if digits / max(1, len(visible)) > 0.18:
        return False

    words = re.findall(r"[^\W\d_]+", text, flags=re.UNICODE)
    if not words or len(words) > 32:
        return False
    if re.search(r"\b(\w+)(?:\s+\1){3,}\b", text, re.IGNORECASE):
        return False

    if source_lang in LATIN_OCR_LANGS:
        if re.search(r"[\u0600-\u06ff\u0750-\u077f\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af\u0400-\u04ff\u0370-\u03ff]", text):
            return False
    if source_lang == "tr" and re.search(r"[^A-Za-zçğıöşüÇĞİÖŞÜ0-9\\s.,!?;:'’()\\-]", text):
        return False

    return True


def suspicious_translation(output, source_text):
    words = re.findall(r"[^\W\d_]+", str(output or "").casefold(), flags=re.UNICODE)
    if len(words) >= 8:
        counts = {}
        for word in words:
            counts[word] = counts.get(word, 0) + 1
        if max(counts.values()) / len(words) >= 0.35:
            return True
        if re.search(r"\b(\w+(?:\s+\w+){0,2})(?:\s+\1){2,}\b", output, re.IGNORECASE):
            return True

    source_words = re.findall(r"[^\W\d_]+", str(source_text or ""), flags=re.UNICODE)
    return len(words) > 20 and len(source_words) >= 3 and len(words) > len(source_words) * 5


M2M100_LANG_CODES = frozenset("""
af am ar ast az ba be bg bn br bs ca ceb cs cy da de el en es et eu fa ff fi fr fy
ga gd gl gu ha he hi hr ht hu hy id ilo is it ja jv ka kk km kn ko lb lg ln lo lt
lv mg mk ml mn mr ms mt my ne nl no ns oc or pa pl ps pt ro ru sd si sk sl so sq
sr ss sv sw ta th tl tn tr uk ur uz vi wo xh yi yo zh zu
""".split())

LANGUAGE_ALIASES = {
    "english": "en", "انجليزي": "en", "الإنجليزية": "en",
    "french": "fr", "فرنسي": "fr", "الفرنسية": "fr",
    "german": "de", "الماني": "de", "الألمانية": "de",
    "spanish": "es", "اسباني": "es", "الإسبانية": "es",
    "italian": "it", "ايطالي": "it", "الإيطالية": "it",
    "portuguese": "pt", "برتغالي": "pt", "dutch": "nl", "هولندي": "nl",
    "polish": "pl", "بولندي": "pl", "turkish": "tr", "تركي": "tr",
    "russian": "ru", "روسي": "ru", "ukrainian": "uk", "اوكراني": "uk",
    "chinese": "zh", "صيني": "zh", "japanese": "ja", "ياباني": "ja",
    "korean": "ko", "كوري": "ko", "arabic": "ar", "عربي": "ar",
    "persian": "fa", "فارسي": "fa", "urdu": "ur", "أردو": "ur",
    "hindi": "hi", "هندي": "hi", "thai": "th", "تايلندي": "th",
    "greek": "el", "يوناني": "el", "vietnamese": "vi", "فيتنامي": "vi",
    "indonesian": "id", "اندونيسي": "id", "hebrew": "he", "عبري": "he",
    "swedish": "sv", "danish": "da", "finnish": "fi", "norwegian": "no",
    "romanian": "ro", "czech": "cs", "hungarian": "hu", "croatian": "hr",
    "serbian": "sr", "bulgarian": "bg", "bengali": "bn", "tamil": "ta", "telugu": "te",
}

OCR_V6_LANGS = frozenset("""
af az bs ca cs cy da de en es et eu fi fr ga gl hr hu id is it ku la lb lt lv
mi ms mt nl no oc pl pt qu rm ro sk sl sq sv sw tl tr uz vi
""".split())

OCR_V5_GROUPS = {
    "ar": "arabic", "fa": "arabic", "ur": "arabic", "ps": "arabic",
    "ru": "cyrillic", "uk": "cyrillic", "bg": "cyrillic", "be": "cyrillic",
    "sr": "cyrillic", "mk": "cyrillic",
    "hi": "devanagari", "ne": "devanagari", "mr": "devanagari",
    "ja": "ch", "zh": "ch", "ko": "korean",
    "th": "th", "el": "el", "ta": "ta", "te": "te",
}

LANGUAGE_OPTIONS = [
    "English (en)", "French (fr)", "German (de)", "Spanish (es)",
    "Italian (it)", "Portuguese (pt)", "Dutch (nl)", "Polish (pl)",
    "Turkish (tr)", "Vietnamese (vi)", "Indonesian (id)", "Swedish (sv)",
    "Danish (da)", "Finnish (fi)", "Norwegian (no)", "Romanian (ro)",
    "Czech (cs)", "Hungarian (hu)", "Croatian (hr)", "Russian (ru)",
    "Ukrainian (uk)", "Bulgarian (bg)", "Greek (el)", "Arabic (ar)",
    "Persian (fa)", "Urdu (ur)", "Hindi (hi)", "Japanese (ja)",
    "Chinese (zh)", "Korean (ko)", "Thai (th)", "Tamil (ta)", "Telugu (te)",
]


def normalize_source_language(value):
    raw = str(value or "").strip().casefold()
    match = re.search(r"\(([a-z]{2,3})\)", raw)
    code = match.group(1) if match else raw
    code = LANGUAGE_ALIASES.get(code, code)
    if code not in M2M100_LANG_CODES:
        return None
    return code


def get_ocr_profile(language):
    if language == "en":
        return ("PP-OCRv6", "en", "TINY")
    if language in OCR_V6_LANGS:
        return ("PP-OCRv6", language, "TINY")
    if language in OCR_V5_GROUPS:
        return ("PP-OCRv5", OCR_V5_GROUPS[language], "MOBILE")
    return None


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
        self.m2m_model = None
        self.m2m_spm = None

    def load(self):
        if self.model is not None:
            return

        import shutil
        import zipfile
        import ctranslate2
        from huggingface_hub import hf_hub_download
        from huggingface_hub.utils import disable_progress_bars
        disable_progress_bars()
        import sentencepiece as spm

        models_dir = DATA / "models"
        models_dir.mkdir(parents=True, exist_ok=True)
        model_dir = models_dir / "opus-mt-en-ar"
        model_bin = next(model_dir.rglob("model.bin"), None) if model_dir.exists() else None

        if model_bin is None:
            archive = hf_hub_download(
                repo_id=self.MODEL_REPO,
                filename=self.MODEL_FILE,
                revision=self.MODEL_REVISION,
                cache_dir=str(DATA / "hf_cache"),
            )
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

        required = ("config.json", "model.bin", "shared_vocabulary.json", "source.spm", "target.spm")
        missing = [name for name in required if not (model_dir / name).is_file()]
        if missing:
            raise RuntimeError("ملفات نموذج OPUS-MT ناقصة: " + ", ".join(missing))

        self.source_spm = spm.SentencePieceProcessor(model_file=str(model_dir / "source.spm"))
        self.target_spm = spm.SentencePieceProcessor(model_file=str(model_dir / "target.spm"))
        self.model = ctranslate2.Translator(
            str(model_dir),
            device="cpu",
            compute_type="int8",
            inter_threads=1,
            intra_threads=max(1, min(4, os.cpu_count() or 2)),
        )

    def load_multilingual(self):
        if self.m2m_model is not None and self.m2m_spm is not None:
            return

        import ctranslate2
        import sentencepiece as spm
        from huggingface_hub import snapshot_download
        from huggingface_hub.utils import disable_progress_bars

        disable_progress_bars()
        model_dir = Path(snapshot_download(
            repo_id="mydubber-org/m2m100-418M-ct2-int8",
            revision="main",
            cache_dir=str(DATA / "hf_cache"),
            allow_patterns=[
                "config.json", "model.bin", "shared_vocabulary.json",
                "sentencepiece.bpe.model", "LICENSE",
            ],
        ))
        required = ("config.json", "model.bin", "shared_vocabulary.json", "sentencepiece.bpe.model")
        missing = [name for name in required if not (model_dir / name).is_file()]
        if missing:
            raise RuntimeError("ملفات نموذج M2M100 ناقصة: " + ", ".join(missing))

        self.m2m_spm = spm.SentencePieceProcessor(model_file=str(model_dir / "sentencepiece.bpe.model"))
        self.m2m_model = ctranslate2.Translator(
            str(model_dir), device="cpu", compute_type="int8",
            inter_threads=1, intra_threads=max(1, min(4, os.cpu_count() or 2)),
        )

    def translate(self, game, terms, text, source_lang="en"):
        if source_lang != "en":
            return self.translate_multilingual(game, text, source_lang)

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

    def translate_multilingual(self, game, text, source_lang):
        if source_lang not in M2M100_LANG_CODES:
            raise RuntimeError("رمز اللغة غير مدعوم في نموذج الترجمة.")
        ck = "m2m100|" + source_lang + "|" + game + "|" + text
        if ck in self.cache:
            return self.cache[ck]
        self.load_multilingual()

        started = time.perf_counter()
        try:
            source_tokens = ["__" + source_lang + "__"] + self.m2m_spm.encode(text, out_type=str) + ["</s>"]
            result = self.m2m_model.translate_batch(
                [source_tokens], target_prefix=[["__ar__"]],
                beam_size=1, max_decoding_length=128,
            )
            target_tokens = result[0].hypotheses[0]
            if target_tokens and target_tokens[0] == "__ar__":
                target_tokens = target_tokens[1:]
            output = self.m2m_spm.decode(target_tokens).strip()
        except Exception as error:
            raise RuntimeError("M2M100 local translation: " + str(error)[:400]) from error

        self.last_metrics = {"mode": "m2m100-int8-cpu", "total_s": time.perf_counter() - started}
        if not output:
            raise RuntimeError("نموذج M2M100 أعاد ترجمة فارغة.")
        self.cache[ck] = output
        if len(self.cache) > 300:
            self.cache.clear()
            self.cache[ck] = output
        self.last = text
        return output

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
        source_lang = cfg.get("source_lang", "en")
        tr = Translator()
        license_client = LicenseClient(cfg.get("server_url", DEFAULTS["server_url"]))
        self.status("جاري تجهيز نموذج الترجمة المحلي...")

        try:
            if source_lang not in M2M100_LANG_CODES or get_ocr_profile(source_lang) is None:
                raise RuntimeError("لغة النص المحددة لا يدعمها قارئ الشاشة حالياً.")
            model_load_started = time.perf_counter()
            if source_lang == "en":
                tr.load()
            else:
                tr.load_multilingual()
            log(
                "translation model ready for " + source_lang +
                " load=" + str(round(time.perf_counter() - model_load_started, 2)) + "s"
            )
            ready_event.set()
        except Exception as error:
            log("translation model load error: " + traceback.format_exc())
            self.status("تعذر تجهيز نموذج الترجمة: " + str(error))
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
                translated = tr.translate(game, terms, text, source_lang=source_lang)
                translate_seconds = time.perf_counter() - t1
                if suspicious_translation(translated, text):
                    log(
                        "translation rejected as repetitive/invalid " +
                        "translate=" + str(round(translate_seconds, 3)) + "s input=" + text[:180]
                    )
                    continue
                metrics = tr.last_metrics
                log(
                    "translation worker=1 mode=" + str(metrics.get("mode", "local")) +
                    " queue=" + str(round(queue_wait_s, 2)) + "s " +
                    "translate=" + str(round(metrics.get("total_s", translate_seconds), 3)) +
                    "s: " + translated
                )
            except Exception as error:
                log("local translate error: " + str(error))
                self.status("تعذرت الترجمة: " + str(error))
                continue

            try:
                usage = license_client.consume(
                    cfg.get("license_code", ""), cfg.get("device_id", ""),
                    count_source_words(text),
                )
            except LicenseError as error:
                log("license consume rejected: " + str(error))
                if "wordsLeft" in error.data:
                    self.ui_q.put(("balance", error.data.get("wordsLeft", 0), None, error.data.get("plan", "")))
                self.ui_q.put(("license_blocked", str(error)))
                ev.set()
                break
            except Exception:
                log("license server unavailable: " + traceback.format_exc())
                self.ui_q.put(("license_blocked", "تعذر الاتصال بخادم الترخيص؛ أوقفت الترجمة لحماية الرصيد."))
                ev.set()
                break

            self.ui_q.put(("balance", usage.get("wordsLeft", 0), usage.get("quota"), usage.get("plan", "")))
            self.ui_q.put(("sub", translated, show))
            self.ui_q.put(("last_translation", translate_seconds))
            self.status("شغّال ✓")

    def _run_screen(self, cfg, ev):
        try:
            self.status("جاري تجهيز قارئ الترجمة على الشاشة...")
            from mss import MSS
            from rapidocr import ModelType, OCRVersion, RapidOCR
            import cv2

            # Subtitles are short English lines: use the lightweight PP-OCRv6
            # models, skip the 180-degree classifier, and never upscale the tiny ROI
            # to the detector's default 736px minimum side.
            source_lang = cfg.get("source_lang", "en")
            profile = get_ocr_profile(source_lang)
            if profile is None:
                raise RuntimeError("قارئ الشاشة لا يدعم هذه اللغة حالياً. اختر لغة مدعومة من القائمة.")
            version, rec_lang, rec_model_name = profile
            rec_model = getattr(ModelType, rec_model_name)
            ocr_params = {
                "Global.use_cls": False,
                "Det.model_type": ModelType.TINY,
                "Rec.model_type": rec_model,
                "Det.limit_type": "max",
                "Det.limit_side_len": 960,
                "EngineConfig.onnxruntime.intra_op_num_threads": max(1, min(4, os.cpu_count() or 4)),
                "EngineConfig.onnxruntime.inter_op_num_threads": 1,
                "EngineConfig.onnxruntime.enable_cpu_mem_arena": True,
            }
            if source_lang != "en":
                if version == "PP-OCRv5":
                    ocr_params.update({
                        "Det.lang_type": "multi",
                        "Det.ocr_version": OCRVersion.PPOCRV5,
                        "Det.model_type": ModelType.MOBILE,
                        "Rec.lang_type": rec_lang,
                        "Rec.ocr_version": OCRVersion.PPOCRV5,
                        "Rec.model_type": ModelType.MOBILE,
                    })
                else:
                    ocr_params.update({
                        "Det.lang_type": rec_lang,
                        "Det.ocr_version": OCRVersion.PPOCRV6,
                        "Rec.lang_type": rec_lang,
                        "Rec.ocr_version": OCRVersion.PPOCRV6,
                    })
            ocr_load_started = time.perf_counter()
            ocr = RapidOCR(params=ocr_params)
            log("OCR model ready load=" + str(round(time.perf_counter() - ocr_load_started, 2)) + "s")
            monitor_region = DEFAULTS["ocr_region"]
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
                top = monitor_top + int(monitor_height * float(monitor_region.get("y", 0.60)))
                width = max(100, int(monitor_width * float(monitor_region.get("w", 1))))
                height = max(70, int(monitor_height * float(monitor_region.get("h", 0.40))))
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

                self.status("جاري تجهيز نموذج الترجمة المحلي...")
                threading.Thread(
                    target=self._translator_thread,
                    args=(cfg, ev, tq, translator_ready),
                    daemon=True,
                ).start()
                while not translator_ready.wait(0.1):
                    if ev.is_set():
                        return
                if ev.is_set():
                    return
                self.status("المترجم جاهز ✓ | قراءة النص من الشاشة")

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
                        if len(line) > 140:
                            continue
                        if re.search(r"(https?://|www\\.|[a-z0-9-]+\\.(com|net|org|io)\\b)", line, re.IGNORECASE):
                            continue
                        if re.search(r"type here to search|partly sunny|search the web", line, re.IGNORECASE):
                            continue
                        if not valid_ocr_text(line, source_lang):
                            continue

                        lines.append(line)
                    found = " ".join(lines).strip()
                    if not valid_ocr_text(found, source_lang):
                        found = ""
                    normalized = re.sub(r"[^\w']+", " ", found.casefold(), flags=re.UNICODE).strip()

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
                            # لا تحذف الجمل المنتظرة: ترجمة OPUS-MT قد تستغرق عدة ثوانٍ،
                            # وحذف الطابور هنا كان يُسقط كل جملة تصل أثناء ترجمة الجملة السابقة.
                            item = (subtitle_seq, found, game, terms, time.perf_counter())
                            # Keep only the newest pending subtitle; avoid stale translation backlog.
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
    # Desktop dashboard. The actual in-game overlay remains a native Tk window
    # to preserve its transparent-color and click-through behavior.
    def __init__(self):
        self.cfg = load_cfg()
        self.ui_q = queue.Queue()
        self.engine = Engine(self.ui_q)
        self.running = False
        self.hide_at = 0.0
        self.ct_done = False
        self.license_data = None
        self.license_client = LicenseClient(self.cfg.get("server_url"))

        ctk.set_appearance_mode("Light")
        ctk.set_default_color_theme("blue")

        r = self.root = ctk.CTk()
        r.title("GameTranslate | مترجم الألعاب")
        r.geometry("580x740")
        r.minsize(520, 650)
        r.configure(fg_color="#efe9dc")

        heading = ctk.CTkFrame(r, fg_color="transparent")
        heading.pack(fill="x", padx=26, pady=(18, 12))
        ctk.CTkLabel(
            heading, text="GameTranslate", font=("Segoe UI", 26, "bold"),
            text_color="#14243d", anchor="e"
        ).pack(fill="x")
        ctk.CTkLabel(
            heading, text="مترجم الألعاب الفوري", font=("Segoe UI", 14),
            text_color="#596477", anchor="e"
        ).pack(fill="x", pady=(1, 0))

        body = ctk.CTkScrollableFrame(
            r, fg_color="transparent", corner_radius=0,
            scrollbar_button_color="#c9c1b4",
            scrollbar_button_hover_color="#a9a091"
        )
        body.pack(fill="both", expand=True, padx=18, pady=(0, 4))

        # License key card
        key_card = ctk.CTkFrame(
            body, fg_color="#f7f3eb", corner_radius=18,
            border_width=1, border_color="#d8d0c2"
        )
        key_card.pack(fill="x", pady=(0, 12))
        ctk.CTkLabel(
            key_card, text="تفعيل الاشتراك", font=("Segoe UI", 17, "bold"),
            text_color="#14243d", anchor="e"
        ).pack(fill="x", padx=18, pady=(15, 8))
        ctk.CTkLabel(
            key_card, text="الصق مفتاح الاشتراك الذي حصلت عليه",
            font=("Segoe UI", 12), text_color="#596477", anchor="e"
        ).pack(fill="x", padx=18, pady=(0, 6))

        key_row = ctk.CTkFrame(key_card, fg_color="transparent")
        key_row.pack(fill="x", padx=18, pady=(0, 10))
        self.key_var = tk.StringVar(value=self.cfg.get("license_code", ""))
        self.key_entry = ctk.CTkEntry(
            key_row, textvariable=self.key_var,
            placeholder_text="GT-XXXX-XXXX", height=42,
            corner_radius=10, border_width=1, border_color="#c9c1b4",
            fg_color="#fffdf8", text_color="#14243d",
            font=("Consolas", 13), justify="center"
        )
        self.key_entry.pack(side="right", fill="x", expand=True, padx=(0, 8))
        self.paste_button = ctk.CTkButton(
            key_row, text="لصق", width=74, height=42, corner_radius=10,
            fg_color="#14243d", hover_color="#243b60",
            font=("Segoe UI", 12, "bold"), command=self.paste_license
        )
        self.paste_button.pack(side="left")

        self.claim_button = ctk.CTkButton(
            key_card, text="تفعيل المفتاح", command=self.claim_license,
            height=44, corner_radius=12, font=("Segoe UI", 14, "bold"),
            fg_color="#e5336b", hover_color="#c92759", text_color="#ffffff"
        )
        self.claim_button.pack(fill="x", padx=18, pady=(0, 16))

        # Current plan and quota
        plan_card = ctk.CTkFrame(
            body, fg_color="#f7f3eb", corner_radius=18,
            border_width=1, border_color="#d8d0c2"
        )
        plan_card.pack(fill="x", pady=(0, 12))
        ctk.CTkLabel(
            plan_card, text="حسابك", font=("Segoe UI", 17, "bold"),
            text_color="#14243d", anchor="e"
        ).pack(fill="x", padx=18, pady=(14, 6))
        self.plan_var = tk.StringVar(value="الباقة: غير مفعّلة")
        ctk.CTkLabel(
            plan_card, textvariable=self.plan_var,
            font=("Segoe UI", 14, "bold"), text_color="#14243d",
            anchor="e"
        ).pack(fill="x", padx=18, pady=(0, 4))
        self.plan_balance_var = tk.StringVar(value="الرصيد المتبقي: —")
        ctk.CTkLabel(
            plan_card, textvariable=self.plan_balance_var,
            font=("Segoe UI", 13), text_color="#596477", anchor="e"
        ).pack(fill="x", padx=18, pady=(0, 14))

        # Pro source language selector. CTkComboBox accepts either a listed
        # language or a typed ISO-639 code/name.
        self.language_card = ctk.CTkFrame(
            body, fg_color="#f7f3eb", corner_radius=18,
            border_width=1, border_color="#d8d0c2"
        )
        ctk.CTkLabel(
            self.language_card, text="لغة النص — Pro",
            font=("Segoe UI", 15, "bold"), text_color="#14243d", anchor="e"
        ).pack(fill="x", padx=18, pady=(13, 3))
        ctk.CTkLabel(
            self.language_card, text="اختر اللغة أو اكتب اسمها / رمزها. الترجمة دائماً إلى العربية.",
            font=("Segoe UI", 11), text_color="#596477", anchor="e",
            wraplength=485, justify="right"
        ).pack(fill="x", padx=18, pady=(0, 8))
        self.language_var = tk.StringVar(value=self.language_display(self.cfg.get("source_lang", "en")))
        self.language_combo = ctk.CTkComboBox(
            self.language_card, values=LANGUAGE_OPTIONS,
            variable=self.language_var, command=self.change_language,
            state="normal", height=40, corner_radius=10,
            border_color="#c9c1b4", fg_color="#fffdf8",
            text_color="#14243d", button_color="#14243d",
            button_hover_color="#243b60", dropdown_fg_color="#f7f3eb",
            dropdown_text_color="#14243d", font=("Segoe UI", 12)
        )
        self.language_combo.pack(fill="x", padx=18, pady=(0, 14))
        self.language_combo.bind("<Return>", self.apply_typed_language)
        self.language_combo.bind("<FocusOut>", self.apply_typed_language)

        # Engine info
        engine_card = ctk.CTkFrame(
            body, fg_color="#efe9dc", corner_radius=15,
            border_width=1, border_color="#ded6c9"
        )
        engine_card.pack(fill="x", pady=(0, 12))
        ctk.CTkLabel(
            engine_card, text="محرك الترجمة", font=("Segoe UI", 12, "bold"),
            text_color="#596477", anchor="e"
        ).pack(fill="x", padx=15, pady=(11, 2))
        self.engine_info_var = tk.StringVar(value="OPUS-MT محلي  ·  English → Arabic")
        ctk.CTkLabel(
            engine_card, textvariable=self.engine_info_var,
            font=("Segoe UI", 13, "bold"), text_color="#14243d", anchor="e"
        ).pack(fill="x", padx=15, pady=(0, 3))
        ctk.CTkLabel(
            engine_card, text="التقاط النص المكتوب داخل اللعبة باستخدام OCR",
            font=("Segoe UI", 11), text_color="#596477", anchor="e"
        ).pack(fill="x", padx=15, pady=(0, 11))

        self.btn = ctk.CTkButton(
            body, text="تشغيل الترجمة", command=self.toggle,
            height=48, corner_radius=13, font=("Segoe UI", 15, "bold"),
            fg_color="#e5336b", hover_color="#c92759",
            text_color="#ffffff"
        )
        self.btn.pack(fill="x", pady=(0, 12))

        # Status and translation duration are intentionally separate labels:
        # this prevents the duration from being clipped by a one-line label.
        status_card = ctk.CTkFrame(
            body, fg_color="#f7f3eb", corner_radius=15,
            border_width=1, border_color="#d8d0c2"
        )
        status_card.pack(fill="x", pady=(0, 14))
        self.status_var = tk.StringVar(value="الحالة: متوقف")
        self.status_label = ctk.CTkLabel(
            status_card, textvariable=self.status_var,
            font=("Segoe UI", 12, "bold"), text_color="#14243d",
            anchor="e", justify="right", wraplength=480, height=42
        )
        self.status_label.pack(fill="x", padx=15, pady=(10, 2))
        self.last_translation_var = tk.StringVar(value="آخر ترجمة: —")
        self.last_translation_label = ctk.CTkLabel(
            status_card, textvariable=self.last_translation_var,
            font=("Segoe UI", 11), text_color="#596477",
            anchor="e", justify="right", wraplength=480, height=26
        )
        self.last_translation_label.pack(fill="x", padx=15, pady=(0, 10))

        # Temporary debug balance, pinned to the lower-right corner.
        footer = ctk.CTkFrame(r, fg_color="transparent")
        footer.pack(fill="x", padx=22, pady=(0, 12))
        self.balance_debug_var = tk.StringVar(value="الرصيد: — كلمة")
        self.balance_debug_label = ctk.CTkLabel(
            footer, textvariable=self.balance_debug_var,
            font=("Segoe UI", 11, "bold"), text_color="#e5336b",
            anchor="e"
        )
        self.balance_debug_label.pack(side="right")

        # The overlay appearance, size and click-through behavior are unchanged.
        o = self.overlay = tk.Toplevel(r)
        o.overrideredirect(True)
        o.attributes("-topmost", True)
        o.attributes("-alpha", 0.85)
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
        self.sub_label = tk.Label(
            o, text="", fg="white", bg="black", font=("Segoe UI", 24, "bold"),
            wraplength=self.overlay_width - 16, justify="center", anchor="s"
        )
        self.sub_label.pack(side="bottom", padx=8, pady=(0, 24))
        o.withdraw()

        r.protocol("WM_DELETE_WINDOW", self.close)
        r.after(100, self.poll)
        if self.cfg.get("license_code"):
            r.after(250, lambda: self._begin_activation(self.cfg["license_code"]))

    @staticmethod
    def language_display(code):
        for item in LANGUAGE_OPTIONS:
            match = re.search(r"\(([a-z]{2,3})\)", item)
            if match and match.group(1) == code:
                return item
        return "English (en)" if code == "en" else str(code)

    def paste_license(self):
        try:
            self.key_var.set(self.root.clipboard_get().strip())
        except tk.TclError:
            self.status_var.set("الحالة: الحافظة فارغة.")

    def claim_license(self):
        code = self.key_var.get().strip().upper()
        if not code:
            self.status_var.set("الحالة: الصق مفتاح الاشتراك أولاً.")
            return
        self._begin_activation(code)

    def _begin_activation(self, code):
        self.license_data = None
        self.plan_var.set("الباقة: جاري التحقق...")
        self.plan_balance_var.set("الرصيد المتبقي: —")
        self.balance_debug_var.set("الرصيد: — كلمة")
        self.btn.configure(state="disabled")
        self.claim_button.configure(state="disabled", text="جارٍ التحقق...")
        self.status_var.set("الحالة: جاري التحقق من المفتاح...")
        threading.Thread(
            target=self._activate_worker, args=(code,), daemon=True
        ).start()

    def _activate_worker(self, code):
        try:
            result = self.license_client.activate(code, self.cfg.get("device_id", ""))
            self.ui_q.put(("license_activated", code, result))
        except LicenseError as error:
            self.ui_q.put(("license_error", str(error)))
        except Exception as error:
            self.ui_q.put(("license_error", "تعذر تفعيل المفتاح: " + str(error)))

    def update_balance(self, words_left, quota=None, plan=None):
        try:
            remaining = int(words_left)
        except (TypeError, ValueError):
            remaining = 0
        self.plan_balance_var.set("الرصيد المتبقي: " + format(remaining, ",") + " كلمة")
        self.balance_debug_var.set("الرصيد: " + format(remaining, ",") + " كلمة")
        if self.license_data is not None:
            self.license_data["wordsLeft"] = remaining
            if quota:
                self.license_data["quota"] = quota

    def apply_license_ui(self, data):
        self.license_data = data
        plan = data.get("plan", "free")
        plan_name = data.get("planName", plan.title())
        quota = int(data.get("quota", 0) or 0)
        period = "شهرياً" if data.get("monthly") else "مرة واحدة"
        self.plan_var.set(
            "الباقة: " + plan_name + "  ·  " +
            format(quota, ",") + " كلمة " + period
        )
        self.update_balance(data.get("wordsLeft", 0), quota, plan)

        if plan == "pro" and data.get("multilingual"):
            self.language_card.pack(fill="x", pady=(0, 12), before=self.btn)
            saved_language = normalize_source_language(self.language_var.get()) or self.cfg.get("source_lang", "en")
            if get_ocr_profile(saved_language) is None:
                saved_language = "en"
                self.language_var.set("English (en)")
            self.cfg["source_lang"] = saved_language
        else:
            self.language_card.pack_forget()
            self.cfg["source_lang"] = "en"
            self.language_var.set("English (en)")
        self.update_engine_info()
        self.btn.configure(state="normal")

    def update_engine_info(self):
        source_lang = self.cfg.get("source_lang", "en")
        if source_lang == "en":
            self.engine_info_var.set("OPUS-MT محلي  ·  English → Arabic")
        else:
            self.engine_info_var.set("M2M100 متعدد اللغات · " + source_lang + " → Arabic")

    def change_language(self, value):
        if not self.license_data or self.license_data.get("plan") != "pro":
            return
        code = normalize_source_language(value)
        if not code:
            self.status_var.set("الحالة: اكتب رمز لغة صحيحاً مثل fr أو ja.")
            return
        if get_ocr_profile(code) is None:
            self.status_var.set("الحالة: هذه اللغة غير مدعومة حالياً في OCR للشاشة.")
            return
        self.cfg["source_lang"] = code
        self.language_var.set(self.language_display(code))
        save_cfg(self.cfg)
        self.update_engine_info()
        self.status_var.set("الحالة: لغة المصدر " + code + " → العربية.")

    def apply_typed_language(self, _event=None):
        self.change_language(self.language_combo.get())

    def toggle(self):
        if self.running:
            self.engine.stop()
            self.set_stopped("متوقف")
            return

        if not self.license_data or not self.cfg.get("license_code"):
            self.status_var.set("الحالة: فعّل مفتاح الاشتراك أولاً.")
            return
        if int(self.license_data.get("wordsLeft", 0) or 0) <= 0:
            self.status_var.set("الحالة: رصيد الكلمات منتهٍ.")
            return
        if self.license_data.get("plan") != "pro":
            self.cfg["source_lang"] = "en"
        if get_ocr_profile(self.cfg.get("source_lang", "en")) is None:
            self.status_var.set("الحالة: لغة OCR غير مدعومة.")
            return

        self.save_settings()
        self.running = True
        self.btn.configure(text="إيقاف الترجمة")
        self.status_var.set("الحالة: جاري تشغيل الترجمة...")
        self.last_translation_var.set("آخر ترجمة: —")
        self.engine.start(dict(self.cfg))

    def save_settings(self):
        self.cfg["license_code"] = self.key_var.get().strip().upper()
        self.cfg["model"] = "screen"
        save_cfg(self.cfg)

    def set_stopped(self, text):
        self.running = False
        self.btn.configure(text="تشغيل الترجمة")
        self.status_var.set("الحالة: " + text)

    def poll(self):
        try:
            while True:
                message = self.ui_q.get_nowait()
                kind = message[0]
                if kind == "status":
                    self.status_var.set("الحالة: " + message[1])
                elif kind == "stopped":
                    self.running = False
                    self.btn.configure(text="تشغيل الترجمة")
                elif kind == "license_activated":
                    code, data = message[1], message[2]
                    self.cfg["license_code"] = code
                    self.apply_license_ui(data)
                    save_cfg(self.cfg)
                    self.key_var.set(code)
                    self.claim_button.configure(state="normal", text="تم التفعيل ✓")
                    self.status_var.set("الحالة: تم تفعيل الاشتراك بنجاح.")
                elif kind == "license_error":
                    self.claim_button.configure(state="normal", text="تفعيل المفتاح")
                    self.status_var.set("الحالة: " + message[1])
                elif kind == "balance":
                    self.update_balance(message[1], message[2], message[3])
                elif kind == "license_blocked":
                    self.running = False
                    self.btn.configure(text="تشغيل الترجمة")
                    self.status_var.set("الحالة: " + message[1])
                elif kind == "last_translation":
                    self.last_translation_var.set(
                        "آخر ترجمة: " + format(float(message[1]), ".2f") + " ثانية"
                    )
                elif kind == "hide":
                    self.overlay.withdraw()
                    self.hide_at = 0.0
                elif kind == "sub":
                    self.sub_label.config(text=message[1], wraplength=self.overlay_width - 16)
                    self.overlay.geometry(
                        f"{self.overlay_width}x{self.overlay_height}+{self.overlay_x}+{self.overlay_y}"
                    )
                    self.overlay.deiconify()
                    self.overlay.attributes("-topmost", True)
                    self.overlay.lift()
                    if not self.ct_done:
                        make_clickthrough(self.overlay)
                        self.ct_done = True
                    self.hide_at = time.time() + float(message[2])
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
