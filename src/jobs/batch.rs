//! A blocked batch keeps its first uncommitted item. Retries replace just that
//! snapshot. Completed items, metadata and their receipts commit together.
use super::BATCH;
use crate::core::{check_name, err, now, num, txt, Result};
use crate::{files, library, upload, App};
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};

fn items(v: &Value) -> Result<&[Value]> {
    match v["items"].as_array() {
        Some(items) if (1..=10_000).contains(&items.len()) => Ok(items),
        _ => err("每批可提交 1 到 10000 项"),
    }
}

pub(super) fn defer(c: &Connection, uid: i64, v: &Value) -> Result<Value> {
    let items = items(v)?;
    for item in items {
        files::plan(
            c,
            uid,
            "defer",
            &json!({"op":v["op"],"id":item["id"],"rev":item["rev"],
            "parent":v["parent"],"name":item["name"]}),
        )?;
    }
    Ok(json!({"count":items.len()}))
}

// A missing parent is not an explicit choice of the root (0). All positive
// destinations need a revision, checked again by files::command at execution.
fn destination(kind: &str, item: &Value) -> Result<(i64, i64)> {
    if !matches!(kind, "move" | "copy" | "restore") {
        return Ok((0, 0));
    }
    let Some(parent) = item["parent"].as_i64() else {
        return err("请选择保存位置");
    };
    let rev = num(item, "parentRev");
    if parent > 0 && rev <= 0 {
        return err("目标文件夹已变化，请重新核对位置");
    }
    Ok((parent, rev))
}

pub(super) fn submit(c: &Connection, uid: i64, v: &Value) -> Result<Value> {
    let kind = txt(v, "kind");
    if !matches!(kind, "move" | "copy" | "trash" | "restore" | "purge") || v["confirm"] != true {
        return err("请确认批量操作");
    }
    let items = items(v)?;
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
             AND CASE WHEN ?7 THEN trash=id ELSE trash IS NULL END
             ON CONFLICT(job,node) DO NOTHING",
    )?;
    for item in items {
        let (parent, parent_rev) = destination(kind, item)?;
        if add.execute(params![
            job,
            parent,
            parent_rev,
            uid,
            num(item, "id"),
            num(item, "rev"),
            matches!(kind, "restore" | "purge")
        ])? != 1
        {
            return err("所选项目重复或已变化，请刷新后重新核对。未开始执行");
        }
    }
    BATCH.notify_one();
    Ok(json!({"id":job,"count":items.len()}))
}

pub(super) fn resolve(
    c: &Connection,
    uid: i64,
    id: i64,
    kind: &str,
    action: &str,
    v: &Value,
) -> Result<&'static str> {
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
        if !c
            .prepare("SELECT 1 FROM file_job_items WHERE job=? LIMIT 1")?
            .exists([id])?
        {
            return Ok("done");
        }
    } else {
        if v["confirm"] != true {
            return err("请核对当前项目后再确认重试");
        }
        let (parent, parent_rev) = destination(kind, v)?;
        let rev = num(v, "nodeRev");
        let name = txt(v, "name");
        check_name(name)?;
        let changed = c.execute(
            "UPDATE file_job_items SET rev=?1,parent=?2,parent_rev=?3,name=?4 WHERE seq=?5
             AND EXISTS(SELECT 1 FROM nodes WHERE uid=?6 AND id=?7 AND rev=?1
                AND CASE WHEN ?8 THEN trash=id ELSE trash IS NULL END)",
            params![
                rev,
                parent,
                parent_rev,
                name,
                seq,
                uid,
                node,
                matches!(kind, "restore" | "purge")
            ],
        )?;
        if changed != 1 {
            return err("项目已变化或不存在，请刷新后确认或选择跳过");
        }
    }
    Ok("running")
}

fn apply_item(
    c: &rusqlite::Transaction<'_>,
    job: i64,
    uid: i64,
    op: &str,
    v: &Value,
) -> Result<Value> {
    let result = if op == "trash" {
        let changes = files::trash(c, uid, v)?;
        let mut advance =
            c.prepare("UPDATE file_job_items SET rev=?1 WHERE job=?2 AND node=?3 AND rev=?1-1")?;
        for (node, rev) in changes {
            advance.execute(params![rev, job, node])?;
        }
        json!({"id":v["id"]})
    } else {
        files::command(c, uid, op, v)?
    };
    library::complete(c, uid, op, v, &result, None)?;
    Ok(result)
}

pub(super) fn step(app: &App) -> Result<bool> {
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
    let (seq, item) = tx.query_row(
        "SELECT seq,node,rev,name,parent,parent_rev FROM file_job_items
         WHERE job=? ORDER BY seq LIMIT 1",
        [job],
        |r| {
            let seq = r.get::<_, i64>(0)?;
            let item = json!({
                "key":format!("batch:{job}:{seq}"),
                "id":r.get::<_,i64>(1)?, "rev":r.get::<_,i64>(2)?, "name":r.get::<_,String>(3)?,
                "parent":r.get::<_,i64>(4)?, "parentRev":r.get::<_,i64>(5)?
            });
            Ok((seq, item))
        },
    )?;
    tx.execute_batch("SAVEPOINT item")?;
    match apply_item(&tx, job, uid, &op, &item) {
        Ok(response) => {
            tx.execute("DELETE FROM file_job_items WHERE seq=?", [seq])?;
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
