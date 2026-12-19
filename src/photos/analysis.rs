//! Shared media analysis controls and transactional publication. Rebuilding
//! and clearing can remove derived data only. User decisions stay on source.
use super::people;
use crate::accounts::require_admin;
use crate::core::{err, num, txt, Result};
use crate::{background, video};
use rusqlite::{params, Connection};
use serde_json::{json, Value};

pub(crate) const KINDS: [&str; 6] = ["faces", "scenes", "semantic", "geo", "meta", "speech"];

pub(crate) fn settings(c: &Connection) -> Result<Value> {
    Ok(
        c.query_row("SELECT * FROM photo_settings WHERE id=1", [], |r| {
            let mut opts = json!({"epoch":r.get::<_,i64>("epoch")?});
            for kind in KINDS.into_iter().chain(["thumbs"]) {
                opts[kind] = json!(r.get::<_, bool>(kind)?);
            }
            Ok(opts)
        })?,
    )
}

pub(super) fn admin(c: &Connection, uid: i64, a: &str, v: &Value) -> Result<Value> {
    require_admin(c, uid)?;
    let current = settings(c)?;
    if num(v, "epoch") != num(&current, "epoch") {
        return err("媒体分析设置已更新，请刷新");
    }
    if a == "photoSettings" {
        let mut next = current.clone();
        for k in KINDS.into_iter().chain(["thumbs"]) {
            if let Some(raw) = v.get(k) {
                if !raw.is_boolean() {
                    return err("请指定开关状态");
                }
                next[k] = raw.clone();
            }
        }
        if next == current {
            return Ok(json!({"unchanged":true}));
        }
        background::rescan(c)?;
        c.execute(
            "UPDATE photo_settings SET epoch=epoch+1,faces=?,scenes=?,semantic=?,geo=?,meta=?,speech=?,thumbs=? WHERE id=1",
            params![next["faces"]==true,next["scenes"]==true,next["semantic"]==true,next["geo"]==true,
                next["meta"]==true,next["speech"]==true,next["thumbs"]==true],
        )?;
        return Ok(json!({"ok":true}));
    }
    let kind = txt(v, "kind");
    if !KINDS.contains(&kind) || v["confirm"] != true {
        return err("请确认要处理的媒体索引");
    }
    if current[kind] != (a == "photoRebuild") {
        return err("重建前请开启该项，清除前请关闭该项");
    }
    c.execute("UPDATE photo_settings SET epoch=epoch+1 WHERE id=1", [])?;
    if a == "photoRebuild" {
        let count = background::rebuild(c, kind)?;
        return Ok(json!({"count":count,"message":"已安排后台重建，成功后替换旧结果"}));
    }
    c.execute("DELETE FROM index_tasks WHERE category=?", [kind])?;
    if kind == "faces" {
        people::clear_automatic(c, None)?;
    }
    let count = c.execute("DELETE FROM photo_analysis WHERE kind=?", [kind])?;
    Ok(json!({"count":count}))
}

fn scenes(value: &Value) -> Result<Value> {
    let Some(tags) = value["scenes"].as_array().filter(|a| a.len() <= 64) else {
        return err("场景数量过多");
    };
    if tags.iter().any(|x| {
        x.as_str()
            .is_none_or(|s| s.len() > 256 || s.trim().is_empty() || s.chars().any(char::is_control))
    }) {
        return err("场景标签不符合要求");
    }
    Ok(value["scenes"].clone())
}

// Still images use the original single-result shape. Video samples must be
// strictly ordered to make each (source, time, region) unambiguous on rebuild.
fn samples(value: &Value) -> Result<Vec<(f64, &Value)>> {
    let Some(items) = value.get("frames") else {
        return Ok(vec![(0., value)]);
    };
    let Some(frames) = items
        .as_array()
        .filter(|v| (1..=video::MAX_FRAMES).contains(&v.len()))
    else {
        return err("视频采样数量无效");
    };
    let mut prev = -1.;
    let mut samples = Vec::with_capacity(frames.len());
    for frame in frames {
        let Some(time) = frame["time"].as_f64().filter(|t| *t >= 0. && *t > prev) else {
            return err("视频采样时间无效");
        };
        samples.push((time, &frame["result"]));
        prev = time;
    }
    Ok(samples)
}

fn visual(kind: &str, value: &Value) -> Result<Value> {
    let mut results = vec![];
    for (time, frame) in samples(value)? {
        let result = if kind == "semantic" {
            json!(people::vector(&frame["vector"], 512)?)
        } else {
            scenes(frame)?
        };
        if value.get("frames").is_none() {
            return Ok(result);
        }
        results.push(json!({"time":time,"value":result}));
    }
    Ok(Value::Array(results))
}

fn speech(value: Value) -> Result<Value> {
    let Some(segments) = value.as_array().filter(|v| v.len() <= video::MAX_SEGMENTS) else {
        return err("视频语音片段数量无效");
    };
    let mut prev = 0.;
    let mut size = 0;
    for segment in segments {
        let Some(time) = segment["time"].as_f64().filter(|t| *t >= prev) else {
            return err("视频语音时间无效");
        };
        let text = txt(segment, "text");
        size += text.len();
        if text.trim().is_empty()
            || text.len() > video::MAX_SEGMENT_BYTES
            || size > video::MAX_TRANSCRIPT_BYTES
        {
            return err("视频语音文字为空或超过限制");
        }
        prev = time;
    }
    Ok(value)
}

/// Only the worker can publish, after rechecking its ticket, version and
/// settings. A malformed replacement rolls back along with its new faces.
pub(crate) fn publish(
    c: &rusqlite::Transaction<'_>,
    uid: i64,
    source: i64,
    kind: &str,
    mut value: Value,
    rebuild: bool,
) -> Result<()> {
    if !c.query_row(
        "SELECT EXISTS(SELECT 1 FROM media_sources WHERE uid=? AND id=?)",
        params![uid, source],
        |r| r.get::<_, bool>(0),
    )? {
        return err("媒体内容已变化，请刷新");
    }
    if !rebuild
        && c.query_row(
            "SELECT EXISTS(SELECT 1 FROM photo_analysis WHERE source=? AND kind=? AND error='')",
            params![source, kind],
            |r| r.get::<_, bool>(0),
        )?
    {
        return Ok(());
    }
    let result = match kind {
        "geo" => value,
        "meta" => {
            // GPS has an independent opt-out and clear path. Never mirror
            // location or the original metadata dump into the basic index.
            let Some(fields) = value.as_object_mut() else {
                return err("媒体信息无效");
            };
            fields.retain(|k, _| {
                matches!(
                    k.as_str(),
                    "taken" | "camera" | "width" | "height" | "duration"
                )
            });
            value
        }
        "speech" => speech(value)?,
        "semantic" | "scenes" => visual(kind, &value)?,
        "faces" => {
            let frames = samples(&value)?;
            if rebuild {
                people::clear_automatic(c, Some(source))?;
            }
            people::assign(c, uid, source, &frames)?;
            Value::Null
        }
        _ => return err("请指定媒体索引类别"),
    };
    c.execute(
        "INSERT INTO photo_analysis(source,kind,result,error) VALUES(?,?,?,'') ON CONFLICT(source,kind)
         DO UPDATE SET result=excluded.result,error=''",
        params![source, kind, result.to_string()],
    )?;
    Ok(())
}
