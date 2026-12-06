use serde::Deserialize;
use std::collections::HashMap;

const EMBEDDED: &str = include_str!("../glossaries/glossary.json");

#[derive(Deserialize, Default)]
struct Game {
    #[serde(default)]
    exe: Vec<String>,
    #[serde(default)]
    terms: HashMap<String, String>,
}

#[derive(Deserialize)]
pub struct Glossary {
    general: HashMap<String, String>,
    games: HashMap<String, Game>,
}

impl Glossary {
    pub fn load() -> Self {
        // يقدر المستخدم يعدّل الملف بجانب exe
        let ext = crate::config::exe_dir().join("glossaries").join("glossary.json");
        let text = std::fs::read_to_string(ext).unwrap_or_else(|_| EMBEDDED.to_string());
        serde_json::from_str(&text).unwrap_or_else(|_| serde_json::from_str(EMBEDDED).unwrap())
    }

    /// يرجع (اسم اللعبة, المصطلحات) حسب اسم العملية
    pub fn for_exe(&self, exe: &str) -> (String, Vec<(String, String)>) {
        let exe = exe.to_lowercase();
        let mut name = "غير معروفة".to_string();
        let mut terms: Vec<(String, String)> =
            self.general.iter().map(|(k, v)| (k.clone(), v.clone())).collect();
        for (g, game) in &self.games {
            if game.exe.iter().any(|e| e.to_lowercase() == exe) {
                name = g.clone();
                terms.extend(game.terms.iter().map(|(k, v)| (k.clone(), v.clone())));
            }
        }
        (name, terms)
    }
}
