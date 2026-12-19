//! Durable index intents. A source change and its dirty marker commit together.
//! Only the dispatcher takes work. It releases SQL before decoding or inference,
//! then checks the source, ticket and settings again in the publishing transaction.
use crate::accounts::{is_admin, require_admin, user};
use crate::core::{err, now, num, txt, Error, Result};
use crate::server::writable;
use crate::settings::setting;
use crate::{blocking, documents, inference, models, photos, search, settings, upload, video, App};
use axum::extract::State;
use axum::http::{HeaderMap, StatusCode};
use axum::Json;
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use std::fs;
use std::time::Duration;
fn text(kind: &str) -> bool {
    matches!(kind, "ocr" | "documents")
}
pub fn paused(c: &Connection, uid: i64, kind: &str) -> Result<bool> {
    Ok(c.query_row("SELECT EXISTS(SELECT 1 FROM index_control WHERE paused AND owner IN (0,?1) AND category IN ('all',?2))",params![uid,kind],|r|r.get(0))?)
}
fn default_limits() -> Value {
    json!({"workers":1,"memory":1024,"delay":100,"retry":0})
}
fn valid_limits(config: &Value) -> bool {
    let options = [
        ("workers", &[1, 2][..]),
        ("memory", &[512, 1024, 2048][..]),
        ("delay", &[0, 100, 500][..]),
        ("retry", &[0, 1, 3][..]),
    ];
    config
        .as_object()
        .is_some_and(|obj| obj.len() == options.len())
        && options
            .into_iter()
            .all(|(key, choices)| config[key].as_i64().is_some_and(|n| choices.contains(&n)))
}
pub(crate) fn limits(c: &Connection) -> Result<Value> {
    let raw = setting(c, "indexLimits", &default_limits().to_string())?;
    match serde_json::from_str(&raw) {
        Ok(config) if valid_limits(&config) => Ok(config),
        _ => err("索引资源设置损坏，请管理员停止服务后运行 --reset-settings"),
    }
}
fn bump(c: &Connection, uid: i64) -> Result<()> {
    c.execute(
        "INSERT INTO index_revision VALUES(?,1) ON CONFLICT(uid) DO UPDATE SET rev=rev+1",
        [uid],
    )?;
    Ok(())
}
pub fn command(c: &Connection, uid: i64, action: &str, v: &Value) -> Result<Value> {
    let cat = txt(v, "category");
    let site = match v.get("global") {
        None => false,
        Some(Value::Bool(value)) => *value,
        _ => return err("请指定操作范围"),
    };
    if action != "indexLimits"
        && !text(cat)
        && !photos::KINDS.contains(&cat)
        && cat != "all"
        && !(cat == "similar" && action == "indexPause")
    {
        return err("无效的索引类别");
    }
    if site || action == "indexLimits" {
        require_admin(c, uid)?
    }
    let owner = if site { 0 } else { uid };
    match action {
        "indexLimits" => {
            let config = &v["limits"];
            if !valid_limits(config) {
                return err("请检查后台任务资源选项");
            }
            if v["previous"] != limits(c)? {
                return err("索引资源设置已变化，请刷新后重新核对");
            }
            c.execute(
                "INSERT OR REPLACE INTO settings VALUES('indexLimits',?)",
                [config.to_string()],
            )?;
        }
        "indexPause" => {
            let Some(value) = v["paused"].as_bool() else {
                return err("请明确指定暂停或继续");
            };
            c.execute(
                "INSERT OR REPLACE INTO index_control(owner,category,paused) VALUES(?,?,?)",
                params![owner, cat, value],
            )?;
        }
        "indexRetry" => {
            // Omitting an ID explicitly requests all failures in the category.
            // Invalid IDs must never silently widen the scope.
            let id = match v.get("id") {
                None => 0,
                Some(value) => match value.as_i64() {
                    Some(id) if id > 0 => id,
                    _ => return err("请选择需要重试的项目"),
                },
            };
            // A disabled category retains its tickets, including the original
            // failure. "Retry all" must target only the visible categories.
            let cfg = enabled(c)?;
            if cat != "all" && cfg[cat] != true {
                return err("该索引已关闭，请先开启再重试");
            }
            let count=c.execute(
                "UPDATE index_tasks SET issue='',attempts=0,again=0,ticket=lower(hex(randomblob(16)))
                 WHERE again<0 AND (?1='all' OR category=?1)
                   AND category IN (SELECT key FROM json_each(?4) WHERE type='true')
                   AND version IN (SELECT current FROM nodes
                     WHERE (?2=0 OR uid=?2) AND trash IS NULL AND (?3=0 OR id=?3))",
                params![cat,owner,id,cfg.to_string()])?;
            if count == 0 {
                return err("没有可重试的失败项，请刷新任务状态");
            }
        }
        _ => return err("无效的后台任务操作"),
    }
    bump(c, uid)?;
    Ok(json!({"ok":true}))
}

pub fn rescan(c: &Connection) -> Result<()> {
    c.execute("INSERT OR IGNORE INTO index_dirty SELECT id FROM nodes WHERE folder=0 AND current IS NOT NULL",[])?;
    Ok(())
}
fn enabled(c: &Connection) -> Result<Value> {
    let mut cfg = photos::settings(c)?;
    let opts = settings::read(c)?;
    cfg["documents"] = opts.documents.into();
    cfg["ocr"] = opts.ocr.into();
    cfg["textEpoch"] = setting(c, "indexEpoch", "initial")?.into();
    Ok(cfg)
}

// A category depends on the source type, never on the containing space.
fn format_for(name: &str, kind: &str) -> Option<String> {
    if text(kind) {
        let fmt = search::format(name);
        return (!fmt.is_empty() && (kind == "ocr") == (fmt == "ocr")).then_some(fmt);
    }
    (if kind == "speech" {
        video::is_video(name)
    } else {
        photos::supported(name)
    })
    .then(|| kind.to_owned())
}

// A rebuild has its own ticket. Existing values remain searchable until the
// replacement commits. Trashed sources wait for restore, even across restarts.
pub fn rebuild(c: &Connection, cat: &str) -> Result<i64> {
    let mut q =
        c.prepare("SELECT current,name FROM nodes WHERE folder=0 AND current IS NOT NULL")?;
    let mut rows = q.query([])?;
    let mut insert=c.prepare("INSERT OR REPLACE INTO index_tasks(version,category,format,rebuild,ticket) VALUES(?,?,?,1,lower(hex(randomblob(16))))")?;
    let mut total = 0;
    while let Some(r) = rows.next()? {
        let Some(fmt) = format_for(&r.get::<_, String>(1)?, cat) else {
            continue;
        };
        insert.execute(params![r.get::<_, i64>(0)?, cat, fmt])?;
        total += 1;
    }
    Ok(total)
}
// A consolidation can satisfy previously pending (even failed) work with
// another object's result. An explicit rebuild still needs a new result.
pub fn reuse_after_merge(c: &Connection) -> Result<()> {
    c.execute(
        "DELETE FROM index_tasks AS t WHERE t.rebuild=0 AND t.category IN ('documents','ocr')
        AND EXISTS(SELECT 1 FROM versions v JOIN nodes n ON n.id=v.node AND n.current=v.id
         JOIN content_index i ON i.uid=n.uid AND i.object=v.object AND i.kind=t.format
         WHERE v.id=t.version AND i.error='' AND (i.kind<>'ocr' OR EXISTS
          (SELECT 1 FROM ocr_layout l WHERE l.uid=i.uid AND l.object=i.object)))",
        [],
    )?;
    c.execute(
        "DELETE FROM index_tasks AS t WHERE t.rebuild=0 AND EXISTS(
        SELECT 1 FROM media_current m JOIN photo_analysis a ON m.source=a.source
        WHERE m.version=t.version AND a.kind=t.category AND a.error='')",
        [],
    )?;
    Ok(())
}
fn discover(c: &Connection, cfg: &Value) -> Result<bool> {
    let mut read=c.prepare("SELECT n.id,n.current,n.name,m.source,n.uid,m.object FROM index_dirty d JOIN nodes n ON n.id=d.node JOIN media_current m ON m.node=n.id LIMIT 128")?;
    let mut items = read.query([])?;
    let mut create=c.prepare("INSERT OR IGNORE INTO index_tasks(version,category,format,ticket) VALUES(?,?,?,lower(hex(randomblob(16))))")?;
    let mut content=c.prepare("SELECT EXISTS(SELECT 1 FROM content_index i WHERE uid=? AND object=? AND kind=? AND error=''
        AND (kind<>'ocr' OR EXISTS(SELECT 1 FROM ocr_layout l WHERE l.uid=i.uid AND l.object=i.object)))")?;
    let mut expire=c.prepare("DELETE FROM index_tasks WHERE version=? AND category=? AND (format IS NOT ? OR (rebuild=0 AND ?))")?;
    let mut photo = c.prepare(
        "SELECT EXISTS(SELECT 1 FROM photo_analysis WHERE source=? AND kind=? AND error='')",
    )?;
    let mut processed = vec![];
    while let Some(row) = items.next()? {
        let id = row.get::<_, i64>(0)?;
        let ver = row.get::<_, i64>(1)?;
        let name = row.get::<_, String>(2)?;
        let source = row.get::<_, i64>(3)?;
        for cat in ["ocr", "documents"].into_iter().chain(photos::KINDS) {
            let fmt = format_for(&name, cat);
            let ready = match &fmt {
                None => false,
                Some(f) if text(cat) => content.query_row(
                    params![row.get::<_, i64>(4)?, row.get::<_, String>(5)?, f],
                    |r| r.get::<_, bool>(0),
                )?,
                Some(_) => photo.query_row(params![source, cat], |r| r.get::<_, bool>(0))?,
            };
            // A rename keeps a request unless it changes the extractor.
            expire.execute(params![ver, cat, fmt, ready])?;
            if fmt.is_some() && cfg[cat] == true && !ready {
                create.execute(params![ver, cat, fmt])?;
            }
        }
        processed.push(id);
    }
    let mut remove = c.prepare("DELETE FROM index_dirty WHERE node=?")?;
    for id in &processed {
        remove.execute([id])?;
    }
    Ok(processed.len() == 128)
}

#[derive(Debug)]
struct Work {
    uid: i64,
    id: i64,
    version: i64,
    name: String,
    object: String,
    kind: String,
    fmt: String,
    ticket: String,
    epoch: Value,
    visual_step: Option<u64>,
    attempts: i64,
    rebuild: bool,
}
fn epoch(cfg: &Value, cat: &str, name: &str) -> Value {
    // Video OCR depends on both the text switch and the sampling plan.
    if cat == "ocr" && video::is_video(name) {
        return json!([cfg["textEpoch"], cfg["epoch"]]);
    }
    cfg[if text(cat) { "textEpoch" } else { "epoch" }].clone()
}
fn next(c: &Connection, cfg: &Value, categories: &[&str]) -> Result<Option<Work>> {
    let mut stmt=c.prepare("SELECT n.uid,n.id,n.current,n.name,v.object,t.format,t.ticket,t.attempts,t.rebuild
 FROM index_tasks t JOIN versions v ON v.id=t.version JOIN nodes n ON n.id=v.node AND n.current=t.version JOIN users u ON u.id=n.uid
 WHERE t.category=?1 AND t.again>=0 AND t.again<=?2 AND n.trash IS NULL AND NOT u.disabled
 AND NOT EXISTS (SELECT 1 FROM index_dirty d WHERE d.node=n.id)
 AND NOT EXISTS (SELECT 1 FROM index_control WHERE paused AND owner IN(0,n.uid) AND category IN ('all',?1)) ORDER BY t.again,t.version LIMIT 1")?;
    // One candidate per enabled category. Prioritize older versions, then the
    // caller's order for the same version. This lets a video's dependents
    // run before scanning the next long video in a large import.
    let mut earliest: Option<Work> = None;
    for &kind in categories {
        if cfg[kind] != true {
            continue;
        }
        if let Some(item) = stmt
            .query_row(params![kind, now()], |r| {
                let name = r.get::<_, String>(3)?;
                Ok(Work {
                    uid: r.get(0)?,
                    id: r.get(1)?,
                    version: r.get(2)?,
                    epoch: epoch(cfg, kind, &name),
                    name,
                    object: r.get(4)?,
                    kind: kind.into(),
                    fmt: r.get(5)?,
                    ticket: r.get(6)?,
                    attempts: r.get(7)?,
                    rebuild: r.get(8)?,
                    visual_step: cfg["visualStep"].as_u64().filter(|_| cfg["visual"] == true),
                })
            })
            .optional()?
        {
            if earliest
                .as_ref()
                .is_none_or(|prior| item.version < prior.version)
            {
                earliest = Some(item);
            }
        }
    }
    Ok(earliest)
}
impl Work {
    fn current(&self, c: &Connection) -> Result<bool> {
        let cfg = enabled(c)?;
        if cfg[&self.kind] != true
            || epoch(&cfg, &self.kind, &self.name) != self.epoch
            || paused(c, self.uid, &self.kind)?
        {
            return Ok(false);
        }
        Ok(c.query_row("SELECT EXISTS(SELECT 1 FROM index_tasks t JOIN versions v ON t.version=v.id JOIN nodes n ON v.node=n.id AND n.current=v.id JOIN users u ON n.uid=u.id
    WHERE t.ticket=? AND t.version=? AND n.id=? AND n.uid=? AND v.object=? AND n.name=? AND n.trash IS NULL AND NOT u.disabled)",params![self.ticket,self.version,self.id,self.uid,self.object,self.name],|r|r.get(0))?)
    }
    fn keyframes(&self, app: &App) -> Result<Option<Vec<f64>>> {
        if self.visual_step.is_none() {
            return Ok(None);
        }
        let index = app
            .db
            .lock()
            .unwrap()
            .query_row(
                "SELECT a.result FROM photo_analysis a JOIN media_sources s ON s.id=a.source
             WHERE s.uid=? AND s.object=? AND a.kind='visual' AND a.error=''",
                params![self.uid, self.object],
                |r| r.get::<_, String>(0),
            )
            .optional()?;
        // A paused, missing or failed scan must not prevent independent
        // recognition. Keep any previously published plan during rebuilds.
        index.as_deref().map(crate::visual::keyframes).transpose()
    }

    fn compute(&self, app: &App, memory: i64) -> Result<Value> {
        let root = &app.root;
        let kind = self.kind.as_str();
        // Shutdown must be able to stop a long decode while leaving its
        // original ticket pending for the next startup.
        let current = || {
            if *app.stop.borrow() {
                return Ok(false);
            }
            self.current(&app.db.lock().unwrap())
        };
        if kind == "visual" {
            let Some(step) = self.visual_step else {
                return err("以图搜图已关闭或视频采样间隔无效");
            };
            return crate::visual::build(
                root,
                &upload::object_path(root, &self.object)?,
                video::is_video(&self.name),
                step,
                current,
            );
        }
        if video::is_video(&self.name) {
            let path = upload::object_path(root, &self.object)?;
            return match kind {
                "meta" => video::metadata(root, &path),
                "geo" => {
                    let m = video::metadata(root, &path)?;
                    Ok(if m["lat"].is_number() && m["lng"].is_number() {
                        json!([m["lat"], m["lng"]])
                    } else {
                        Value::Null
                    })
                }
                "speech" => video::transcribe(root, &path, current),
                _ => {
                    let mut samples = Vec::new();
                    let recognize = |time: f64, image: &std::path::Path| {
                        if !current()? {
                            return err("索引任务已变更");
                        }
                        let result = inference::frame(root, kind, image, memory)?;
                        samples.push(json!({"time":time,"result":result}));
                        Ok(())
                    };
                    if let Some(times) = self.keyframes(app)? {
                        video::keyframes(root, &path, &times, recognize)?;
                    } else {
                        video::frames(root, &path, recognize)?;
                    }
                    if kind == "ocr" {
                        search::video_text(samples)
                    } else {
                        Ok(json!({"frames":samples}))
                    }
                }
            };
        }
        match kind {
            "geo" | "meta" => photos::properties(root, &self.object, &self.name, kind),
            "documents" => {
                let path = upload::object_path(root, &self.object)?;
                if !fs::symlink_metadata(&path)?.is_file() {
                    return err("文档对象路径异常");
                }
                documents::extract(&path, &self.fmt)
                    .map(|s| json!({"text":s}))
                    .map_err(|e| Error(StatusCode::CONFLICT, e))
            }
            k => inference::predict(root, k, &self.object, "", memory),
        }
    }
    fn publish(&self, c: &rusqlite::Transaction<'_>, mut value: Value) -> Result<()> {
        let kind = self.kind.as_str();
        if text(kind) {
            let body = value["text"].take();
            let Some(body) = body.as_str() else {
                return err("无法提取文字");
            };
            if kind == "ocr" && body.len() > 524288 {
                return err("画面文字超过 512 KiB");
            }
            c.execute("INSERT INTO content_index(uid,object,kind,body,error) VALUES(?,?,?,?,'') ON CONFLICT(uid,object,kind) DO UPDATE SET body=excluded.body,error=''",params![self.uid,self.object,self.fmt,body])?;
            if kind == "ocr" {
                c.execute(
                    "INSERT OR REPLACE INTO ocr_layout(uid,object,layout) VALUES(?,?,?)",
                    params![self.uid, self.object, value.to_string()],
                )?;
            }
        } else {
            let source = c.query_row(
                "SELECT source FROM media_current WHERE version=?",
                [self.version],
                |r| r.get::<_, i64>(0),
            )?;
            photos::publish(c, self.uid, source, kind, value, self.rebuild)?;
        }
        // Multiple version tickets can share one successful publication.
        c.execute(
            "DELETE FROM index_tasks WHERE category=? AND format=? AND version IN
            (SELECT version FROM media_current WHERE uid=? AND object=?)",
            params![kind, self.fmt, self.uid, self.object],
        )?;
        bump(c, self.uid)
    }
    fn run(&self, app: &App, limits: &Value) -> Result<()> {
        let result = self.compute(app, num(limits, "memory"));
        let mut c = app.db.lock().unwrap();
        if *app.stop.borrow() || !self.current(&c)? {
            return Ok(());
        }
        let outcome = result.and_then(|value| {
            let tx = c.transaction()?;
            self.publish(&tx, value)?;
            tx.commit()?;
            Ok(())
        });
        if let Err(e) = outcome {
            let again = if self.attempts < num(limits, "retry") {
                now() + 5 * (self.attempts + 1)
            } else {
                -1
            };
            c.execute(
                "UPDATE index_tasks SET issue=?,attempts=attempts+1,again=? WHERE category=? AND format=? AND version IN (SELECT version FROM media_current WHERE uid=? AND object=?)",
                params![
                    e.1.chars().take(240).collect::<String>(),
                    again,
                    self.kind,self.fmt,self.uid,self.object
                ],
            )?;
            bump(&c, self.uid)?;
        }
        Ok(())
    }
}

fn plan(app: &App) -> Result<(Vec<Work>, Value, bool)> {
    let (cfg, limits, more) = {
        let mut c = app.db.lock().unwrap();
        let cfg = enabled(&c)?;
        let limits = limits(&c)?;
        let tx = c.transaction()?;
        let more = discover(&tx, &cfg)?;
        tx.commit()?;
        (cfg, limits, more)
    };
    let mut kinds = vec!["visual", "ocr"];
    if cfg["faces"] == true && models::model_dir(&app.root, "faces").is_ok() {
        kinds.push("faces")
    }
    if (cfg["semantic"] == true || cfg["scenes"] == true)
        && models::model_dir(&app.root, "clip").is_ok()
    {
        kinds.extend(["scenes", "semantic"])
    }
    kinds.push("speech");
    let c = app.db.lock().unwrap();
    let mut work = Vec::new();
    if let Some(item) = next(&c, &cfg, &["documents", "meta", "geo"])? {
        work.push(item)
    }
    if work.len() < num(&limits, "workers") as usize {
        if let Some(item) = next(&c, &cfg, &kinds)? {
            work.push(item)
        }
    }
    Ok((work, limits, more))
}

pub async fn serve(app: App) {
    loop {
        inference::retire(false);
        let delay = match blocking(app.clone(), plan).await {
            Ok((work, limits, more)) => {
                let delay = if work.is_empty() && !more {
                    650
                } else {
                    num(&limits, "delay") as u64
                };
                let mut batch = tokio::task::JoinSet::new();
                for item in work {
                    let limits = limits.clone();
                    batch.spawn(blocking(app.clone(), move |a| item.run(a, &limits)));
                }
                while let Some(done) = batch.join_next().await {
                    if let Ok(Err(e)) = done {
                        eprintln!("索引任务异常 {}", e.1)
                    }
                }
                delay
            }
            Err(e) => {
                eprintln!("后台索引等待重试 {}", e.1);
                2000
            }
        };
        tokio::time::sleep(Duration::from_millis(delay)).await;
    }
}

pub fn summary(c: &Connection, uid: i64) -> Result<Value> {
    let admin = is_admin(c, uid)?;
    let cfg = enabled(c)?;
    let mut result = json!({
        "owner":uid,"limits":limits(c)?,"defaults":default_limits(),"mine":{},"site":{},
        "pending":{},"failed":{},"problems":[],"personal":{},
        "textEpoch":cfg["textEpoch"],"photoEpoch":cfg["epoch"],
        "rev":c.query_row("SELECT coalesce((SELECT rev FROM index_revision WHERE uid=?),0)",[uid],|r|r.get::<_,i64>(0))?
    });
    let mut controls =
        c.prepare("SELECT owner,category FROM index_control WHERE paused AND owner IN (0,?)")?;
    let mut rows = controls.query([uid])?;
    while let Some(row) = rows.next()? {
        let group = if row.get::<_, i64>(0)? == 0 {
            "site"
        } else {
            "mine"
        };
        result[group][row.get::<_, String>(1)?] = true.into();
    }
    // Count actual work, not version tickets. One failed source has one
    // retry button but all visible copies must surface its error.
    let mut q = c.prepare(
        "SELECT t.category,m.uid,max(t.again),min(m.node),max(t.rebuild),
            CASE WHEN m.uid=?1 AND max(t.again)<0 THEN min(t.issue) END,
            CASE WHEN m.uid=?1 AND max(t.again)<0 THEN json_group_array(m.node) END
        FROM index_tasks t JOIN media_current m ON m.version=t.version
        JOIN nodes n ON n.id=m.node WHERE n.trash IS NULL AND (m.uid=?1 OR ?2)
          AND t.category IN (SELECT key FROM json_each(?3) WHERE type='true')
        GROUP BY m.source,t.category,t.format ORDER BY min(m.node),t.category",
    )?;
    let mut rows = q.query(params![uid, admin, cfg.to_string()])?;
    while let Some(row) = rows.next()? {
        let kind = row.get::<_, String>(0)?;
        let mine = row.get::<_, i64>(1)? == uid;
        let failed = row.get::<_, i64>(2)? < 0;
        let group = if failed { "failed" } else { "pending" };
        result[group][&kind] = json!(num(&result[group], &kind) + 1);
        if mine && !failed {
            result["personal"][&kind] = json!(num(&result["personal"], &kind) + 1);
        }
        if mine && failed {
            let ids =
                serde_json::from_str::<Vec<i64>>(&row.get::<_, String>(6)?).unwrap_or_default();
            result["problems"].as_array_mut().unwrap().push(json!({
                "id":row.get::<_,i64>(3)?,"ids":ids,"kind":kind,
                "error":row.get::<_,String>(5)?,"rebuild":row.get::<_,bool>(4)?
            }));
        }
    }
    Ok(result)
}
pub fn annotate(c: &Connection, uid: i64, data: &mut Value) -> Result<()> {
    let status = summary(c, uid)?;
    let mut nodes: std::collections::HashMap<_, _> = data["nodes"]
        .as_array_mut()
        .unwrap()
        .iter_mut()
        .map(|n| (num(n, "id"), n))
        .collect();
    for issue in status["problems"].as_array().unwrap() {
        for id in issue["ids"]
            .as_array()
            .unwrap()
            .iter()
            .filter_map(Value::as_i64)
        {
            let Some(n) = nodes.get_mut(&id) else {
                continue;
            };
            let k = txt(issue, "kind");
            if text(k) && n["index"] == "pending" {
                n["index"] = "failed".into();
                n["indexError"] = issue["error"].clone()
            }
            let media = if n["photo"].is_object() {
                "photo"
            } else {
                "media"
            };
            if !text(k) && n[media]["index"][k] == "pending" {
                n[media]["index"][k] = "error".into();
                n[media]["errors"][k] = issue["error"].clone()
            }
        }
    }
    data["background"] = status;
    Ok(())
}
pub async fn status(State(app): State<App>, h: HeaderMap) -> Result<Json<Value>> {
    blocking(app, move |a| {
        let c = a.db.lock().unwrap();
        let uid = user(&c, &h)?;
        Ok(Json(summary(&c, uid)?))
    })
    .await
}
pub async fn semantic(
    State(app): State<App>,
    h: HeaderMap,
    Json(v): Json<Value>,
) -> Result<Json<Value>> {
    writable(&h)?;
    let query = txt(&v, "query").trim().to_owned();
    if query.is_empty() || query.chars().count() > 256 {
        return err("请输入不超过 256 字的语义描述");
    }
    blocking(app, move |a| {
        let (uid, cfg, limit) = {
            let c = a.db.lock().unwrap();
            (
                user(&c, &h)?,
                photos::settings(&c)?,
                num(&limits(&c)?, "memory"),
            )
        };
        if cfg["semantic"] != true {
            return err("语义搜索已关闭");
        }
        let vector = inference::predict(&a.root, "text", "", &query, limit)?;
        let result =
            photos::semantic_matches(&search::snapshot(a)?, uid, v["trash"] == true, vector)?;
        let c = a.db.lock().unwrap();
        if user(&c, &h)? != uid || photos::settings(&c)?["epoch"] != cfg["epoch"] {
            return err("语义设置已变化，请重试");
        }
        Ok(Json(result))
    })
    .await
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::database;

    fn fixture() -> Result<Connection> {
        let c = database::memory()?;
        c.execute_batch(
            "INSERT INTO users(id,name,password,quota) VALUES(1,'owner','',100);
             INSERT INTO objects VALUES('a','a',1),('b','b',1);
             INSERT INTO nodes(id,uid,name,current,modified) VALUES(1,1,'one.png',1,0);
             INSERT INTO versions(id,node,object,size,created) VALUES(1,1,'a',1,0),(2,1,'b',1,0);",
        )?;
        Ok(c)
    }

    fn take(c: &Connection) -> Result<Work> {
        let cfg = enabled(c)?;
        discover(c, &cfg)?;
        Ok(next(c, &cfg, &["ocr"])?.expect("missing OCR task"))
    }

    #[test]
    fn disabled_failures_survive_personal_and_site_retries() -> Result<()> {
        let c = fixture()?;
        let cfg = enabled(&c)?;
        discover(&c, &cfg)?;
        c.execute_batch(
            "UPDATE users SET admin=1;
             UPDATE index_tasks SET issue='missing',again=-1 WHERE category IN ('visual','ocr');
             UPDATE photo_settings SET visual=0,geo=0,epoch=epoch+1;",
        )?;
        let status = summary(&c, 1)?;
        assert_eq!(status["failed"], json!({"ocr":1}));
        assert!(status["pending"]["geo"].is_null() && status["personal"]["geo"].is_null());
        assert_eq!(status["problems"].as_array().unwrap().len(), 1);
        for site in [false, true] {
            let retry = |category| {
                command(
                    &c,
                    1,
                    "indexRetry",
                    &json!({"category":category,"global":site}),
                )
            };
            assert!(retry("visual").is_err());
            retry("all")?;
            assert_eq!(summary(&c, 1)?["failed"], json!({}));
            c.execute(
                "UPDATE index_tasks SET issue='missing',again=-1 WHERE category='ocr'",
                [],
            )?;
        }
        c.execute("UPDATE photo_settings SET visual=1,geo=1,epoch=epoch+1", [])?;
        let status = summary(&c, 1)?;
        assert_eq!(status["failed"]["visual"], 1);
        assert_eq!(status["pending"]["geo"], 1);
        command(&c, 1, "indexRetry", &json!({"category":"visual","id":1}))?;
        assert_eq!(summary(&c, 1)?["personal"]["visual"], 1);
        Ok(())
    }

    #[test]
    fn video_uses_visual_pass_first_without_blocking_fallback_or_other_sources() -> Result<()> {
        let c = fixture()?;
        c.execute_batch(
            "UPDATE nodes SET name='first.mp4';
             INSERT INTO nodes(id,uid,name,current,modified) VALUES(2,1,'later.mp4',3,0);
             INSERT INTO versions VALUES(3,2,'b',1,0);",
        )?;
        let cfg = enabled(&c)?;
        discover(&c, &cfg)?;
        let take = || next(&c, &cfg, &["visual", "ocr"]);
        let first = take()?.unwrap();
        assert_eq!(first.kind, "visual");
        assert_eq!(first.id, 1);
        assert!(first.current(&c)?);
        c.execute("INSERT INTO index_control VALUES(1,'visual',1)", [])?;
        assert!(!first.current(&c)?);
        assert_eq!(take()?.unwrap().kind, "ocr");
        c.execute("DELETE FROM index_control", [])?;
        c.execute(
            "UPDATE index_tasks SET again=-1 WHERE ticket=?",
            [&first.ticket],
        )?;
        let fallback = take()?.unwrap();
        assert_eq!(fallback.kind, "ocr");
        assert_eq!(fallback.id, 1);
        c.execute("UPDATE photo_settings SET visual=0,epoch=epoch+1", [])?;
        assert!(!fallback.current(&c)?);
        assert_eq!(
            next(&c, &enabled(&c)?, &["visual", "ocr"])?.unwrap().kind,
            "ocr"
        );
        Ok(())
    }

    #[test]
    fn in_flight_work_cannot_publish_after_invalidation() -> Result<()> {
        for sql in [
            "UPDATE users SET disabled=1",
            "UPDATE nodes SET current=2",
            "UPDATE nodes SET name='one.txt'",
            "UPDATE nodes SET trash=id",
            "UPDATE versions SET object='b' WHERE id=1",
            "DELETE FROM nodes",
            "DELETE FROM users",
            "INSERT INTO settings VALUES('ocr','false')",
        ] {
            let c = fixture()?;
            let old = take(&c)?;
            assert!(old.current(&c)?);
            c.execute_batch(sql)?;
            assert!(!old.current(&c)?, "{sql}");
        }
        let c = fixture()?;
        let old = take(&c)?;
        rebuild(&c, "ocr")?;
        assert!(!old.current(&c)?);
        let new = take(&c)?;
        assert!(new.current(&c)?);
        search::advance_epoch(&c)?;
        assert!(!new.current(&c)?);
        Ok(())
    }

    #[test]
    fn missing_coordinates_are_backfilled_once_for_duplicate_content() -> Result<()> {
        let c = fixture()?;
        c.execute_batch(
            "INSERT INTO nodes(id,uid,name,current,modified) VALUES(2,1,'two.png',3,0);
             INSERT INTO versions(id,node,object,size,created) VALUES(3,2,'a',1,0);
             INSERT INTO content_index VALUES(1,'a','ocr','existing','');",
        )?;
        let item = take(&c)?;
        let tx = c.unchecked_transaction()?;
        item.publish(
            &tx,
            json!({"text":"a","width":10,"height":8,"boxes":[[0,1,0,0,4,4]]}),
        )?;
        tx.commit()?;
        rescan(&c)?;
        let cfg = enabled(&c)?;
        discover(&c, &cfg)?;
        assert!(next(&c, &cfg, &["ocr"])?.is_none());
        let total: i64 = c.query_row("SELECT count(*) FROM ocr_layout", [], |r| r.get(0))?;
        assert_eq!(total, 1);
        Ok(())
    }
}
