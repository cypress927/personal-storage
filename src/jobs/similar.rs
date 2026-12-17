//! A report owns version references and fingerprints, never the originals.
//! Compare outside the metadata lock, then recheck scope, version and pauses.
use super::REPORTS;
use crate::core::{err, now, num, Error, Result};
use crate::{background, upload, App};
use axum::http::StatusCode;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use std::fs;
use std::path::Path;

pub(super) fn start(c: &Connection, uid: i64, v: &Value) -> Result<Value> {
    let Some(photos) = v["photos"].as_bool() else {
        return err("请选择相似图片分析的空间范围");
    };
    let prior = c
        .query_row(
            "SELECT id,rev,state FROM file_jobs WHERE uid=? AND kind='similar' AND photos=?",
            params![uid, photos],
            |r| {
                Ok((
                    r.get::<_, i64>(0)?,
                    r.get::<_, i64>(1)?,
                    r.get::<_, String>(2)?,
                ))
            },
        )
        .optional()?;
    if let Some((id, rev, state)) = prior {
        if id != num(v, "id")
            || rev != num(v, "rev")
            || !matches!(state.as_str(), "done" | "stopped")
        {
            return err("已有分析任务，请刷新后查看");
        }
        c.execute("DELETE FROM file_jobs WHERE id=?", [id])?;
    } else if num(v, "id") != 0 || num(v, "rev") != 0 {
        return err("原报告已清除，请刷新后重新确认");
    }
    c.execute(
        "INSERT INTO file_jobs(uid,kind,photos,updated,total) VALUES(?,'similar',?,?,0)",
        params![uid, photos, now()],
    )?;
    let job = c.last_insert_rowid();
    let total = c.execute(
        "INSERT INTO file_job_items(job,node,version)
        SELECT ?,id,current FROM nodes WHERE uid=? AND trash IS NULL AND current IS NOT NULL
        AND (parent=-1 OR (NOT ? AND index_format(name)='ocr')) ORDER BY id",
        params![job, uid, photos],
    )?;
    if total == 0 {
        return err("此范围没有可分析的图片");
    }
    c.execute(
        "UPDATE file_jobs SET total=? WHERE id=?",
        params![total as i64, job],
    )?;
    REPORTS.notify_one();
    Ok(json!({"id":job,"count":total}))
}

// A moved, replaced, or trashed image may no longer belong to this report.
// Use the same eligibility rule before decoding, publishing, retrying and reading.
const CURRENT: &str = "
    FROM file_jobs j JOIN users u ON u.id=j.uid AND u.disabled=0
    JOIN file_job_items f ON f.job=j.id
    JOIN nodes n ON n.uid=j.uid AND n.id=f.node AND n.current=f.version
    JOIN versions v ON v.id=f.version AND v.node=n.id
    WHERE j.kind='similar' AND n.trash IS NULL AND (n.parent=-1 OR (NOT j.photos AND index_format(n.name)='ocr'))";

pub(super) fn retry(c: &Connection, id: i64) -> Result<()> {
    let failed = c.execute(
        &format!(
            "UPDATE file_job_items SET issue='' WHERE seq IN
                  (SELECT f.seq {CURRENT} AND j.id=? AND f.issue<>'')"
        ),
        [id],
    )?;
    if failed == 0 {
        return err("没有需要重试的项目");
    }
    c.execute(
        "UPDATE file_jobs SET skipped=max(0,skipped-?) WHERE id=?",
        params![failed as i64, id],
    )?;
    Ok(())
}

#[derive(Clone, Copy)]
struct Fingerprint {
    bits: i64,
    rgb: [u8; 3],
}
impl Fingerprint {
    fn from_row(r: &rusqlite::Row<'_>) -> rusqlite::Result<Self> {
        Ok(Self {
            bits: r.get(0)?,
            rgb: [r.get(1)?, r.get(2)?, r.get(3)?],
        })
    }
    fn close(&self, other: &Self) -> bool {
        (self.bits ^ other.bits).count_ones() <= 8
            && self
                .rgb
                .iter()
                .zip(other.rgb)
                .all(|(&a, b)| a.abs_diff(b) <= 36)
    }
}

// dHash + average colour is a browsing aid only. Never use it to deduplicate.
fn fingerprint(root: &Path, object: &str) -> Result<Fingerprint> {
    use image::ImageDecoder;
    let path = upload::object_path(root, object)?;
    let info = fs::symlink_metadata(&path)?;
    if !info.is_file() || info.len() > 32 * 1024 * 1024 {
        return err("原件不可用或图片超过 32 MiB");
    }
    let mut reader = image::ImageReader::open(path)?.with_guessed_format()?;
    let mut limits = image::Limits::default();
    limits.max_image_width = Some(16000);
    limits.max_image_height = Some(16000);
    limits.max_alloc = Some(160 * 1024 * 1024);
    reader.limits(limits);
    let bad = |_: image::ImageError| {
        Error(
            StatusCode::UNPROCESSABLE_ENTITY,
            "不支持此格式、图片已损坏或尺寸过大".into(),
        )
    };
    let mut decoder = reader.into_decoder().map_err(bad)?;
    if decoder.total_bytes() > 160 * 1024 * 1024 {
        return err("图片解码超过 160 MiB");
    }
    let orientation = decoder.orientation().ok();
    let mut sample = image::DynamicImage::from_decoder(decoder)
        .map_err(bad)?
        .thumbnail(128, 128);
    if let Some(o) = orientation {
        sample.apply_orientation(o)
    }
    let pixels = sample.thumbnail_exact(9, 8).to_rgba8();
    let mut sum = [0u32; 3];
    let mut bits = 0i64;
    for row in pixels.rows() {
        let mut prev = None;
        for pixel in row {
            let alpha = u32::from(pixel[3]);
            let mut y = 0;
            for (i, part) in sum.iter_mut().enumerate() {
                let channel = (u32::from(pixel[i]) * alpha / 255) + (255 - alpha);
                *part += channel;
                y += channel * if i == 1 { 2 } else { 1 };
            }
            if let Some(old) = prev {
                bits = (bits << 1) | i64::from(old > y)
            }
            prev = Some(y)
        }
    }
    Ok(Fingerprint {
        bits,
        rgb: sum.map(|val| (val / 72) as u8),
    })
}

pub(super) fn step(app: &App) -> Result<bool> {
    let (job, uid, rev, seq, object, existing) = {
        let c = app.db.lock().unwrap();
        let mut q = c.prepare(
            "SELECT j.id,j.uid,j.rev FROM file_jobs j JOIN users u ON u.id=j.uid AND u.disabled=0
                 WHERE j.kind='similar' AND j.state='running' ORDER BY j.id",
        )?;
        let mut rows = q.query([])?;
        let (job, uid, rev) = loop {
            let Some(r) = rows.next()? else {
                return Ok(false);
            };
            let uid = r.get::<_, i64>(1)?;
            if !background::paused(&c, uid, "similar")? {
                break (r.get::<_, i64>(0)?, uid, r.get::<_, i64>(2)?);
            }
        };
        let next = c
            .query_row(
                &format!(
                    "SELECT f.seq,v.object {CURRENT}
                      AND j.id=? AND f.signature IS NULL AND f.issue=''
                      ORDER BY f.seq LIMIT 1"
                ),
                [job],
                |r| Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?)),
            )
            .optional()?;
        let Some((seq, object)) = next else {
            let tx = c.unchecked_transaction()?;
            tx.execute(
                "DELETE FROM file_job_items WHERE job=? AND signature IS NULL AND issue='' ",
                [job],
            )?;
            tx.execute(
                "UPDATE file_jobs SET state='done',skipped=total-done,updated=?,rev=rev+1 WHERE id=?",
                params![now(),job],
            )?;
            tx.commit()?;
            return Ok(true);
        };
        let existing = c
            .query_row(
                "SELECT f.signature,f.red,f.green,f.blue FROM versions v
             JOIN file_job_items f ON f.version=v.id
             WHERE v.object=? AND f.job=? AND f.signature IS NOT NULL LIMIT 1",
                params![object, job],
                Fingerprint::from_row,
            )
            .optional()?;
        (job, uid, rev, seq, object, existing)
    };
    let result = if let Some(sig) = existing {
        Ok(sig)
    } else {
        fingerprint(&app.root, &object)
    };
    let c = app.db.lock().unwrap();
    let tx = c.unchecked_transaction()?;
    if background::paused(&tx, uid, "similar")?
        || !tx.query_row(
            &format!(
                "SELECT EXISTS(SELECT 1 {CURRENT}
                      AND j.id=? AND j.uid=? AND j.rev=? AND j.state='running'
                      AND f.seq=? AND v.object=? AND f.signature IS NULL AND f.issue='')"
            ),
            params![job, uid, rev, seq, object],
            |r| r.get::<_, bool>(0),
        )?
    {
        return Ok(true);
    }
    let ok = result.is_ok();
    match result {
        Ok(sig) => tx.execute(
            "UPDATE file_job_items SET signature=?,red=?,green=?,blue=? WHERE seq=?",
            params![sig.bits, sig.rgb[0], sig.rgb[1], sig.rgb[2], seq],
        )?,
        Err(e) => tx.execute(
            "UPDATE file_job_items SET issue=? WHERE seq=?",
            params![e.1, seq],
        )?,
    };
    tx.execute(
        "UPDATE file_jobs SET done=done+?,skipped=skipped+?,updated=? WHERE id=?",
        params![ok, !ok, now(), job],
    )?;
    tx.commit()?;
    Ok(true)
}

#[derive(Default)]
pub(super) struct Report {
    signatures: Vec<(Fingerprint, [i64; 2])>,
    pub(super) issues: Vec<String>,
}

impl Report {
    pub(super) fn read(c: &Connection, uid: i64, scope: Option<&str>) -> Result<Self> {
        let mut report = Self::default();
        let Some(scope) = scope else {
            return Ok(report);
        };
        let mut query = c.prepare(&format!(
            "SELECT f.signature,f.red,f.green,f.blue,f.node,f.version,f.issue,n.name {CURRENT}
             AND j.uid=? AND j.photos=? AND j.state IN ('done','stopped','paused') ORDER BY f.seq",
        ))?;
        let mut rows = query.query(params![uid, scope == "photos"])?;
        while let Some(r) = rows.next()? {
            let node = r.get::<_, i64>(4)?;
            let version = r.get::<_, i64>(5)?;
            let problem = r.get::<_, String>(6)?;
            if !problem.is_empty() {
                report
                    .issues
                    .push(format!("{} · {}", r.get::<_, String>(7)?, problem))
            } else if r.get::<_, Option<i64>>(0)?.is_some() {
                report
                    .signatures
                    .push((Fingerprint::from_row(r)?, [node, version]))
            }
        }
        Ok(report)
    }

    // Grouping may compare every pair. Call only after releasing the DB lock.
    pub(super) fn groups(&self) -> Vec<Vec<[i64; 2]>> {
        let mut groups: Vec<(Fingerprint, Vec<[i64; 2]>)> = Vec::new();
        for &(sig, item) in &self.signatures {
            if let Some((_, group)) = groups.iter_mut().find(|(s, _)| s.close(&sig)) {
                group.push(item)
            } else {
                groups.push((sig, vec![item]))
            }
        }
        groups
            .into_iter()
            .filter_map(|(_, g)| (g.len() > 1).then_some(g))
            .collect()
    }
}
