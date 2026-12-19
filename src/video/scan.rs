//! Dense thumbnails stay in the decoder pipe. A full pass pays for a single
//! seek and holds only one RGB frame at a time, even for multi-hour videos.
use super::{probe_while, process, Work, MAX_INTERVAL, MAX_SECONDS};
use crate::core::{err, Result};
use std::io::{BufRead, BufReader, Read};
use std::path::Path;
use std::process::{Command, Stdio};

pub(crate) const MAX_SAMPLES: usize = 43_200;
const FRAME_BYTES: usize = 32 * 32 * 3;
const FAILURE: &str = "无法提取视觉索引画面，请检查视频编码和 FFmpeg 版本";
const REFINE_FPS: f64 = 5.;

// Extend the interval, not the starting offset. A seven-day recording
// still includes both the first and the last part of its timeline.
pub(super) fn plan(duration: f64, step: u64) -> Result<(u64, usize)> {
    if !matches!(step, 1 | 2 | 5) {
        return err("请选择 1、2 或 5 秒的采样间隔");
    }
    let step = step.max((duration / MAX_SAMPLES as f64).ceil() as u64);
    debug_assert!((1..=MAX_INTERVAL).contains(&step));
    Ok((step, (duration / step as f64).ceil() as usize))
}

fn decoder(work: &Work<'_>, start: f64, rate: &str, limit: usize) -> Result<Command> {
    let mut cmd = work.decoder(false)?;
    // round=up assigns a frame appearing just after a sample time to the
    // next sample. Otherwise a cut at 0.4 s could replace the opening shot.
    let filter = format!("fps={rate}:start_time=0:round=up:eof_action=pass,scale=32:32:flags=area");
    cmd.args([
        "-xerror",
        "-ss",
        &format!("{start:.6}"),
        "-noaccurate_seek",
        "-i",
        "fd:",
        "-map",
        "0:V:0",
        "-an",
        "-sn",
        "-dn",
        "-frames:v",
        &limit.to_string(),
        "-vf",
        &filter,
        "-fps_mode",
        "passthrough",
        "-threads",
        "1",
        "-pix_fmt",
        "rgb24",
        "-f",
        "rawvideo",
        "pipe:1",
    ]);
    Ok(cmd)
}

pub(crate) fn scan(
    root: &Path,
    path: &Path,
    step: u64,
    check: impl Fn() -> Result<bool>,
    mut callback: impl FnMut(f64, &[u8]) -> Result<()> + Send,
) -> Result<()> {
    let work = Work::new(root, path)?;
    let info = probe_while(&work, &check)?;
    let duration = info.duration;
    let (step, count) = plan(duration, step)?;
    let mut cmd = decoder(&work, 0., &format!("1/{step}"), count + 1)?;
    cmd.stdout(Stdio::piped());
    let timeout = (duration.ceil() as u64 + 30).min(3 * 3600);
    process::capture_while(&mut cmd, timeout, FAILURE, check, |pipe| {
        let Some(pipe) = pipe else {
            return err(FAILURE);
        };
        let mut reader = BufReader::new(pipe);
        let mut frame = [0; FRAME_BYTES];
        let mut index = 0;
        while !reader.fill_buf()?.is_empty() {
            if index >= count || reader.read_exact(&mut frame).is_err() {
                return err("视频画面数量与时长不符，未保存不完整的索引");
            }
            callback(index as f64 * step as f64, &frame)?;
            index += 1;
        }
        // Allow small duration rounding errors. A container-only duration
        // also includes trailing audio and cannot prove a truncated picture.
        if index == 0 || (info.has_video_duration && duration - index as f64 * step as f64 > 0.25) {
            return err("视频画面提前中断，未保存不完整的索引");
        }
        Ok(())
    })
}

/// Inspect only a small interval around a coarse match. Anchor the sampling
/// grid on the candidate so clipping at the beginning never shifts the hit.
pub(crate) fn near(
    root: &Path,
    path: &Path,
    time: f64,
    radius: f64,
    check: impl Fn() -> Result<bool>,
    mut callback: impl FnMut(f64, &[u8]) -> Result<()>,
) -> Result<()> {
    if !(0.0..MAX_SECONDS as f64).contains(&time) || !(0.0..=15.).contains(&radius) {
        return err("视频定位范围无效");
    }
    let work = Work::new(root, path)?;
    let half = (radius * REFINE_FPS).floor() as usize;
    let before = half.min((time * REFINE_FPS).floor() as usize);
    let start = (time - before as f64 / REFINE_FPS).max(0.);
    let count = before + 1 + half;
    let mut cmd = decoder(&work, start, &REFINE_FPS.to_string(), count)?;
    let bytes = process::run_while(&mut cmd, 8, (count * FRAME_BYTES) as u64, FAILURE, check)?;
    if bytes.is_empty() || !bytes.len().is_multiple_of(FRAME_BYTES) {
        return err("未取得完整的视频画面");
    }
    for (i, rgb) in bytes.as_chunks::<FRAME_BYTES>().0.iter().enumerate() {
        callback(time + (i as f64 - before as f64) / REFINE_FPS, rgb)?;
    }
    Ok(())
}
