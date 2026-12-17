//! One account snapshot for reads and stale-write checks. The switches, saved
//! views, pinned locations and histories each have their own write boundary.
use crate::core::{err, txt, Result};
use rusqlite::{params, Connection};
use serde_json::{json, Map, Value};
use std::collections::HashSet;

fn valid_switch(field: &str, value: &Value) -> bool {
    match field {
        "grid" | "details" | "reduceMotion" | "progress" | "shareReminders" | "recents"
        | "playback" | "trackUsage" => value.is_boolean(),
        "uploadLimit" => matches!(value.as_i64(), Some(0..=1_048_576)),
        "warnAt" => matches!(value.as_i64(), Some(0 | 75 | 80 | 90 | 95 | 100)),
        _ => false,
    }
}

fn valid_profile(field: &str, value: &Value) -> bool {
    match field {
        "recent" | "places" => value.as_array().is_some_and(|items| {
            let mut ids = HashSet::new();
            (field != "recent" || items.len() <= 100)
                && items
                    .iter()
                    .all(|n| n.as_i64().is_some_and(|id| id > 0 && ids.insert(id)))
        }),
        "positions" => value.as_object().is_some_and(|positions| {
            positions.len() <= 50
                && positions.iter().all(|(id, seconds)| {
                    id.parse::<i64>().is_ok_and(|id| id > 0) && seconds.as_u64().is_some()
                })
        }),
        "views" => value.as_array().is_some_and(|views| {
            let mut ids = HashSet::new();
            let mut titles = HashSet::new();
            views.iter().all(|view| {
                let id = txt(view, "id");
                let title = txt(view, "title").trim();
                !id.is_empty() && !title.is_empty() && ids.insert(id) && titles.insert(title)
            })
        }),
        _ => false,
    }
}

pub fn command(tx: &Connection, uid: i64, action: &str, v: &Value) -> Result<Value> {
    let Some(previous) = v["previous"].as_object() else {
        return err("请先读取当前个人设置");
    };
    let raw: String = tx.query_row("SELECT prefs FROM users WHERE id=?", [uid], |r| r.get(0))?;
    if serde_json::from_str::<Map<String, Value>>(&raw)
        .ok()
        .as_ref()
        != Some(previous)
    {
        return err("个人设置或记录已变化，请刷新后重新选择");
    }
    let mut next = previous.clone();
    match action {
        "prefs" => {
            let Some(draft) = v["prefs"].as_object() else {
                return err("请先读取当前个人偏好");
            };
            if !draft.iter().all(|(k, value)| valid_switch(k, value)) {
                return err("个人偏好包含无效选项，请核对后重试");
            }
            // Omission cannot change another setting or enable recording.
            // Only resetPrefs may remove settings to restore defaults.
            next.extend(draft.clone());
        }
        "profileData" => {
            let field = txt(v, "field");
            let value = &v["value"];
            if !valid_profile(field, value) {
                return err("个人记录或保存内容的格式无效");
            }
            next.insert(field.into(), value.clone());
        }
        "resetPrefs" => {
            // The defaults for these keys are represented by their absence.
            // Never re-enable a recording switch during a display reset.
            for field in [
                "grid",
                "details",
                "reduceMotion",
                "uploadLimit",
                "progress",
                "shareReminders",
                "warnAt",
            ] {
                next.remove(field);
            }
        }
        _ => return err("无效的个人设置操作"),
    }
    let saved = Value::Object(next).to_string();
    if saved.len() > 131_072 {
        return err("个人设置与记录已超过 128 KiB，请先移除不需要的保存视图或记录");
    }
    tx.execute("UPDATE users SET prefs=? WHERE id=?", params![saved, uid])?;
    Ok(json!({"ok":true}))
}
