// التقاط صوت النظام عبر WASAPI Loopback (cpal يفعّله تلقائياً لما نفتح جهاز الإخراج كمدخل)
use anyhow::{anyhow, bail, Result};
use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use cpal::SampleFormat;
use std::sync::mpsc::Sender;

pub const TARGET_SR: u32 = 16_000;

struct Resampler {
    ratio: f64,
    pos: f64,
}

impl Resampler {
    fn new(sr: u32) -> Self {
        Self { ratio: sr as f64 / TARGET_SR as f64, pos: 0.0 }
    }
    fn process(&mut self, input: &[f32]) -> Vec<f32> {
        let mut out = Vec::with_capacity((input.len() as f64 / self.ratio) as usize + 1);
        while self.pos < input.len() as f64 {
            let i = self.pos as usize;
            let f = (self.pos - i as f64) as f32;
            let a = input[i];
            let b = if i + 1 < input.len() { input[i + 1] } else { a };
            out.push(a + (b - a) * f);
            self.pos += self.ratio;
        }
        self.pos -= input.len() as f64;
        out
    }
}

fn downmix(data: &[f32], ch: usize) -> Vec<f32> {
    data.chunks(ch).map(|c| c.iter().sum::<f32>() / ch as f32).collect()
}

pub fn start(tx: Sender<Vec<f32>>) -> Result<cpal::Stream> {
    let host = cpal::default_host();
    let dev = host
        .default_output_device()
        .ok_or_else(|| anyhow!("ما لقيت جهاز صوت للإخراج"))?;
    let cfg = dev.default_output_config()?;
    let ch = cfg.channels() as usize;
    let mut rs = Resampler::new(cfg.sample_rate().0);
    let fmt = cfg.sample_format();
    crate::log::log(&format!("device: {:?} sr={} ch={} fmt={:?}", dev.name().unwrap_or_default(), cfg.sample_rate().0, ch, fmt));
    let sc: cpal::StreamConfig = cfg.into();
    let err_fn = |e| crate::log::log(&format!("audio error: {e}"));

    let stream = match fmt {
        SampleFormat::F32 => dev.build_input_stream(
            &sc,
            move |d: &[f32], _| {
                let out = rs.process(&downmix(d, ch));
                if !out.is_empty() {
                    let _ = tx.send(out);
                }
            },
            err_fn,
            None,
        )?,
        SampleFormat::I16 => dev.build_input_stream(
            &sc,
            move |d: &[i16], _| {
                let f: Vec<f32> = d.iter().map(|&x| x as f32 / 32768.0).collect();
                let out = rs.process(&downmix(&f, ch));
                if !out.is_empty() {
                    let _ = tx.send(out);
                }
            },
            err_fn,
            None,
        )?,
        other => bail!("صيغة صوت غير مدعومة: {other:?}"),
    };
    stream.play()?;
    Ok(stream)
}
