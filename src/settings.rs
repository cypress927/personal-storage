//! The browser's reset button and the server use the same defaults. A save
//! replaces one complete, revision-checked draft, never individual switches.
use crate::core::{err, Error, Result};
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
