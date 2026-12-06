use serde::Deserialize;

#[derive(Deserialize, Clone)]
#[serde(default)]
pub struct Config {
    pub api_key: String,
    pub provider: String,
    pub model: String,
    pub whisper_model: String,
    pub threads: i32,
    pub vad_threshold: f32,
    pub silence_ms: usize,
    pub show_seconds: u64,
}

impl Default for Config {
    fn default() -> Self {
        Self {
            api_key: String::new(),
            provider: "deepseek".into(),
            model: "deepseek-chat".into(),
            whisper_model: "models/ggml-base.bin".into(),
            threads: 2,
            vad_threshold: 0.012,
            silence_ms: 600,
            show_seconds: 6,
        }
    }
}

pub fn exe_dir() -> std::path::PathBuf {
    std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|p| p.to_path_buf()))
        .unwrap_or_else(|| ".".into())
}

/// %APPDATA%\GameTranslate  (مكان الإعدادات، قابل للكتابة بدون صلاحيات)
pub fn data_dir() -> std::path::PathBuf {
    std::env::var("APPDATA")
        .map(|a| std::path::PathBuf::from(a).join("GameTranslate"))
        .unwrap_or_else(|_| exe_dir())
}

pub fn load() -> Config {
    let mut cfg: Config = [data_dir().join("config.toml"), exe_dir().join("config.toml")]
        .iter()
        .find_map(|p| std::fs::read_to_string(p).ok())
        .and_then(|s| toml::from_str(&s).ok())
        .unwrap_or_default();
    if let Ok(k) = std::fs::read_to_string(data_dir().join("apikey.txt")) {
        if !k.trim().is_empty() {
            cfg.api_key = k.trim().to_string();
        }
    }
    if cfg.api_key.is_empty() {
        if let Ok(k) = std::env::var("DEEPSEEK_API_KEY") {
            cfg.api_key = k;
        }
    }
    cfg
}

pub fn save_key(key: &str) {
    let d = data_dir();
    let _ = std::fs::create_dir_all(&d);
    let _ = std::fs::write(d.join("apikey.txt"), key.trim());
}
