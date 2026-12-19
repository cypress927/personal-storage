//! The browser's reset button and the server use the same defaults. A save
//! replaces one complete, revision-checked draft, never individual switches.
use crate::core::{err, now, Error, Result};
use crate::{background, search};
use axum::http::StatusCode;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};

pub fn setting(c: &Connection, key: &str, default: &str) -> Result<String> {
    Ok(
        c.query_row("SELECT value FROM settings WHERE key=?", [key], |r| {
            r.get(0)
        })
        .optional()?
        .unwrap_or_else(|| default.into()),
    )
}

#[derive(Debug, PartialEq, serde::Serialize, serde::Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Site {
    pub auto_save: bool,
    pub dedup: bool,
    pub history: bool,
    pub share_days: i64,
    pub documents: bool,
    pub ocr: bool,
    pub resume_hours: i64,
}
impl Default for Site {
    fn default() -> Self {
        Self {
            auto_save: true,
            dedup: true,
            history: true,
            share_days: 7,
            documents: true,
            ocr: true,
            resume_hours: 24,
        }
    }
}

fn invalid() -> Error {
    Error(
        StatusCode::CONFLICT,
        "系统设置不完整或超出允许范围，请核对后重试".into(),
    )
}

fn parse(value: &Value) -> Result<Site> {
    let site = <Site as serde::Deserialize>::deserialize(value).map_err(|_| invalid())?;
    if !(1..=720).contains(&site.resume_hours) || !(1..=365).contains(&site.share_days) {
        return Err(invalid());
    }
    Ok(site)
}

pub fn read(c: &Connection) -> Result<Site> {
    let mut values = json!(Site::default());
    let mut query = c.prepare("SELECT key,value FROM settings")?;
    let mut rows = query.query([])?;
    while let Some(row) = rows.next()? {
        let key: String = row.get(0)?;
        // Index epochs and resource limits have their own lifecycle.
        if let Some(target) = values.get_mut(&key) {
            let raw: String = row.get(1)?;
            *target = serde_json::from_str(&raw).map_err(|_| invalid())?;
        }
    }
    parse(&values)
}

pub fn revision(c: &Connection) -> Result<i64> {
    setting(c, "rev", "0")?.parse().map_err(|_| invalid())
}

pub fn save(c: &Connection, v: &Value) -> Result<()> {
    let rev = revision(c)?;
    if v["settingsRev"].as_i64() != Some(rev) {
        return err("配置已变化，请刷新后重新核对");
    }
    let requested = parse(v)?;
    let current = read(c)?;
    let mut store = c.prepare("INSERT OR REPLACE INTO settings VALUES(?,?)")?;
    for (k, value) in json!(requested).as_object().unwrap() {
        store.execute(params![k, value.to_string()])?;
    }
    store.execute(params![
        "rev",
        rev.checked_add(1).ok_or_else(invalid)?.to_string()
    ])?;
    if requested.documents != current.documents || requested.ocr != current.ocr {
        search::advance_epoch(c)?;
        background::rescan(c)?;
    }
    Ok(())
}

/// Called under the instance lock before startup. In particular, do not parse
/// Site or photo settings here: those values may be what broke the UI.
pub fn reset_offline(db: &mut Connection) -> Result<()> {
    println!("将恢复站点常规设置、媒体分析开关和索引资源默认值，并暂停全站后台索引。");
    println!(
        "保留账号、个人设置与记录、文件、模型、现有索引、备份、各项暂停、清理规则和维护计划。"
    );
    println!("输入 RESET SETTINGS 确认，其余输入取消。");
    let mut line = String::new();
    std::io::stdin().read_line(&mut line)?;
    if line.trim() != "RESET SETTINGS" {
        println!("已取消，未更改设置。");
        return Ok(());
    }
    let tx = db.transaction()?;
    let mut changed = false;
    let mut text_changed = false;
    for (key, default) in json!(Site::default()).as_object().unwrap() {
        if tx.execute(
            "DELETE FROM settings WHERE key=? AND value<>?",
            params![key, default.to_string()],
        )? > 0
        {
            changed = true;
            text_changed |= matches!(key.as_str(), "documents" | "ocr");
        }
    }
    // An unreadable or out-of-range counter can't safely identify a browser
    // draft. Give it a fresh value once, even when no site option changed.
    let rev = revision(&tx)
        .ok()
        .filter(|r| (0..9_007_199_254_740_991).contains(r));
    if changed || rev.is_none() {
        let next = rev
            .filter(|n| *n < 9_007_199_254_740_990)
            .map_or_else(now, |n| n + 1);
        tx.execute(
            "INSERT OR REPLACE INTO settings VALUES('rev',?)",
            [next.to_string()],
        )?;
    }
    if text_changed {
        search::advance_epoch(&tx)?;
    }
    // Use the schema defaults, including for malformed rows. Only advance
    // the epoch when a stale draft would otherwise overwrite this reset.
    tx.execute(
        "INSERT INTO photo_settings(id) VALUES(1) ON CONFLICT(id) DO UPDATE SET
            faces=excluded.faces, scenes=excluded.scenes, semantic=excluded.semantic,
            geo=excluded.geo, thumbs=excluded.thumbs, meta=excluded.meta, speech=excluded.speech,
            visual=excluded.visual, visual_step=excluded.visual_step,
            epoch=CASE WHEN typeof(epoch)='integer' AND epoch BETWEEN 1 AND 9007199254740989
                       THEN epoch+1 ELSE unixepoch() END
         WHERE faces<>excluded.faces OR scenes<>excluded.scenes OR semantic<>excluded.semantic
            OR geo<>excluded.geo OR thumbs<>excluded.thumbs OR meta<>excluded.meta OR speech<>excluded.speech
            OR visual<>excluded.visual OR visual_step<>excluded.visual_step
            OR typeof(epoch)<>'integer' OR epoch NOT BETWEEN 1 AND 9007199254740990",
        [],
    )?;
    tx.execute("DELETE FROM settings WHERE key='indexLimits'", [])?;
    tx.execute(
        "INSERT INTO index_control(owner,category,paused) VALUES(0,'all',1)
         ON CONFLICT(owner,category) DO UPDATE SET paused=1 WHERE paused<>1",
        [],
    )?;
    // Startup marks sources dirty after opening the recovered configuration.
    tx.commit()?;
    println!("已恢复默认设置，全站后台索引已暂停。启动网盘后请管理员核对设置，再继续全站索引。");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::database;

    #[test]
    fn reset_matches_fresh_instance_and_incomplete_drafts_never_apply() -> Result<()> {
        let c = database::memory()?;
        let defaults = Site::default();
        assert_eq!(read(&c)?, defaults);
        let mut draft = json!(defaults);
        draft["settingsRev"] = 0.into();
        draft["history"] = false.into();
        draft["ocr"] = Value::Null;
        assert!(save(&c, &draft).is_err());
        assert_eq!(read(&c)?, defaults);
        draft["ocr"] = false.into();
        save(&c, &draft)?;
        assert!(!read(&c)?.history);
        assert!(save(&c, &draft).is_err());
        let mut reset = json!(defaults);
        reset["settingsRev"] = 1.into();
        save(&c, &reset)?;
        assert_eq!(read(&c)?, defaults);
        Ok(())
    }
}
