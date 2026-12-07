#![windows_subsystem = "windows"]
mod asr;
mod audio;
mod config;
mod gamedetect;
mod glossary;
mod log;
mod overlay;
mod translate;
mod ui;
mod vad;

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc::{self, RecvTimeoutError};
use std::time::Duration;
use windows::Win32::System::Threading::{GetCurrentProcess, SetPriorityClass, BELOW_NORMAL_PRIORITY_CLASS};

static GEN: AtomicU64 = AtomicU64::new(0);

pub fn start_worker(key: String) {
    let my = GEN.fetch_add(1, Ordering::SeqCst) + 1;
    let mut cfg = config::load();
    if !key.is_empty() {
        cfg.api_key = key;
    }
    std::thread::spawn(move || {
        let r = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| worker(cfg, my)));
        match r {
            Ok(Ok(())) => {}
            Ok(Err(e)) => {
                log::log(&format!("ERROR: {e:?}"));
                ui::status(&format!("خطأ: {e}"));
                overlay::show(format!("خطأ: {e}"), 10);
            }
            Err(_) => ui::status("حصل خلل داخلي - شوف الملف log.txt"),
        }
    });
}

pub fn stop_worker() {
    GEN.fetch_add(1, Ordering::SeqCst);
}

fn worker(cfg: config::Config, my: u64) -> anyhow::Result<()> {
    if cfg.api_key.is_empty() {
        anyhow::bail!("اكتب مفتاح API أولاً");
    }
    ui::status("جاري تحميل الموديل...");
    let model = {
        let p = std::path::Path::new(&cfg.whisper_model);
        if p.is_absolute() { p.to_path_buf() } else { config::exe_dir().join(p) }
    };
    log::log(&format!("loading model {}", model.display()));
    let mut asr = asr::Asr::new(&model.to_string_lossy(), cfg.threads)?;
    log::log("model loaded");
    let glossary = glossary::Glossary::load();
    let mut translator = translate::Translator::new(cfg.clone());
    let mut seg = vad::Segmenter::new(cfg.vad_threshold, cfg.silence_ms);

    let (tx, rx) = mpsc::channel::<Vec<f32>>();
    let _stream = audio::start(tx)?;
    log::log("audio started");
    ui::status("شغّال ✓ - شغّل اللعبة وراح تظهر الترجمة أسفل الشاشة");
    overlay::show("المترجم جاهز ✓".into(), 3);

    let mut chunks: u64 = 0;
    let mut peak: f32 = 0.0;
    let mut last = std::time::Instant::now();
    loop {
        if GEN.load(Ordering::SeqCst) != my {
            break;
        }
        if last.elapsed() >= Duration::from_secs(5) {
            log::log(&format!("audio: chunks={chunks} peak={peak:.4} threshold={}", cfg.vad_threshold));
            peak = 0.0;
            last = std::time::Instant::now();
        }
        let chunk = match rx.recv_timeout(Duration::from_millis(200)) {
            Ok(c) => c,
            Err(RecvTimeoutError::Timeout) => continue,
            Err(RecvTimeoutError::Disconnected) => break,
        };
        chunks += 1;
        for x in &chunk {
            if x.abs() > peak { peak = x.abs(); }
        }
        for utt in seg.push(&chunk) {
            log::log(&format!("utterance: {} samples", utt.len()));
            let text = match asr.transcribe(&utt) {
                Ok(t) if !t.is_empty() => t,
                Ok(_) => { log::log("asr: empty/filtered"); continue; }
                Err(e) => { log::log(&format!("asr error: {e}")); continue; }
            };
            let exe = gamedetect::foreground_exe().unwrap_or_default();
            let (game, terms) = glossary.for_exe(&exe);
            log::log(&format!("heard: {text}"));
            match translator.translate(&game, &terms, &text) {
                Ok(ar) => overlay::show(ar, cfg.show_seconds),
                Err(e) => {
                    ui::status(&format!("تعذرت الترجمة: {e}"));
                    overlay::show(format!("(تعذرت الترجمة) {text}"), cfg.show_seconds);
                }
            }
        }
    }
    Ok(())
}

fn main() {
    std::panic::set_hook(Box::new(|i| log::log(&format!("PANIC: {i}"))));
    log::log("app started");
    unsafe { let _ = SetPriorityClass(GetCurrentProcess(), BELOW_NORMAL_PRIORITY_CLASS); }
    ui::status("متوقف");
    std::thread::spawn(overlay::run);
    ui::run();
}
