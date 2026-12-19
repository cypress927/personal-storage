//! Select a small number of candidate clips for a second decode. Each
//! continuous run contributes its best time. A query never scans full movies.
use super::{Index, Signature};
use crate::core::{err, Result};
use crate::{photos, upload, video};
use serde::Serialize;
use std::path::Path;

const SAME: f64 = 0.84;
const SIMILAR: f64 = 0.58;
const CONTENT: f64 = 0.72;
const REFINE: f64 = 0.42;
const MAX_TIMES: usize = 24;

#[derive(PartialEq, Clone, Copy)]
pub(super) enum Mode {
    Auto,
    Same,
    Similar,
    Content,
}
impl Mode {
    pub fn parse(mode: &str) -> Result<Self> {
        Ok(match mode {
            "auto" => Self::Auto,
            "same" => Self::Same,
            "similar" => Self::Similar,
            "content" => Self::Content,
            _ => return err("请选择综合、相同画面、相似画面或相似内容"),
        })
    }
    pub fn uses_vector(self) -> bool {
        matches!(self, Self::Auto | Self::Content)
    }
    pub fn uses_layout(self) -> bool {
        self != Self::Content
    }
}

#[derive(Serialize, Clone, Debug)]
pub(super) struct Hit {
    pub score: f64,
    pub kind: &'static str,
    pub times: Vec<f64>,
}

#[derive(Debug, Clone, Copy)]
struct Point {
    time: f64,
    score: f64,
}

fn peaks(samples: impl IntoIterator<Item = (f64, f64)>, threshold: f64, gap: f64) -> Vec<Point> {
    let mut last = f64::NEG_INFINITY;
    let mut best = None::<Point>;
    let mut peaks = vec![];
    for (time, score) in samples {
        if score < threshold || time - last > gap {
            if let Some(p) = best.take() {
                peaks.push(p);
            }
        }
        if score >= threshold && best.is_none_or(|p| score > p.score) {
            best = Some(Point { time, score });
        }
        last = time;
    }
    if let Some(p) = best {
        peaks.push(p);
    }
    peaks.sort_by(|a, b| b.score.total_cmp(&a.score));
    peaks.truncate(MAX_TIMES);
    peaks
}

pub(super) struct Candidate {
    pub source: i64,
    object: String,
    step: u64,
    level: f64,
    points: Vec<Point>,
    closest: Option<Point>,
    semantic: Option<Hit>,
}

impl Candidate {
    pub fn new(source: i64, object: String, mode: Mode) -> Self {
        Self {
            source,
            object,
            step: 0,
            level: if mode == Mode::Same { SAME } else { SIMILAR },
            closest: None,
            points: vec![],
            semantic: None,
        }
    }
    pub fn compare(&mut self, index: &Index, query: &Signature) {
        self.step = index.step;
        self.points = peaks(
            (0..index.count()).map(|i| {
                let time = index.time(i);
                let score = query.score(&index.frame(i));
                if self.closest.is_none_or(|p| score > p.score) {
                    self.closest = Some(Point { time, score });
                }
                (time, score)
            }),
            self.level,
            self.step as f64,
        );
    }
    pub fn content(&mut self, raw: &str, vector: &[f64], video: bool) -> bool {
        let Some(scores) = photos::semantic::picture_scores(raw, vector) else {
            return false;
        };
        let peaks = peaks(scores, CONTENT, 1.);
        if let Some(best) = peaks.first() {
            // Image-to-image and text-to-image use different thresholds.
            // In combined results the strongest layout matches come first.
            self.semantic = Some(Hit {
                score: best.score.min(1.),
                kind: "content",
                times: if video {
                    peaks.iter().map(|p| p.time).collect()
                } else {
                    vec![]
                },
            });
        }
        true
    }
    pub fn priority(&self) -> Option<f64> {
        self.closest
            .map(|p| p.score)
            .filter(|&s| self.step > 0 && (REFINE..0.996).contains(&s))
    }
    pub fn refine(
        &mut self,
        root: &Path,
        query: &Signature,
        check: impl Fn() -> Result<bool>,
    ) -> Result<()> {
        let Some(mut peak) = self.closest else {
            return Ok(());
        };
        let radius = self.step as f64;
        let start = peak.time;
        video::near(
            root,
            &upload::object_path(root, &self.object)?,
            start,
            radius,
            check,
            |time, rgb| {
                let score = query.score(&Signature::from_rgb(rgb)?);
                if score > peak.score {
                    peak = Point { time, score };
                }
                Ok(())
            },
        )?;
        if peak.score >= self.level {
            self.points.retain(|p| (p.time - peak.time).abs() > radius);
            self.points.insert(0, peak);
            self.points.truncate(MAX_TIMES);
        }
        Ok(())
    }
    pub fn hit(self) -> Option<Hit> {
        if let Some(best) = self.points.first() {
            let same = best.score >= SAME;
            if !same && self.semantic.as_ref().is_some_and(|s| s.score > best.score) {
                return self.semantic;
            }
            return Some(Hit {
                score: best.score,
                kind: if same { "same" } else { "similar" },
                times: if self.step == 0 {
                    vec![]
                } else {
                    self.points.into_iter().map(|p| p.time).collect()
                },
            });
        }
        self.semantic
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn consecutive_hits_use_the_best_time_and_best_segment_first() {
        let items = peaks(
            [
                (0., 0.71),
                (1., 0.81),
                (2., 0.2),
                (3., 0.91),
                (4., 0.89),
                (10., 0.64),
            ],
            SIMILAR,
            1.,
        );
        assert_eq!(
            items.iter().map(|p| p.time).collect::<Vec<_>>(),
            vec![3., 1., 10.]
        );
    }
}
