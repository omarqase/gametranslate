use anyhow::Result;
use whisper_rs::{FullParams, SamplingStrategy, WhisperContext, WhisperContextParameters, WhisperState};

pub struct Asr {
    state: WhisperState,
    threads: i32,
}

impl Asr {
    pub fn new(model: &str, threads: i32) -> Result<Self> {
        let ctx = WhisperContext::new_with_params(model, WhisperContextParameters::default())
            .map_err(|e| anyhow::anyhow!("فشل تحميل موديل Whisper ({model}): {e:?}"))?;
        let state = ctx.create_state().map_err(|e| anyhow::anyhow!("{e:?}"))?;
        Ok(Self { state, threads })
    }

    /// يرجع النص بلغته الأصلية (اللغة تُكتشف تلقائياً)
    pub fn transcribe(&mut self, audio: &[f32]) -> Result<String> {
        let mut p = FullParams::new(SamplingStrategy::Greedy { best_of: 1 });
        p.set_n_threads(self.threads);
        p.set_language(None);
        p.set_translate(false);
        p.set_no_context(true);
        p.set_print_progress(false);
        p.set_print_realtime(false);
        p.set_print_special(false);
        p.set_print_timestamps(false);
        self.state.full(p, audio).map_err(|e| anyhow::anyhow!("{e:?}"))?;
        let n = self.state.full_n_segments().map_err(|e| anyhow::anyhow!("{e:?}"))?;
        let mut text = String::new();
        for i in 0..n {
            if let Ok(s) = self.state.full_get_segment_text(i) {
                text.push_str(&s);
            }
        }
        let t = text.trim().to_string();
        Ok(if is_junk(&t) { String::new() } else { t })
    }
}

// Whisper يهلوس أحياناً على الصمت/الموسيقى
fn is_junk(t: &str) -> bool {
    if t.chars().count() < 2 {
        return true;
    }
    if (t.starts_with('[') && t.ends_with(']')) || (t.starts_with('(') && t.ends_with(')')) {
        return true;
    }
    let l = t.to_lowercase();
    let core = l.trim_matches(|c: char| !c.is_alphanumeric());
    ["thanks for watching", "thank you for watching", "subscribe", "you"].contains(&core)
}
