//! Local, disposable decoders shared by the file and media spaces. The caller
//! owns scheduling, eligibility and publication. A failed sample fails the
//! whole attempt so it cannot replace a previous complete index.
mod process;
mod scan;
mod speech;
#[cfg(test)]
mod tests;

use crate::core::{err, room, txt, Result};
pub(crate) use process::{available, cleanup};
use process::{run, Work};
pub(crate) use scan::{near, scan, MAX_SAMPLES};
use serde_json::{json, Value};
pub(crate) use speech::{transcribe, MAX_SEGMENTS, MAX_SEGMENT_BYTES, MAX_TRANSCRIPT_BYTES};
use std::fs;
use std::path::Path;
use std::sync::Mutex;

pub(crate) const MAX_FRAMES: usize = 64;
const FALLBACK_FRAMES: usize = 8;
const MAX_SECONDS: u64 = 7 * 24 * 3600;
pub(crate) const MAX_INTERVAL: u64 = MAX_SECONDS.div_ceil(MAX_SAMPLES as u64);

pub(crate) fn is_video(name: &str) -> bool {
    name.rsplit_once('.').is_some_and(|(_, ext)| {
        matches!(
            ext.to_ascii_lowercase().as_str(),
            "mp4" | "mov" | "m4v" | "webm" | "mkv" | "avi"
        )
    })
}

struct Info {
    metadata: Value,
    duration: f64,
    has_video_duration: bool,
    audio: bool,
}

fn coordinates(value: &str) -> Option<(f64, f64)> {
    // Decimal degrees from the QuickTime ISO 6709 tag. Ignore altitude.
    let split = value.get(1..)?.find(['+', '-'])? + 1;
    let (lat, rest) = value.split_at(split);
    let end = rest
        .get(1..)?
        .find(['+', '-', '/'])
        .map_or(rest.len(), |n| n + 1);
    let lat = lat.parse::<f64>().ok()?;
    let lng = rest[..end].parse::<f64>().ok()?;
    (lat.abs() <= 90. && lng.abs() <= 180.).then_some((lat, lng))
}

fn properties(probe: &Value) -> Result<Info> {
    let streams = probe["streams"].as_array().map_or(&[][..], Vec::as_slice);
    let Some(video) = streams
        .iter()
        .find(|s| s["codec_type"] == "video" && s["disposition"]["attached_pic"] != 1)
    else {
        return err("原件没有可读取的视频轨道，请检查格式");
    };
    let format = &probe["format"];
    // Seek times are relative to the container start. If the audio starts
    // first, the last frame can be later than the video track's own length.
    let seconds = |source: &Value, key: &str| {
        txt(source, key)
            .parse::<f64>()
            .ok()
            .filter(|s| s.is_finite())
    };
    let offset = seconds(video, "start_time")
        .zip(seconds(format, "start_time"))
        .map_or(0., |(v, f)| (v - f).max(0.));
    let video_end = seconds(video, "duration")
        .filter(|d| *d > 0.)
        .map(|d| d + offset);
    let Some(duration) = video_end
        .or_else(|| seconds(format, "duration"))
        .filter(|s| *s > 0. && *s <= MAX_SECONDS as f64)
    else {
        return err("无法确定视频时长，或视频超过七天");
    };
    let mut width = video["width"].as_u64().unwrap_or_default();
    let mut height = video["height"].as_u64().unwrap_or_default();
    if !(1..=33_554_432).contains(&width.saturating_mul(height)) {
        return err("无法读取视频分辨率，或单帧超过 33554432 像素");
    }
    if video["side_data_list"].as_array().is_some_and(|items| {
        items.iter().any(|v| {
            v["rotation"]
                .as_i64()
                .is_some_and(|n| n.rem_euclid(180) == 90)
        })
    }) {
        std::mem::swap(&mut width, &mut height);
    }
    let tags = &format["tags"];
    let tag = |apple: &str, fallback: &str| {
        let v = txt(tags, apple).trim();
        if v.is_empty() {
            txt(tags, fallback).trim()
        } else {
            v
        }
    };
    let make = tag("com.apple.quicktime.make", "make");
    let model = tag("com.apple.quicktime.model", "model");
    let camera = if model.to_lowercase().starts_with(&make.to_lowercase()) {
        model.to_owned()
    } else {
        format!("{make} {model}").trim().to_owned()
    };
    let camera: String = camera
        .chars()
        .filter(|c| !c.is_control())
        .take(240)
        .collect();
    let taken = tag("com.apple.quicktime.creationdate", "creation_time")
        .get(..16)
        .filter(|t| crate::photos::valid_date(t))
        .unwrap_or_default();
    let mut metadata = json!({ "duration":duration, "width":width, "height":height,
                               "taken":taken, "camera":camera });
    if let Some((lat, lng)) = coordinates(tag("com.apple.quicktime.location.ISO6709", "location")) {
        metadata["lat"] = json!(lat);
        metadata["lng"] = json!(lng);
    }
    Ok(Info {
        metadata,
        duration,
        has_video_duration: video_end.is_some(),
        audio: streams.iter().any(|s| s["codec_type"] == "audio"),
    })
}

fn probe(work: &Work<'_>) -> Result<Info> {
    probe_while(work, || Ok(true))
}

fn probe_while(work: &Work<'_>, check: impl Fn() -> Result<bool>) -> Result<Info> {
    let mut cmd = work.decoder(true)?;
    cmd.args([
        "-show_entries",
        concat!(
            "format=duration,start_time:format_tags=creation_time,location,make,model,",
            "com.apple.quicktime.location.ISO6709,com.apple.quicktime.creationdate,",
            "com.apple.quicktime.make,com.apple.quicktime.model:",
            "stream=codec_type,width,height,duration,start_time:stream_disposition=attached_pic:",
            "stream_side_data=rotation"
        ),
        "-of",
        "json",
        "-i",
        "fd:",
    ]);
    let bytes = process::run_while(
        &mut cmd,
        20,
        256 * 1024,
        "无法解析视频，请检查原件和 FFprobe 版本后重试",
        check,
    )?;
    let Ok(v) = serde_json::from_slice(&bytes) else {
        return err("无法读取 FFprobe 结果，请检查工具版本");
    };
    properties(&v)
}

pub(crate) fn metadata(root: &Path, path: &Path) -> Result<Value> {
    Ok(probe(&Work::new(root, path)?)?.metadata)
}

fn jpeg(work: &Work<'_>, time: f64, edge: usize, limit: u64) -> Result<Vec<u8>> {
    let mut cmd = work.decoder(false)?;
    let scale = format!(
        "fps=1:start_time=0:round=up:eof_action=pass,scale=w='min({edge},iw)':h='min({edge},ih)':force_original_aspect_ratio=decrease"
    );
    // Retain pre-roll for the fps filter. Seeking with automatic trimming
    // would discard the displayed frame just before a low-rate scene cut.
    cmd.args([
        "-ss",
        &format!("{time:.6}"),
        "-noaccurate_seek",
        "-i",
        "fd:",
        "-map",
        "0:V:0",
        "-an",
        "-sn",
        "-dn",
        "-frames:v",
        "1",
        "-vf",
        &scale,
        "-threads",
        "1",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "-q:v",
        "3",
        "pipe:1",
    ]);
    let bytes = run(
        &mut cmd,
        20,
        limit,
        "无法提取视频画面，请检查视频编码和 FFmpeg 版本",
    )?;
    if !bytes.starts_with(&[0xff, 0xd8]) || !bytes.ends_with(&[0xff, 0xd9]) {
        return err("未取得完整画面，请检查视频原件");
    }
    Ok(bytes)
}

pub(crate) fn poster(root: &Path, path: &Path) -> Result<Vec<u8>> {
    // Browser grids can request many posters at once. Keep independent
    // capacity for the background analysis worker.
    static SLOTS: [Mutex<()>; 2] = [Mutex::new(()), Mutex::new(())];
    let _slot = SLOTS[0]
        .try_lock()
        .unwrap_or_else(|_| SLOTS[1].lock().unwrap_or_else(|e| e.into_inner()));
    jpeg(&Work::new(root, path)?, 0., 320, 1024 * 1024)
}

fn samples(duration: f64) -> impl Iterator<Item = f64> {
    let count = (duration.ceil() as usize).clamp(1, FALLBACK_FRAMES);
    (0..count).map(move |i| duration * i as f64 / count as f64)
}

pub(crate) fn frames(
    root: &Path,
    path: &Path,
    callback: impl FnMut(f64, &Path) -> Result<()>,
) -> Result<()> {
    let work = Work::new(root, path)?;
    extract(root, &work, samples(probe(&work)?.duration), callback)
}

pub(crate) fn keyframes(
    root: &Path,
    path: &Path,
    times: &[f64],
    callback: impl FnMut(f64, &Path) -> Result<()>,
) -> Result<()> {
    if !(1..=MAX_FRAMES).contains(&times.len())
        || times.iter().any(|t| !(0.0..MAX_SECONDS as f64).contains(t))
        || times.windows(2).any(|p| p[0] >= p[1])
    {
        return err("视频关键帧时间无效，请重建视觉索引");
    }
    let work = Work::new(root, path)?;
    extract(root, &work, times.iter().copied(), callback)
}

fn extract(
    root: &Path,
    work: &Work<'_>,
    times: impl Iterator<Item = f64>,
    mut callback: impl FnMut(f64, &Path) -> Result<()>,
) -> Result<()> {
    let frame = work.dir.join("frame.jpg");
    room(root, 8 * 1024 * 1024)?;
    for time in times {
        let bytes = jpeg(work, time, 1600, 8 * 1024 * 1024)?;
        fs::write(&frame, bytes)?;
        callback(time, &frame)?;
    }
    Ok(())
}
