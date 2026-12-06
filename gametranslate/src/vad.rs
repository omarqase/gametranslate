// كشف الكلام بالطاقة (RMS). خفيف جداً وبيناسب الأجهزة الضعيفة.
const FRAME: usize = 480; // 30ms @16k
const PREROLL: usize = 3200; // 200ms
const MIN_SPEECH: usize = 6400; // 400ms
const MAX_SEG: usize = 16_000 * 15;

pub struct Segmenter {
    thr: f32,
    end_silence: usize,
    pending: Vec<f32>,
    preroll: Vec<f32>,
    speech: Vec<f32>,
    in_speech: bool,
    silence: usize,
}

impl Segmenter {
    pub fn new(thr: f32, silence_ms: usize) -> Self {
        Self {
            thr,
            end_silence: 16 * silence_ms,
            pending: vec![],
            preroll: vec![],
            speech: vec![],
            in_speech: false,
            silence: 0,
        }
    }

    pub fn push(&mut self, samples: &[f32]) -> Vec<Vec<f32>> {
        let mut done = vec![];
        self.pending.extend_from_slice(samples);
        while self.pending.len() >= FRAME {
            let frame: Vec<f32> = self.pending.drain(..FRAME).collect();
            let rms = (frame.iter().map(|x| x * x).sum::<f32>() / FRAME as f32).sqrt();
            let voiced = rms > self.thr;
            if !self.in_speech {
                if voiced {
                    self.in_speech = true;
                    self.speech = std::mem::take(&mut self.preroll);
                    self.speech.extend_from_slice(&frame);
                    self.silence = 0;
                } else {
                    self.preroll.extend_from_slice(&frame);
                    if self.preroll.len() > PREROLL {
                        let cut = self.preroll.len() - PREROLL;
                        self.preroll.drain(..cut);
                    }
                }
            } else {
                self.speech.extend_from_slice(&frame);
                if voiced { self.silence = 0 } else { self.silence += FRAME }
                if self.silence >= self.end_silence || self.speech.len() >= MAX_SEG {
                    if self.speech.len().saturating_sub(self.silence) >= MIN_SPEECH {
                        done.push(std::mem::take(&mut self.speech));
                    }
                    self.speech.clear();
                    self.in_speech = false;
                    self.silence = 0;
                }
            }
        }
        done
    }
}
