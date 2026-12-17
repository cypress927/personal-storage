//! Browser-independent file operations. The queue and its effects are committed
//! together. CPU and I/O intensive verification and image work run outside SQL.
use crate::accounts::user;
use crate::core::{err, now, num, Result};
use crate::{background, blocking, records, upload, App};
use axum::extract::{Query, State};
use axum::http::HeaderMap;
use axum::Json;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use std::time::Duration;
use tokio::sync::Notify;

mod batch;
mod similar;

static BATCH: Notify = Notify::const_new();
static REPORTS: Notify = Notify::const_new();

pub fn clear_records(c: &Connection, uid: i64) -> Result<()> {
    c.execute(
        "DELETE FROM file_jobs WHERE uid=? AND kind<>'similar' AND state IN ('done','stopped')",
        [uid],
    )?;
    Ok(())
}

pub fn expire(c: &Connection) -> Result<()> {
    c.execute(
        "DELETE FROM file_jobs WHERE kind<>'similar' AND state IN ('done','stopped') AND updated<?",
        [records::cutoff()],
    )?;
    Ok(())
}

pub fn command(c: &Connection, uid: i64, action: &str, v: &Value) -> Result<Value> {
    match action {
        "jobDefer" => return batch::defer(c, uid, v),
        "jobBatch" => return batch::submit(c, uid, v),
        "jobAnalyze" => return similar::start(c, uid, v),
        _ => {}
    }
    let id = num(v, "id");
    let Some((kind, state)) = c
        .query_row(
            "SELECT kind,state FROM file_jobs WHERE uid=? AND id=? AND rev=?",
            params![uid, id, num(v, "rev")],
            |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)),
        )
        .optional()?
    else {
        return err("任务已变化，请刷新后核对");
    };
    let similar = kind == "similar";
    let next = match (action, state.as_str()) {
        ("jobPause", "running") => "paused",
        ("jobResume", "paused") => "running",
        ("jobStop", "running" | "paused" | "blocked") => {
            c.execute("DELETE FROM file_job_items WHERE job=? AND (NOT ? OR (signature IS NULL AND issue=''))",params![id,similar])?;
            "stopped"
        }
        ("jobClear", "done" | "stopped") if similar => {
            c.execute("DELETE FROM file_jobs WHERE id=?", [id])?;
            return Ok(json!({"id":id}));
        }
        ("jobRetry", "done") if similar => {
            similar::retry(c, id)?;
            "running"
        }
        ("jobRetry" | "jobSkip", "blocked") if !similar => {
            batch::resolve(c, uid, id, &kind, action, v)?
        }
        _ => return err("当前状态不支持此操作，请刷新后重试"),
    };
    c.execute(
        "UPDATE file_jobs SET state=?,rev=rev+1,error='',updated=? WHERE id=?",
        params![next, now(), id],
    )?;
    if similar {
        REPORTS.notify_one()
    } else {
        BATCH.notify_one()
    }
    Ok(json!({"id":id,"status":next}))
}

#[derive(serde::Deserialize, Default)]
pub struct View {
    report: Option<String>,
}

fn describe(c: &Connection, uid: i64) -> Result<Vec<Value>> {
    let mut query=c.prepare("SELECT j.id,j.kind,j.photos,j.state,j.rev,j.total,j.done,j.skipped,j.lost,j.error,j.updated,
        f.node,f.name,f.parent,f.rev
        FROM file_jobs j LEFT JOIN file_job_items f ON j.state='blocked' AND f.seq=(
        SELECT seq FROM file_job_items WHERE job=j.id ORDER BY seq LIMIT 1)
        WHERE j.uid=? AND (j.kind='similar' OR j.state NOT IN ('done','stopped')
         OR j.id IN (SELECT id FROM file_jobs WHERE uid=? AND kind<>'similar' ORDER BY id DESC LIMIT 20))
        ORDER BY j.id DESC")?;
    let rows = query.query_map(params![uid, uid], |r| {
        Ok(json!({
            "id":r.get::<_,i64>(0)?,"kind":r.get::<_,String>(1)?,"photos":r.get::<_,bool>(2)?,
            "state":r.get::<_,String>(3)?,"rev":r.get::<_,i64>(4)?,"total":r.get::<_,i64>(5)?,
            "done":r.get::<_,i64>(6)?,"skipped":r.get::<_,i64>(7)?,"lost":r.get::<_,i64>(8)?,
            "error":r.get::<_,String>(9)?,"updated":r.get::<_,i64>(10)?,
            "node":r.get::<_,Option<i64>>(11)?,"name":r.get::<_,Option<String>>(12)?,
            "parent":r.get::<_,Option<i64>>(13)?,"nodeRev":r.get::<_,Option<i64>>(14)?
        }))
    })?;
    let mut items: Vec<Value> = rows.collect::<rusqlite::Result<_>>()?;
    for item in &mut items {
        if item["kind"] == "similar" && item["state"] == "running" {
            item["held"] = json!(background::paused(c, uid, "similar")?);
        }
    }
    Ok(items)
}

pub async fn list(
    State(app): State<App>,
    h: HeaderMap,
    Query(view): Query<View>,
) -> Result<Json<Value>> {
    blocking(app, move |app| {
        let c = app.db.lock().unwrap();
        let uid = user(&c, &h)?;
        let jobs = describe(&c, uid)?;
        let report = similar::Report::read(&c, uid, view.report.as_deref())?;
        drop(c);
        Ok(Json(json!({
            "owner":uid,"jobs":jobs,"groups":report.groups(),"issues":report.issues
        })))
    })
    .await
}

async fn lane(app: App, notify: &'static Notify, step: fn(&App) -> Result<bool>) {
    loop {
        match blocking(app.clone(), step).await {
            Ok(true) => tokio::task::yield_now().await,
            Ok(false) => tokio::select! {
                _=notify.notified()=>{},
                _=tokio::time::sleep(Duration::from_secs(3))=>{}
            },
            Err(e) => {
                eprintln!("后台文件任务等待重试 {e:?}");
                tokio::time::sleep(Duration::from_secs(5)).await;
            }
        }
    }
}

pub async fn serve(app: App) {
    tokio::join!(
        lane(app.clone(), &BATCH, batch::step),
        lane(app.clone(), &upload::TRANSFERS, upload::transfer),
        lane(app, &REPORTS, similar::step)
    );
}
