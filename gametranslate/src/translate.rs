use crate::config::Config;
use anyhow::{anyhow, Result};
use serde_json::json;
use std::collections::HashMap;

pub struct Translator {
    cfg: Config,
    cache: HashMap<String, String>,
    agent: ureq::Agent,
    history: Vec<String>,
}

impl Translator {
    pub fn new(cfg: Config) -> Self {
        let agent = ureq::AgentBuilder::new()
            .timeout(std::time::Duration::from_secs(12))
            .build();
        Self { cfg, cache: HashMap::new(), agent, history: vec![] }
    }

    pub fn translate(&mut self, game: &str, terms: &[(String, String)], text: &str) -> Result<String> {
        let key = format!("{game}|{text}");
        if let Some(c) = self.cache.get(&key) {
            return Ok(c.clone());
        }
        if self.cfg.api_key.is_empty() {
            return Err(anyhow!("ما في api_key في config.toml"));
        }
        let glossary = terms
            .iter()
            .map(|(k, v)| format!("- {k} = {v}"))
            .collect::<Vec<_>>()
            .join("\n");
        let ctx = self.history.join("\n");
        let system = format!(
            "أنت مترجم محترف لحوارات ألعاب الفيديو. ستستلم جملة منطوقة داخل لعبة (اللغة قد تكون أي لغة) وترجمها إلى العربية الطبيعية الواقعية كما يقولها لاعب أو شخصية في اللعبة، وليس ترجمة حرفية. \
             انتبه لسياق الألعاب: checkpoint تعني نقطة حفظ وليست حاجز أمني، وهكذا لباقي المصطلحات. \
             اللعبة الحالية: {game}.\nقاموس المصطلحات (التزم به):\n{glossary}\n\
             الجمل السابقة للسياق:\n{ctx}\n\
             أجب بالترجمة العربية فقط، بدون شرح أو علامات اقتباس."
        );
        let resp: serde_json::Value = if self.cfg.provider == "anthropic" {
            let body = json!({
                "model": self.cfg.model, "max_tokens": 300, "system": system,
                "messages": [{"role": "user", "content": text}]
            });
            self.agent
                .post("https://api.anthropic.com/v1/messages")
                .set("x-api-key", &self.cfg.api_key)
                .set("anthropic-version", "2023-06-01")
                .send_json(body)
                .map_err(|e| anyhow!("فشل الاتصال: {e}"))?
                .into_json()?
        } else {
            // DeepSeek (متوافق مع صيغة OpenAI)
            let body = json!({
                "model": self.cfg.model, "max_tokens": 300, "temperature": 0.3, "stream": false,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": text}
                ]
            });
            self.agent
                .post("https://api.deepseek.com/chat/completions")
                .set("Authorization", &format!("Bearer {}", self.cfg.api_key))
                .send_json(body)
                .map_err(|e| anyhow!("فشل الاتصال: {e}"))?
                .into_json()?
        };
        let out = if self.cfg.provider == "anthropic" {
            resp["content"][0]["text"].as_str()
        } else {
            resp["choices"][0]["message"]["content"].as_str()
        }
        .ok_or_else(|| anyhow!("رد غير متوقع"))?
        .trim()
        .to_string();
        self.cache.insert(key, out.clone());
        self.history.push(text.to_string());
        if self.history.len() > 3 {
            self.history.remove(0);
        }
        Ok(out)
    }
}
