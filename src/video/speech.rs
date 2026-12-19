//! One bounded mono track for whisper.cpp. Never persist partial speech as
//! a success, or send audio or model requests to an external service.
use super::{probe, process::run_while, Work};
use crate::core::{err, room, txt, Result};
use serde_json::{json, Value};
use std::fs;
use std::io::Read;
use std::path::Path;

pub(crate) const MAX_SEGMENTS: usize = 2048;
pub(crate) const MAX_SEGMENT_BYTES: usize = 1024;
pub(crate) const MAX_TRANSCRIPT_BYTES: usize = 256 * 1024;
const MAX_JSON: u64 = 2 * 1024 * 1024;
const MAX_SECONDS: u64 = 30 * 60;
const MAX_WAV: u64 = MAX_SECONDS * 16000 * 2 + 4096;
const TOO_LONG: &str = "语音索引仅支持 30 分钟以内的视频，未保存部分转写";

fn parse(bytes: &[u8]) -> Result<Value> {
    let Ok(doc) = serde_json::from_slice::<Value>(bytes) else {
        return err("语音转写结果无效，请检查 whisper-cli 版本后重试");
    };
    let Some(segments) = doc["transcription"]
        .as_array()
        .filter(|v| v.len() <= MAX_SEGMENTS)
    else {
        return err("语音转写缺少内容或片段超过 2048 条");
    };
    let mut items = Vec::with_capacity(segments.len());
    let mut previous = 0;
    let mut total = 0;
    for segment in segments {
        let Some(ms) = segment["offsets"]["from"]
            .as_u64()
            .filter(|t| *t >= previous && *t <= MAX_SECONDS * 1000)
        else {
            return err("语音转写时间无效，请检查 whisper-cli 版本后重试");
        };
        previous = ms;
        let text = txt(segment, "text").trim();
        if text.is_empty() {
            continue;
        }
        total += text.len();
        if text.len() > MAX_SEGMENT_BYTES || total > MAX_TRANSCRIPT_BYTES {
            return err("语音转写文字超过大小上限，未保存部分转写");
        }
        items.push(json!({"time": ms as f64 / 1000., "text":text}));
    }
    Ok(Value::Array(items))
}

pub(crate) fn transcribe(
    root: &Path,
    path: &Path,
    check: impl Fn() -> Result<bool>,
) -> Result<Value> {
    let work = Work::new(root, path)?;
    let info = probe(&work)?;
    if !info.audio {
        return Ok(json!([]));
    }
    if info.duration > MAX_SECONDS as f64 {
        return err(TOO_LONG);
    }
    let mut whisper = work.speech()?;
    room(root, MAX_WAV + MAX_JSON + 32000)?;
    let mut audio = work.decoder(false)?;
    // Decode an extra second to catch understated container durations. Strip
    // tags, and use a local seekable WAV so the RIFF sizes are finalized.
    audio.args([
        "-i",
        "fd:",
        "-map",
        "0:a:0",
        "-map_metadata",
        "-1",
        "-vn",
        "-sn",
        "-dn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        "-t",
        &(MAX_SECONDS + 1).to_string(),
        "-fs",
        &(MAX_WAV + 32000).to_string(),
        "audio.wav",
    ]);
    run_while(
        &mut audio,
        90,
        0,
        "无法提取视频音轨，请核对音频编码与可用空间",
        &check,
    )?;
    if work.dir.join("audio.wav").metadata()?.len() > MAX_WAV {
        return err(TOO_LONG);
    }
    whisper.args([
        "-ng",
        "-t",
        "2",
        "-l",
        "auto",
        "-np",
        "-f",
        "audio.wav",
        "-oj",
        "-of",
        "speech",
    ]);
    run_while(
        &mut whisper,
        600,
        0,
        "语音转写失败，请核对 whisper-cli、ggml-base.bin 与可用内存",
        check,
    )?;
    let path = work.dir.join("speech.json");
    if !path
        .symlink_metadata()
        .is_ok_and(|m| m.is_file() && m.len() <= MAX_JSON)
    {
        return err("语音工具未生成有效结果，或结果超过 2 MiB");
    }
    let mut bytes = Vec::new();
    fs::File::open(path)?
        .take(MAX_JSON)
        .read_to_end(&mut bytes)?;
    parse(&bytes)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn timestamps_are_milliseconds_and_malformed_results_do_not_partially_publish() {
        let mut data = json!({"transcription":[{"offsets":{"from":1250},"text":"  你好 "},
                                              {"offsets":{"from":2000},"text":" "} ]});
        assert_eq!(
            parse(data.to_string().as_bytes()).unwrap(),
            json!([{"time":1.25,"text":"你好"}])
        );
        data["transcription"][1]["offsets"]["from"] = json!(900);
        assert!(parse(data.to_string().as_bytes()).is_err());
        assert!(parse(br#"{"transcription":[{"text":"missing time"}]}"#).is_err());
    }
}
