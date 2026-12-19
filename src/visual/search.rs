//! Query rasters have request lifetime only. A result is keyed by the
//! account's current source, never by a path, upload name or object hash.
use super::rank::{Candidate, Mode};
use super::{signature, Index, Signature};
use crate::accounts::user;
use crate::core::{err, num, Result};
use crate::server::writable;
use crate::{background, blocking, inference, photos, search, video, App};
use axum::body::{to_bytes, Body};
use axum::extract::{Query, State};
use axum::http::HeaderMap;
use axum::Json;
use rusqlite::{params, Connection};
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::io::Cursor;
use std::time::{Duration, Instant};
use tokio::sync::{oneshot, Semaphore};

const BODY_LIMIT: usize = 4 * 1024 * 1024;
const REFINE_LIMIT: usize = 4;
const REFINE_BUDGET: Duration = Duration::from_secs(8);
static SLOTS: Semaphore = Semaphore::const_new(2);

#[derive(Deserialize)]
pub(crate) struct Options {
    mode: String,
    #[serde(default)]
    trash: bool,
}

struct QueryImage {
    mode: Mode,
    layout: Signature,
    semantic: Option<Vec<f64>>,
}

struct Results {
    candidates: Vec<Candidate>,
    indexed: usize,
    total: usize,
    damaged: usize,
}

// Enumerate references separately: several paths can refer to the same
// large index. Decode it at most once and release it before reading the next.
fn sources(c: &Connection, uid: i64, trash: bool) -> Result<BTreeMap<i64, (String, bool)>> {
    let mut q = c.prepare(
        "SELECT m.source,m.object,n.name FROM media_current m
        JOIN nodes n ON n.id=m.node WHERE m.uid=? AND (n.trash IS NULL OR ?)",
    )?;
    let mut rows = q.query(params![uid, trash])?;
    let mut active = BTreeMap::new();
    while let Some(row) = rows.next()? {
        let name = row.get::<_, String>(2)?;
        if photos::supported(&name) {
            active.insert(row.get(0)?, (row.get(1)?, video::is_video(&name)));
        }
    }
    Ok(active)
}

fn collect(
    c: &Connection,
    uid: i64,
    trash: bool,
    query: &QueryImage,
    check: impl Fn() -> Result<bool>,
) -> Result<Results> {
    let active = sources(c, uid, trash)?;
    let mut out = Results {
        candidates: vec![],
        indexed: 0,
        total: active.len(),
        damaged: 0,
    };
    let mut q = c.prepare(
        "SELECT kind,result FROM photo_analysis
        WHERE source=?1 AND error='' AND ((kind='visual' AND ?2) OR (kind='semantic' AND ?3))",
    )?;
    for (i, (source, (object, video))) in active.into_iter().enumerate() {
        if i % 64 == 0 && !check()? {
            return err("搜索已停止或设置已变化，请重试");
        }
        let mut candidate = Candidate::new(source, object, query.mode);
        let mut available = false;
        let mut rows = q.query(params![
            source,
            query.mode.uses_layout(),
            query.semantic.is_some()
        ])?;
        while let Some(row) = rows.next()? {
            let raw = row.get::<_, String>(1)?;
            let valid = if row.get::<_, String>(0)? == "visual" {
                let value = serde_json::from_str(&raw).unwrap_or_default();
                match Index::read(&value) {
                    Ok(index) if (index.step != 0) == video => {
                        candidate.compare(&index, &query.layout);
                        true
                    }
                    _ => false,
                }
            } else {
                query
                    .semantic
                    .as_deref()
                    .is_some_and(|vector| candidate.content(&raw, vector, video))
            };
            available |= valid;
            if !valid {
                out.damaged += 1
            }
        }
        if available {
            out.indexed += 1;
            out.candidates.push(candidate);
        }
    }
    Ok(out)
}

fn run(
    app: &App,
    h: &HeaderMap,
    options: Options,
    mode: Mode,
    bytes: &[u8],
    cancelled: oneshot::Sender<()>,
) -> Result<Value> {
    let (uid, cfg, memory) = {
        let c = app.db.lock().unwrap();
        (
            user(&c, h)?,
            photos::settings(&c)?,
            num(&background::limits(&c)?, "memory"),
        )
    };
    if cfg["visual"] != true {
        return err("以图搜图已关闭，请在管理员 → 媒体索引开启");
    }
    if mode == Mode::Content && cfg["semantic"] != true {
        return err("相似内容需要语义搜索，请在管理员 → 媒体索引开启");
    }
    let check = || -> Result<bool> {
        if cancelled.is_closed() || *app.stop.borrow() {
            return Ok(false);
        }
        let c = app.db.lock().unwrap();
        Ok(user(&c, h)? == uid && photos::settings(&c)?["epoch"] == cfg["epoch"])
    };
    let image = signature::decode(Cursor::new(bytes), 8_000_000)?;
    let mut notes = vec![];
    let layout = Signature::from_rgb(&signature::pixels(&image, 32))?;
    let semantic = if mode.uses_vector() && cfg["semantic"] == true {
        match inference::query_image(&app.root, &signature::pixels(&image, 224), memory) {
            Ok(vector) => Some(vector),
            Err(e) if mode == Mode::Auto => {
                notes.push(format!("本次仅匹配画面。{}", e.1));
                None
            }
            Err(e) => return Err(e),
        }
    } else {
        None
    };
    drop(image);
    let query = QueryImage {
        mode,
        layout,
        semantic,
    };
    let mut results = collect(&search::snapshot(app)?, uid, options.trash, &query, check)?;
    if results.damaged > 0 {
        notes.push(format!(
            "{} 项索引无法读取，可在媒体索引重建。",
            results.damaged
        ));
    }
    // No long-lived read transaction during the candidate seeks.
    let mut eligible = results
        .candidates
        .iter_mut()
        .filter_map(|c| c.priority().map(|score| (score, c)))
        .collect::<Vec<_>>();
    eligible.sort_by(|a, b| b.0.total_cmp(&a.0));
    let deadline = Instant::now() + REFINE_BUDGET;
    let mut coarse = false;
    for (_, candidate) in eligible.into_iter().take(REFINE_LIMIT) {
        if !check()? {
            return err("搜索已停止或设置已变化，请重试");
        }
        if Instant::now() >= deadline {
            coarse = true;
            break;
        }
        if candidate
            .refine(&app.root, &query.layout, || {
                Ok(Instant::now() < deadline && check()?)
            })
            .is_err()
        {
            coarse = true;
        }
    }
    if coarse {
        notes.push("部分视频无法精查，仅使用已保存的采样时间。".into())
    }
    let current = sources(&search::snapshot(app)?, uid, options.trash)?;
    let mut matches = BTreeMap::new();
    for candidate in results.candidates {
        let id = candidate.source;
        if current.contains_key(&id) {
            if let Some(hit) = candidate.hit() {
                matches.insert(id, hit);
            }
        }
    }
    if !check()? {
        return err("搜索已停止或设置已变化，请重试");
    }
    Ok(
        json!({"matches":matches,"semantic":query.semantic.is_some(),
        "indexed":results.indexed,"total":results.total,"note":notes.join(" ")}),
    )
}

pub(crate) async fn search_image(
    State(app): State<App>,
    h: HeaderMap,
    Query(options): Query<Options>,
    body: Body,
) -> Result<Json<Value>> {
    writable(&h)?;
    let mode = Mode::parse(&options.mode)?;
    // A client that never finishes sending a picture must not monopolize a
    // search slot. Recheck the session in run after waiting for the body.
    let headers = h.clone();
    blocking(app.clone(), move |a| user(&a.db.lock().unwrap(), &headers)).await?;
    let slot = SLOTS.acquire().await.unwrap();
    let bytes =
        match tokio::time::timeout(Duration::from_secs(30), to_bytes(body, BODY_LIMIT)).await {
            Ok(Ok(bytes)) => bytes,
            Ok(Err(_)) => return err("查询图片无法读取或超过 4 MiB，请缩小后重试"),
            Err(_) => return err("接收查询图片超时，请检查网络后重试"),
        };
    // Dropping the HTTP future also drops the receiver, allowing an in-flight
    // scan or FFmpeg seek to stop even while spawn_blocking is running.
    let (cancel, _alive) = oneshot::channel();
    blocking(app, move |a| {
        let _slot = slot;
        run(a, &h, options, mode, &bytes, cancel).map(Json)
    })
    .await
}
