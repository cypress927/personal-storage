//! Visual fingerprints belong to an immutable source. Query pictures never
//! become objects or files and never enter the upload queue.
mod rank;
mod search;
mod signature;
pub(crate) use search::search_image;

use crate::core::{err, Result};
use crate::video;
use serde_json::{json, Value};
use signature::{Signature, SIZE};
use std::fs;
use std::io::BufReader;
use std::path::Path;

const INVALID: &str = "视觉索引不完整或格式异常，请重建以图搜图索引";

// Each sample is exactly 32 bytes. The step is stored once, so an index
// remains readable after a setting change. Zero is reserved for stills.
struct Index {
    step: u64,
    data: Vec<u8>,
}

impl Index {
    fn frame(&self, i: usize) -> Signature {
        Signature(self.data[i * SIZE..(i + 1) * SIZE].try_into().unwrap())
    }
    fn count(&self) -> usize {
        self.data.len() / SIZE
    }
    fn time(&self, i: usize) -> f64 {
        (self.step * i as u64) as f64
    }
    fn read(value: &Value) -> Result<Self> {
        let Some(step) = value["step"].as_u64().filter(|&s| s <= video::MAX_INTERVAL) else {
            return err(INVALID);
        };
        let Some(raw) = value["frames"].as_str() else {
            return err(INVALID);
        };
        if value["version"] != 1
            || raw.is_empty()
            || !raw.len().is_multiple_of(SIZE * 2)
            || raw.len() > video::MAX_SAMPLES * SIZE * 2
            || (step == 0 && raw.len() != SIZE * 2)
        {
            return err(INVALID);
        }
        let Ok(data) = hex::decode(raw) else {
            return err(INVALID);
        };
        Ok(Self { step, data })
    }
    fn pack(self) -> Value {
        let keys = self.select();
        json!({"version":1,"step":self.step,"frames":hex::encode(self.data),"keys":keys})
    }

    // Reserve part of the budget for temporal coverage. Spend the rest on
    // cuts, preferring visually distinct scenes over repeated flashes.
    fn select(&self) -> Vec<usize> {
        if self.step == 0 {
            return vec![];
        }
        let n = self.count();
        if n <= 8 {
            return (0..n).collect();
        }
        let uniform = (n * self.step as usize)
            .div_ceil(120)
            .clamp(8, video::MAX_FRAMES / 2)
            .min(n);
        let mut keys = (0..uniform)
            .map(|i| i * (n - 1) / (uniform - 1))
            .collect::<Vec<_>>();
        let mut cuts = (1..n)
            .filter_map(|i| {
                let similarity = self.frame(i).score(&self.frame(i - 1));
                (similarity < 0.76).then_some((similarity, i))
            })
            .collect::<Vec<_>>();
        cuts.sort_by(|a, b| a.0.total_cmp(&b.0));
        for (_, i) in cuts {
            if keys.len() == video::MAX_FRAMES {
                break;
            }
            let frame = self.frame(i);
            if !keys.iter().any(|&k| self.frame(k).score(&frame) >= 0.94) {
                keys.push(i);
            }
        }
        keys.sort_unstable();
        keys
    }
}

pub(crate) fn build(
    root: &Path,
    path: &Path,
    video: bool,
    step: u64,
    check: impl Fn() -> Result<bool>,
) -> Result<Value> {
    if !check()? {
        return err("视觉索引任务已变更");
    }
    if !video {
        let meta = path.symlink_metadata()?;
        if !meta.is_file() || meta.len() > 128 * 1024 * 1024 {
            return err("原图不可用或超过 128 MiB");
        }
        let image = signature::decode(BufReader::new(fs::File::open(path)?), 32_000_000)?;
        let sig = Signature::from_rgb(&signature::pixels(&image, 32))?;
        return Ok(Index {
            step: 0,
            data: sig.0.to_vec(),
        }
        .pack());
    }
    let mut index = Index {
        step,
        data: Vec::new(),
    };
    video::scan(root, path, step, check, |time, bytes| {
        if index.count() == 1 {
            index.step = time as u64;
        }
        if index.count() >= video::MAX_SAMPLES || time != index.time(index.count()) {
            return err("视频画面采样时间异常");
        }
        index.data.extend(Signature::from_rgb(bytes)?.0);
        Ok(())
    })?;
    if index.count() == 0 {
        return err("没有取得视频画面");
    }
    Ok(index.pack())
}

fn selection(index: &Index, value: &Value) -> Result<Vec<f64>> {
    let Some(keys) = value["keys"].as_array() else {
        return err(INVALID);
    };
    if keys.len() > video::MAX_FRAMES || (index.step == 0) != keys.is_empty() {
        return err(INVALID);
    }
    let mut out = Vec::with_capacity(keys.len());
    for key in keys {
        let Some(i) = key.as_u64().filter(|&i| i < index.count() as u64) else {
            return err(INVALID);
        };
        let time = index.time(i as usize);
        if out.last().map_or(time != 0., |&last| time <= last) {
            return err(INVALID);
        }
        out.push(time);
    }
    Ok(out)
}

pub(crate) fn validate(value: &Value) -> Result<()> {
    selection(&Index::read(value)?, value).map(|_| ())
}

pub(crate) fn keyframes(raw: &str) -> Result<Vec<f64>> {
    let value = serde_json::from_str(raw).unwrap_or_default();
    let index = Index::read(&value)?;
    if index.step == 0 {
        return err("该画面索引属于图片，请重建视频索引");
    }
    selection(&index, &value)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn scene_between_uniform_samples_and_bounds() {
        let mut index = Index {
            step: 2,
            data: vec![0; 200 * SIZE],
        };
        index.data[51 * SIZE..52 * SIZE].fill(255);
        let mut value = index.pack();
        let keys = keyframes(&value.to_string()).unwrap();
        assert!(keys.len() <= video::MAX_FRAMES && keys.contains(&102.));
        assert_eq!(keys.last(), Some(&398.));
        value["keys"] = json!([0, 1, 1]);
        assert!(validate(&value).is_err());
        value["keys"] = json!([0, 200]);
        assert!(validate(&value).is_err());
        value["frames"] = json!("00");
        assert!(validate(&value).is_err());
        let short = Index {
            step: 1,
            data: vec![0; 3 * SIZE],
        }
        .pack();
        assert_eq!(keyframes(&short.to_string()).unwrap(), vec![0., 1., 2.]);
    }
}
