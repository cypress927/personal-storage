use super::*;
use std::time::Duration;

// Never derive filesystem paths from a backup's display name or user input.
fn work(root: &Path, run: &str) -> Result<PathBuf> {
    if run.len() != 64 || !run.bytes().all(|b| b.is_ascii_hexdigit()) {
        return err("任务标识无效");
    }
    Ok(root.join("remote-work").join(format!("run-{run}")))
}
fn clear_work(path: &Path) -> Result<()> {
    if path.try_exists()? {
        if !fs::symlink_metadata(path)?.is_dir() {
            return err("备份工作目录异常");
        }
        fs::remove_dir_all(path)?;
    }
    Ok(())
}
pub fn recover(app: &App) -> Result<()> {
    let path = app.root.join("remote-work");
    if path.is_symlink() {
        return err("备份工作目录不可为链接");
    }
    fs::create_dir_all(&path)?;
    let c = app.db.lock().unwrap();
    // Rebuild scratch files on retries, keeping completed publications and
    // mappings in the durable ledger. Release quota before trying to reconnect.
    c.execute(
        "DELETE FROM uploads WHERE id IN (SELECT upload FROM remote_incoming)",
        [],
    )?;
    c.execute("UPDATE remote_plans SET status='queued',message='上次运行中断，正在接续' WHERE status='running'",[])?;
    for e in fs::read_dir(path)? {
        let e = e?;
        if let Some(read) = e.file_name().to_str().and_then(|s| s.strip_prefix("read-")) {
            if work(&app.root, read).is_ok() && e.file_type()?.is_file() {
                fs::remove_file(e.path())?;
            }
        }
        if let Some(run) = e.file_name().to_str().and_then(|s| s.strip_prefix("run-")) {
            if let Ok(p) = work(&app.root, run) {
                clear_work(&p)?
            }
        }
    }
    Ok(())
}
pub async fn serve(app: App) {
    let mut stop = app.stop.subscribe();
    while !*stop.borrow() {
        let delay = match crate::blocking(app.clone(), step).await {
            Ok(true) => Duration::from_millis(40),
            Ok(false) => Duration::from_millis(800),
            Err(e) => {
                eprintln!("外部备份调度异常 {}", e.1);
                Duration::from_secs(3)
            }
        };
        tokio::select! {_=stop.changed()=>return,_=tokio::time::sleep(delay)=>{}}
    }
}

// Observe committed names and version identities, not upload progress,
// previews, favourites, or background indexing. Debounce per plan.
fn fingerprint(c: &Connection, uid: i64, root: i64) -> Result<String> {
    let mut digest = Sha256::new();
    let mut stmt = c.prepare(
        "WITH RECURSIVE tree(id) AS (
 SELECT id FROM nodes WHERE uid=?1 AND trash IS NULL AND parent>=0 AND
 ((?2=0 AND parent=0) OR id=?2)
 UNION ALL SELECT n.id FROM nodes n JOIN tree t ON n.parent=t.id WHERE n.trash IS NULL AND n.uid=?1)
 SELECT id,parent,name,coalesce(current,0) FROM nodes JOIN tree USING(id) ORDER BY id",
    )?;
    let mut rows = stmt.query(params![uid, root])?;
    while let Some(r) = rows.next()? {
        for i in [0, 1, 3] {
            digest.update(r.get::<_, i64>(i)?.to_le_bytes())
        }
        digest.update(r.get::<_, String>(2)?.as_bytes());
        digest.update([0]);
    }
    Ok(hex::encode(digest.finalize()))
}
fn schedule(c: &Connection) -> Result<()> {
    let mut query=c.prepare("SELECT id,uid,config,observed,next FROM remote_plans WHERE dirty=1 AND mode='on' AND status IN ('idle','done','stopped','failed') AND json_extract(config,'$.trigger')='change'")?;
    let mut rows = query.query([])?;
    let stamp = now();
    while let Some(r) = rows.next()? {
        let id = r.get::<_, i64>(0)?;
        let p = decode(r.get(2)?)?;
        let actual = fingerprint(c, r.get(1)?, num(&p, "node"))?;
        // Persist the dirty bit and its debounce deadline together. A crash
        // between two writes must not consume the only notification.
        let deadline = if actual != r.get::<_, String>(3)? {
            stamp + num(&p, "minutes")
        } else {
            r.get(4)?
        };
        c.execute(
            "UPDATE remote_plans SET dirty=0,observed=?,next=? WHERE id=?",
            params![actual, deadline, id],
        )?;
    }
    c.execute("UPDATE remote_plans SET status='queued',message='等待执行',next=0 WHERE mode='on' AND next>0 AND next<=? AND status IN ('idle','done','stopped','failed','retry')",[stamp])?;
    Ok(())
}

struct Lease {
    id: i64,
    uid: i64,
    store: i64,
    plan: Value,
    run: String,
    namespace: String,
}
fn start(c: &Connection) -> Result<Option<Lease>> {
    schedule(c)?;
    let mut q=c.prepare("SELECT id,uid,store,config,run,namespace FROM remote_plans WHERE status='queued' AND mode='on' ORDER BY last_run,id LIMIT 1")?;
    let mut rows = q.query([])?;
    let Some(r) = rows.next()? else {
        return Ok(None);
    };
    let mut job = Lease {
        id: r.get(0)?,
        uid: r.get(1)?,
        store: r.get(2)?,
        plan: decode(r.get(3)?)?,
        run: r.get(4)?,
        namespace: r.get(5)?,
    };
    if job.run.is_empty() {
        job.run = token()
    }
    let seen = if job.plan["trigger"] == "change" {
        fingerprint(c, job.uid, num(&job.plan, "node"))?
    } else {
        String::new()
    };
    c.execute("UPDATE remote_plans SET status='running',last_run=?,next=0,done=0,total=0,run=?,dirty=0,observed=?,message='正在连接存储位置' WHERE id=?",
 params![now(),job.run,seen,job.id])?;
    Ok(Some(job))
}

fn history(c: &Connection, id: i64, name: &str, status: &str, message: &str) -> Result<()> {
    c.execute(
        "INSERT INTO remote_history(plan,name,status,message,created) VALUES(?,?,?,?,?)",
        params![id, name, status, message, now()],
    )?;
    c.execute("DELETE FROM remote_history WHERE id NOT IN (SELECT id FROM remote_history ORDER BY id DESC LIMIT 100)",[])?;
    Ok(())
}
fn stop_one(c: &Connection, root: &Path) -> Result<bool> {
    let Some((id, mode, raw, run)) = c
        .query_row(
            "SELECT id,mode,config,run FROM remote_plans WHERE status='stopping' LIMIT 1",
            [],
            |r| {
                Ok((
                    r.get(0)?,
                    r.get::<_, String>(1)?,
                    r.get(2)?,
                    r.get::<_, String>(3)?,
                ))
            },
        )
        .optional()?
    else {
        return Ok(false);
    };
    let p = decode(raw)?;
    let tx = c.unchecked_transaction()?;
    let (state, message) = if mode == "paused" {
        ("paused", "已暂停，继续时重新核对来源")
    } else {
        files::cancel(&tx, root, id)?;
        if !run.is_empty() {
            clear_work(&work(root, &run)?)?
        }
        tx.execute("UPDATE remote_plans SET run='',attempt=0 WHERE id=?", [id])?;
        ("stopped", "本次已停止，已发布的内容保留")
    };
    tx.execute(
        "UPDATE remote_plans SET status=?,message=?,next=? WHERE id=?",
        params![state, message, control::next(&p, &mode), id],
    )?;
    history(&tx, id, txt(&p, "name"), state, message)?;
    tx.commit()?;
    Ok(true)
}
fn finish(c: &Connection, job: &Lease, out: Result<String>) -> Result<()> {
    let tx = c.unchecked_transaction()?;
    let (attempt, status) = tx.query_row(
        "SELECT attempt,status FROM remote_plans WHERE id=?",
        [job.id],
        |r| Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?)),
    )?;
    if status != "running" {
        return Ok(());
    }
    let (state, message, next) = match out {
        Ok(msg) => ("done", msg, control::next(&job.plan, "on")),
        Err(e) if e.0 == StatusCode::PRECONDITION_FAILED => ("blocked", e.1, 0),
        Err(e) if attempt < num(&job.plan, "retries") => {
            ("retry", e.1, now() + 10 * (1i64 << attempt))
        }
        Err(e) => ("failed", e.1, control::next(&job.plan, "on")),
    };
    let message = message.chars().take(1500).collect::<String>();
    tx.execute(
        "UPDATE remote_plans SET status=?1,message=?2,next=?3,
 last_ok=CASE WHEN ?1='done' THEN ?4 ELSE last_ok END,
 run=CASE WHEN ?1='done' THEN '' ELSE run END,
 attempt=CASE WHEN ?1='retry' THEN attempt+1 ELSE 0 END WHERE id=?5",
        params![state, message, next, now(), job.id],
    )?;
    history(&tx, job.id, txt(&job.plan, "name"), state, &message)?;
    tx.commit()?;
    Ok(())
}
fn execute(app: &App, job: &Lease) -> Result<String> {
    let cfg = config(&app.db.lock().unwrap(), job.store, None)?;
    let mut store = open_store(&app.root, &cfg)?;
    let monitor = app.clone();
    let id = job.id;
    let run = job.run.clone();
    store.check_transfer(move || running(&monitor, &monitor.db.lock().unwrap(), id, &run));
    let work = work(&app.root, &job.run)?;
    clear_work(&work)?;
    fs::create_dir(&work)?;
    let ctx = Context {
        app: app.clone(),
        id: job.id,
        uid: job.uid,
        plan: job.plan.clone(),
        store,
        run: job.run.clone(),
        namespace: job.namespace.clone(),
        work,
    };
    ctx.check()?;
    match txt(&job.plan, "kind") {
        "site" => site::push(&ctx),
        "fetch" => site::fetch(&ctx),
        "push" | "pull" => files::run(&ctx),
        _ => err("未知的备份任务类型"),
    }
}
fn step(app: &App) -> Result<bool> {
    let job = {
        let c = app.db.lock().unwrap();
        if stop_one(&c, &app.root)? {
            return Ok(true);
        }
        if *app.stop.borrow() {
            return Ok(false);
        }
        start(&c)?
    };
    let Some(job) = job else { return Ok(false) };
    let outcome = execute(app, &job);
    if let Err(e) = clear_work(&work(&app.root, &job.run)?) {
        eprintln!("备份暂存待清理 {}", e.1)
    }
    if *app.stop.borrow() {
        return Ok(false);
    }
    finish(&app.db.lock().unwrap(), &job, outcome)?;
    Ok(true)
}
