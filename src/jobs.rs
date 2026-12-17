//! Browser-independent file operations. The queue and its effects are committed
//! together. CPU and I/O intensive verification and image work run outside SQL.
use crate::*;
use std::time::Duration;
use tokio::sync::Notify;

static BATCH: Notify = Notify::const_new();
static TRANSFERS: Notify = Notify::const_new();
static REPORTS: Notify = Notify::const_new();

pub fn enqueue_upload(c: &Connection, id: i64) -> Result<()> {
    c.execute("INSERT OR IGNORE INTO upload_finish VALUES(?)", [id])?;
    TRANSFERS.notify_one();
    Ok(())
}
pub fn received() {
    TRANSFERS.notify_one()
}

// A server-generated key contains a colon, which is not a valid client key.
fn record(c: &Connection, uid: i64, op: &str, v: &Value, result: &Value) -> Result<()> {
    c.execute(
        "INSERT INTO actions(uid,key,digest,action,result,created) VALUES(?,?,'',?,?,?)",
        params![uid, txt(v, "key"), op, result.to_string(), now()],
    )?;
    library::after(c, uid, op, v, result)
}

pub fn finish(db: &Db, root: &Path, uid: i64, id: i64) -> Result<Value> {
    upload::finish(db, root, uid, id)?;
    let mut c = db.lock().unwrap();
    let tx = c.transaction()?;
    let (state, rev, node, auto, delegated, enabled, problem): (
        String,
        i64,
        Option<i64>,
        bool,
        bool,
        bool,
        String,
    ) = tx.query_row(
        "SELECT u.status,u.rev,u.node,u.auto_save,f.upload IS NOT NULL,NOT a.disabled,u.error
            FROM uploads u JOIN users a ON a.id=u.uid LEFT JOIN upload_finish f ON f.upload=u.id
            WHERE u.uid=? AND u.id=?",
        params![uid, id],
        |r| {
            Ok((
                r.get(0)?,
                r.get(1)?,
                r.get(2)?,
                r.get(3)?,
                r.get(4)?,
                r.get(5)?,
                r.get(6)?,
            ))
        },
    )?;
    if !enabled || !matches!(state.as_str(), "ready" | "saved") {
        return err("上传任务已变化，请刷新后确认");
    }
    let mut result =
        json!({"id":id,"status":state,"rev":rev,"node":node.unwrap_or_default(),"error":problem});
    if delegated {
        if auto && state == "ready" {
            let request = json!({"id":id,"rev":rev,"key":format!("upload:{id}")});
            tx.execute_batch("SAVEPOINT autosave")?;
            match upload::command(&tx, root, uid, "saveUpload", &request) {
                Ok(saved) => {
                    record(&tx, uid, "saveUpload", &request, &saved)?;
                    result = saved;
                }
                Err(e) => {
                    tx.execute_batch("ROLLBACK TO autosave")?;
                    tx.execute(
                        "UPDATE uploads SET error=? WHERE uid=? AND id=?",
                        params![e.1, uid, id],
                    )?;
                    result["error"] = json!(e.1);
                }
            }
            tx.execute_batch("RELEASE autosave")?;
        }
        tx.execute("DELETE FROM upload_finish WHERE upload=?", [id])?;
    }
    tx.commit()?;
    if delegated && result["status"] == "saved" {
        if let Err(e) = upload::gc(&c, root) {
            eprintln!("待回收上传对象 {e:?}")
        }
    }
    Ok(result)
}

fn transfer(app: &App) -> Result<bool> {
    let next = {
        let c = app.db.lock().unwrap();
        c.query_row(
            "SELECT u.uid,u.id FROM upload_finish f JOIN uploads u ON u.id=f.upload
           JOIN users a ON a.id=u.uid AND a.disabled=0
           WHERE u.status='ready' OR (u.status='uploading' AND u.received=u.size AND u.error='')
           ORDER BY u.id LIMIT 1",
            [],
            |r| Ok((r.get::<_, i64>(0)?, r.get::<_, i64>(1)?)),
        )
        .optional()?
    };
    let Some((uid, id)) = next else {
        return Ok(false);
    };
    if let Err(e) = finish(&app.db, &app.root, uid, id) {
        let c = app.db.lock().unwrap();
        c.execute(
            "UPDATE uploads SET error=? WHERE uid=? AND id=? AND status='uploading' AND error=''",
            params![e.1, uid, id],
        )?;
        return Err(e);
    }
    Ok(true)
}

fn count(c: &Connection, id: i64) -> Result<i64> {
    Ok(c.query_row(
        "SELECT count(*) FROM file_job_items WHERE job=?",
        [id],
        |r| r.get(0),
    )?)
}

fn submit(c: &Connection, uid: i64, v: &Value) -> Result<Value> {
    let kind = txt(v, "kind");
    if !matches!(kind, "move" | "copy" | "trash" | "restore" | "purge") || v["confirm"] != true {
        return err("请确认批量操作");
    }
    let Some(items) = v["items"]
        .as_array()
        .filter(|x| !x.is_empty() && x.len() <= 10000)
    else {
        return err("每批可提交 1 到 10000 项");
    };
    c.execute(
        "INSERT INTO file_jobs(uid,kind,updated,total) VALUES(?,?,?,?)",
        params![uid, kind, now(), items.len() as i64],
    )?;
    let job = c.last_insert_rowid();
    // Item names are read from the authenticated snapshot. Never trust a
    // client-supplied display name or implicitly approve an updated revision.
    let mut add = c.prepare(
        "INSERT INTO file_job_items(job,node,rev,name,parent,parent_rev)
             SELECT ?1,id,rev,name,?2,?3 FROM nodes WHERE uid=?4 AND id=?5 AND rev=?6
             AND CASE WHEN ?7 THEN trash=id ELSE trash IS NULL END",
    )?;
    for item in items {
        let parent = num(item, "parent");
        if matches!(kind, "move" | "copy" | "restore") && item["parent"].as_i64().is_none() {
            return err("请选择保存位置");
        }
        if add.execute(params![
            job,
            parent,
            num(item, "parentRev"),
            uid,
            num(item, "id"),
            num(item, "rev"),
            matches!(kind, "restore" | "purge")
        ])? != 1
        {
            return err("所选项目已变化，请刷新后重新核对。未开始执行");
        }
    }
    BATCH.notify_one();
    Ok(json!({"id":job,"count":items.len()}))
}

fn start_report(c: &Connection, uid: i64, v: &Value) -> Result<Value> {
    let photos = v["photos"] == true;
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
    }
    c.execute(
        "INSERT INTO file_jobs(uid,kind,photos,updated,total) VALUES(?,'similar',?,?,0)",
        params![uid, photos, now()],
    )?;
    let job = c.last_insert_rowid();
    c.execute(
        "INSERT INTO file_job_items(job,node,version)
        SELECT ?,id,current FROM nodes WHERE uid=? AND trash IS NULL AND current IS NOT NULL
        AND (parent=-1 OR (NOT ? AND (lower(name) LIKE '%.png' OR lower(name) LIKE '%.webp'
        OR lower(name) LIKE '%.jpg' OR lower(name) LIKE '%.jpeg' OR lower(name) LIKE '%.gif'
        OR lower(name) LIKE '%.bmp'))) ORDER BY id",
        params![job, uid, photos],
    )?;
    let total = count(c, job)?;
    if total == 0 {
        return err("此范围没有可分析的图片");
    }
    c.execute(
        "UPDATE file_jobs SET total=? WHERE id=?",
        params![total, job],
    )?;
    REPORTS.notify_one();
    Ok(json!({"id":job,"count":total}))
}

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
        [now() - 30 * 86400],
    )?;
    c.execute(
        "DELETE FROM upload_finish WHERE upload IN
        (SELECT id FROM uploads WHERE status IN ('saved','cancelled','expired'))",
        [],
    )?;
    Ok(())
}

pub fn command(c: &Connection, uid: i64, action: &str, v: &Value) -> Result<Value> {
    if action == "jobResumeUpload" {
        // A client that created a manually staged upload may hand it over to
        // the web UI. Do not make an already-failed save eligible a second time.
        let id = num(v, "id");
        if !c.query_row(
            "SELECT EXISTS(SELECT 1 FROM uploads WHERE uid=? AND id=? AND rev=?
              AND auto_save=? AND status='uploading')",
            params![uid, id, num(v, "rev"), v["autoSave"].as_bool()],
            |r| r.get::<_, bool>(0),
        )? {
            return err("上传状态或保存策略已变化，请刷新任务后再继续");
        }
        enqueue_upload(c, id)?;
        return Ok(json!({"id":id}));
    }
    if action == "jobDefer" {
        let Some(items) = v["items"]
            .as_array()
            .filter(|x| !x.is_empty() && x.len() <= 10000)
        else {
            return err("每批可暂存 1 到 10000 项");
        };
        for item in items {
            files::plan(
                c,
                uid,
                "defer",
                &json!({"op":v["op"],"id":item["id"],"rev":item["rev"],
                "parent":v["parent"],"name":item["name"]}),
            )?;
        }
        return Ok(json!({"count":items.len()}));
    }
    if action == "jobBatch" {
        return submit(c, uid, v);
    }
    if action == "jobAnalyze" {
        return start_report(c, uid, v);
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
            let n = c.execute(
                "UPDATE file_job_items SET issue='' WHERE job=? AND issue<>''",
                [id],
            )?;
            if n == 0 {
                return err("没有需要重试的项目");
            }
            c.execute(
                "UPDATE file_jobs SET skipped=max(0,skipped-?) WHERE id=?",
                params![n as i64, id],
            )?;
            "running"
        }
        ("jobRetry" | "jobSkip", "blocked") if !similar => {
            let (seq, node): (i64, i64) = c.query_row(
                "SELECT seq,node FROM file_job_items WHERE job=? ORDER BY seq LIMIT 1",
                [id],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )?;
            if node != num(v, "node") {
                return err("待处理项目已变化，请刷新后核对");
            }
            if action == "jobSkip" {
                c.execute("DELETE FROM file_job_items WHERE seq=?", [seq])?;
                c.execute("UPDATE file_jobs SET skipped=skipped+1 WHERE id=?", [id])?;
            } else {
                if v["confirm"] != true {
                    return err("请核对当前项目后再确认重试");
                }
                let rev = num(v, "nodeRev");
                if !c.query_row(
                    "SELECT EXISTS(SELECT 1 FROM nodes WHERE uid=? AND id=? AND rev=?)",
                    params![uid, node, rev],
                    |r| r.get::<_, bool>(0),
                )? {
                    return err("项目已变化或不存在，请刷新后确认或选择跳过");
                }
                let name = txt(v, "name");
                check_name(name)?;
                c.execute(
                    "UPDATE file_job_items SET rev=?,parent=?,parent_rev=?,name=? WHERE seq=?",
                    params![rev, num(v, "parent"), num(v, "parentRev"), name, seq],
                )?;
            }
            if count(c, id)? == 0 {
                "done"
            } else {
                "running"
            }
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

fn apply_item(c: &Connection, uid: i64, op: &str, v: &Value) -> Result<Value> {
    let result = files::command(c, uid, op, v)?;
    // A copy can change its extension on conflict resolution. Pruning applies
    // to the original reference only when it is renamed, moved or removed.
    if matches!(op, "purge" | "restore" | "move") {
        search::prune(c, uid)?
    }
    record(c, uid, op, v, &result)?;
    Ok(result)
}

fn batch(app: &App) -> Result<bool> {
    let mut c = app.db.lock().unwrap();
    let tx = c.transaction()?;
    let Some((job, uid, op)) = tx
        .query_row(
            "SELECT j.id,j.uid,j.kind FROM file_jobs j JOIN users a ON a.id=j.uid AND a.disabled=0
      WHERE j.state='running' AND j.kind<>'similar' ORDER BY j.id LIMIT 1",
            [],
            |r| {
                Ok((
                    r.get::<_, i64>(0)?,
                    r.get::<_, i64>(1)?,
                    r.get::<_, String>(2)?,
                ))
            },
        )
        .optional()?
    else {
        return Ok(false);
    };
    let item=tx.query_row("SELECT seq,node,rev,name,parent,parent_rev FROM file_job_items WHERE job=? ORDER BY seq LIMIT 1",[job],|r|Ok(json!({
        "seq":r.get::<_,i64>(0)?,"key":format!("batch:{job}:{}",r.get::<_,i64>(0)?),
        "id":r.get::<_,i64>(1)?,"rev":r.get::<_,i64>(2)?,"name":r.get::<_,String>(3)?,
        "parent":r.get::<_,i64>(4)?,"parentRev":r.get::<_,i64>(5)?
    })))?;
    tx.execute_batch("SAVEPOINT item")?;
    match apply_item(&tx, uid, &op, &item) {
        Ok(response) => {
            tx.execute(
                "DELETE FROM file_job_items WHERE seq=?",
                [num(&item, "seq")],
            )?;
            // Propagate only the revision change made by this job to its
            // remaining sibling writes, never someone else's intervening edit.
            if num(&item, "parent") > 0 && matches!(op.as_str(), "move" | "copy" | "restore") {
                tx.execute(
                    "UPDATE file_job_items SET parent_rev=(SELECT rev FROM nodes WHERE id=?1)
                   WHERE job=?2 AND parent=?1 AND parent_rev=?3",
                    params![num(&item, "parent"), job, num(&item, "parentRev")],
                )?;
            }
            tx.execute(
                "UPDATE file_jobs SET done=done+1,lost=lost+?,updated=?,
                state=CASE WHEN done+skipped+1>=total THEN 'done' ELSE 'running' END WHERE id=?",
                params![num(&response, "lostAlbums"), now(), job],
            )?;
        }
        Err(e) => {
            tx.execute_batch("ROLLBACK TO item")?;
            tx.execute(
                "UPDATE file_jobs SET state='blocked',error=?,rev=rev+1,updated=? WHERE id=?",
                params![e.1, now(), job],
            )?;
        }
    }
    tx.execute_batch("RELEASE item")?;
    tx.commit()?;
    if op == "purge" {
        if let Err(e) = upload::gc(&c, &app.root) {
            eprintln!("待清理回收内容 {e:?}")
        }
    }
    Ok(true)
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

fn analyze(app: &App) -> Result<bool> {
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
        let next=c.query_row("SELECT f.seq,v.object FROM file_job_items f
             JOIN nodes n ON n.id=f.node AND n.uid=?2 AND n.current=f.version AND n.trash IS NULL
             JOIN versions v ON v.id=f.version AND v.node=n.id
             WHERE f.job=?1 AND f.signature IS NULL AND f.issue=''
               AND (n.parent=-1 OR NOT (SELECT photos FROM file_jobs WHERE id=?1)) ORDER BY f.seq LIMIT 1",
             params![job,uid],|r|Ok((r.get::<_,i64>(0)?,r.get::<_,String>(1)?))).optional()?;
        let Some((seq, object)) = next else {
            let tx = c.unchecked_transaction()?;
            tx.execute(
                "DELETE FROM file_job_items WHERE job=? AND signature IS NULL AND issue='' ",
                [job],
            )?;
            tx.execute("UPDATE file_jobs SET state='done',skipped=total-done,updated=?,rev=rev+1 WHERE id=?",params![now(),job])?;
            tx.commit()?;
            return Ok(true);
        };
        let existing=c.query_row("SELECT f.signature,f.red,f.green,f.blue FROM versions v
            JOIN file_job_items f ON f.version=v.id WHERE v.object=? AND f.job=? AND f.signature IS NOT NULL LIMIT 1",
            params![object,job],Fingerprint::from_row).optional()?;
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
            "SELECT EXISTS(SELECT 1 FROM file_jobs j JOIN users u ON u.id=j.uid AND u.disabled=0
         JOIN file_job_items f ON f.job=j.id JOIN nodes n ON n.id=f.node AND n.current=f.version
         JOIN versions v ON v.id=f.version AND v.node=n.id
         WHERE j.id=? AND j.uid=? AND j.rev=? AND j.state='running' AND f.seq=? AND v.object=?
         AND n.uid=j.uid AND n.trash IS NULL AND (n.parent=-1 OR NOT j.photos))",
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
        let mut signatures = Vec::new();
        let mut issues = Vec::new();
        if let Some(scope) = view.report {
            let mut query = c.prepare(
                "SELECT f.signature,f.red,f.green,f.blue,f.node,f.version,f.issue,n.name
            FROM file_jobs j JOIN file_job_items f ON f.job=j.id
            JOIN nodes n ON n.uid=j.uid AND n.id=f.node AND n.trash IS NULL AND n.current=f.version
            WHERE j.uid=? AND j.kind='similar' AND j.photos=? AND (NOT j.photos OR n.parent=-1)
             AND j.state IN ('done','stopped','paused') ORDER BY f.seq",
            )?;
            let mut rows = query.query(params![uid, scope == "photos"])?;
            while let Some(r) = rows.next()? {
                let node = r.get::<_, i64>(4)?;
                let version = r.get::<_, i64>(5)?;
                let problem = r.get::<_, String>(6)?;
                if !problem.is_empty() {
                    issues.push(format!("{} · {}", r.get::<_, String>(7)?, problem))
                } else if r.get::<_, Option<i64>>(0)?.is_some() {
                    signatures.push((Fingerprint::from_row(r)?, [node, version]))
                }
            }
        }
        drop(c);
        let mut groups: Vec<(Fingerprint, Vec<[i64; 2]>)> = Vec::new();
        for (sig, item) in signatures {
            if let Some((_, group)) = groups.iter_mut().find(|(s, _)| s.close(&sig)) {
                group.push(item)
            } else {
                groups.push((sig, vec![item]))
            }
        }
        let groups: Vec<_> = groups
            .into_iter()
            .filter_map(|(_, g)| (g.len() > 1).then_some(g))
            .collect();
        Ok(Json(
            json!({"owner":uid,"jobs":jobs,"groups":groups,"issues":issues}),
        ))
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
        lane(app.clone(), &BATCH, batch),
        lane(app.clone(), &TRANSFERS, transfer),
        lane(app, &REPORTS, analyze)
    );
}
