//! Independent copies use a stable destination even after a restart. A plan
//! may rotate only its own verified publications and never an edited copy.
use super::*;
use crate::{files, library};
use serde_json::json;

struct Copy {
    run: String,
    root: String,
    node: i64,
    rev: i64,
}

fn completed(ctx: &Context, offset: i64, limit: i64) -> Result<Vec<Copy>> {
    let c = ctx.app.db.lock().unwrap();
    let mut q = c.prepare(
        "SELECT run,root,node,rev FROM remote_copies WHERE plan=? AND complete=1
            ORDER BY seq DESC LIMIT ? OFFSET ?",
    )?;
    let rows = q.query_map(params![ctx.id, limit, offset], |r| {
        Ok(Copy {
            run: r.get(0)?,
            root: r.get(1)?,
            node: r.get(2)?,
            rev: r.get(3)?,
        })
    })?;
    Ok(rows.collect::<rusqlite::Result<_>>()?)
}

pub(super) fn begin(
    job: &mut Job,
    from_local: bool,
    has_files: bool,
    same: impl FnOnce(&Tree<Mark>) -> Result<bool>,
) -> Result<bool> {
    if !job.copies() {
        return Ok(true);
    }
    let ctx = job.ctx;
    // An offline mount may present as a perfectly readable empty directory.
    // Do not rotate away the last good data in favour of that empty listing.
    if !has_files && num(&ctx.plan,"keep")>0 && ctx.app.db.lock().unwrap().prepare(
        "SELECT 1 FROM remote_copies c JOIN remote_marks m ON m.plan=c.plan AND m.batch=c.run
         WHERE c.plan=? AND c.complete=1 AND m.hash<>''")?.exists([ctx.id])? {
        return Err(conflict("来源目录当前没有文件，已保留历史副本，请先检查来源和挂载状态"));
    }
    let existing = ctx
        .app
        .db
        .lock()
        .unwrap()
        .query_row(
            "SELECT root,complete FROM remote_copies
        WHERE plan=? AND run=?",
            params![ctx.id, ctx.run],
            |r| Ok((r.get(0)?, r.get::<_, bool>(1)?)),
        )
        .optional()?;
    if let Some((root, complete)) = existing {
        job.root = root;
        return Ok(!complete);
    }
    if let Some(last) = completed(ctx, 0, 1)?.pop() {
        let recorded = marks(&ctx.app.db.lock().unwrap(), ctx.id, &last.run)?;
        if same(&recorded)?
            && if from_local {
                verified_external(ctx, &last.root, &recorded)?.is_some()
            } else {
                local_intact(&ctx.app.db.lock().unwrap(), ctx, &last)?
            }
        {
            job.done = recorded.len() as i64;
            ctx.progress(job.done, job.done, "内容未变，已有完整副本")?;
            return Ok(false);
        }
    }
    let c = ctx.app.db.lock().unwrap();
    ctx.ensure(&c)?;
    let stamp: String = c.query_row(
        "SELECT strftime('%Y-%m-%d %H-%M-%S','now','localtime')",
        [],
        |r| r.get(0),
    )?;
    let (parent, name) = split(&job.root);
    let tag = format!("{}-{}", stamp, ctx.run.chars().take(10).collect::<String>());
    let leaf = suffix(name, &tag, ctx.plan["folder"] == true);
    crate::export::component(&leaf)?;
    job.root = join(parent, &leaf);
    c.execute(
        "INSERT INTO remote_copies(plan,run,root) VALUES(?,?,?)",
        params![ctx.id, ctx.run, job.root],
    )?;
    Ok(true)
}

pub(super) fn finish(c: &Connection, job: &Job, node: i64, rev: i64) -> Result<()> {
    if job.copies() {
        c.execute(
            "UPDATE remote_copies SET complete=1,node=?,rev=? WHERE plan=? AND run=?",
            params![node, rev, job.ctx.id, job.batch],
        )?;
    }
    Ok(())
}

fn local_intact(c: &Connection, ctx: &Context, copy: &Copy) -> Result<bool> {
    Ok(c.prepare("SELECT 1 FROM nodes WHERE id=? AND uid=? AND parent=? AND name=? AND rev=? AND trash IS NULL")?
        .exists(params![copy.node,ctx.uid,num(&ctx.plan,"node"),copy.root,copy.rev])?)
}
// A user may add a file between two successful imports. Check the root
// revision saved by our own last transaction before extending the copy.
pub(super) fn check_local_progress(c: &Connection, job: &Job) -> Result<()> {
    let copy = c.query_row(
        "SELECT node,rev FROM remote_copies WHERE plan=? AND run=?",
        params![job.ctx.id, job.batch],
        |r| {
            Ok(Copy {
                node: r.get(0)?,
                rev: r.get(1)?,
                root: job.root.clone(),
                run: job.batch.to_owned(),
            })
        },
    )?;
    if copy.node != 0 && !local_intact(c, job.ctx, &copy)? {
        return Err(mismatch(
            &copy.root,
            "副本已被修改，请停止本次再重试，现有文件保留",
        ));
    }
    Ok(())
}
fn remove_local(ctx: &Context, copy: &Copy) -> Result<bool> {
    let c = ctx.app.db.lock().unwrap();
    ctx.ensure(&c)?;
    let tx = c.unchecked_transaction()?;
    if !local_intact(&tx, ctx, copy)? {
        return Ok(false);
    }
    let protected = tx
        .prepare(
            "WITH RECURSIVE tree(id) AS (
            SELECT ?1 UNION SELECT n.id FROM nodes n JOIN tree ON n.parent=tree.id
                WHERE n.uid=?2 AND n.trash IS NULL)
         SELECT 1 FROM versions v JOIN tree ON v.node=tree.id WHERE
             EXISTS(SELECT 1 FROM version_notes WHERE version=v.id AND keep=1)
          OR EXISTS(SELECT 1 FROM share_versions x JOIN shares s ON s.id=x.share
                WHERE x.version=v.id AND s.expires>?3)",
        )?
        .exists(params![copy.node, ctx.uid, now()])?;
    if protected {
        return Ok(false);
    }
    let v =
        json!({"id":copy.node,"rev":copy.rev,"key":format!("remote:rotate:{}:{}",ctx.id,copy.run)});
    let result = files::command(&tx, ctx.uid, "trash", &v)?;
    library::complete(&tx, ctx.uid, "trash", &v, &result, None)?;
    tx.commit()?;
    Ok(true)
}

// Membership matters as much as file hashes. Never recursively delete a tree
// that could have acquired children since its publication.
pub(super) fn verified_external(
    ctx: &Context,
    root: &str,
    recorded: &Tree<Mark>,
) -> Result<Option<Tree<External>>> {
    if ctx.store.stat(root)?.is_none() {
        return Ok(None);
    }
    let tree = scan(ctx, root)?;
    if tree.len() != recorded.len() {
        return Ok(None);
    }
    for (rel, entry) in &tree {
        let Some(mark) = recorded.get(rel) else {
            return Ok(None);
        };
        let path = join(root, rel);
        if mark.dest != path
            || entry.dir != mark.hash.is_empty()
            || (!entry.dir && read(ctx, &path, entry)?.1 != mark.hash)
        {
            return Ok(None);
        }
    }
    Ok(Some(tree))
}

fn remove_external(ctx: &Context, copy: &Copy) -> Result<bool> {
    let recorded = marks(&ctx.app.db.lock().unwrap(), ctx.id, &copy.run)?;
    let Some(tree) = verified_external(ctx, &copy.root, &recorded)? else {
        return Ok(false);
    };
    for (rel, entry) in tree.iter().rev() {
        ctx.check()?;
        let path = join(&copy.root, rel);
        if entry.dir {
            ctx.store.rmdir(&path)?;
        } else {
            if ctx.store.stat(&path)?.map(External::from).as_ref() != Some(entry) {
                return Ok(false);
            }
            ctx.store.remove(&path)?;
        }
    }
    Ok(true)
}

pub(super) fn rotate(ctx: &Context, from_local: bool, keep: i64) -> Result<String> {
    if keep <= 0 {
        return Ok(String::new());
    }
    let older = completed(ctx, keep, -1)?;
    if older.is_empty() {
        return Ok(String::new());
    }
    // A retry can resume between publishing and rotation. Never infer that a
    // completed receipt still denotes an intact replacement.
    let Some(latest) = completed(ctx, 0, 1)?.pop() else {
        return Err(conflict("找不到新副本，已停止清理旧副本"));
    };
    let intact = if from_local {
        let receipt = marks(&ctx.app.db.lock().unwrap(), ctx.id, &latest.run)?;
        verified_external(ctx, &latest.root, &receipt)?.is_some()
    } else {
        local_intact(&ctx.app.db.lock().unwrap(), ctx, &latest)?
    };
    if !intact {
        return Ok(" · 新副本已变化，未清理旧副本".into());
    }
    let mut preserved = 0;
    let mut removed = 0;
    for copy in older {
        ctx.check()?;
        let deleted = if from_local {
            remove_external(ctx, &copy)?
        } else {
            remove_local(ctx, &copy)?
        };
        if deleted {
            removed += 1
        } else {
            preserved += 1
        }
        // Relinquish control over any modified or detached copy permanently.
        let c = ctx.app.db.lock().unwrap();
        let tx = c.unchecked_transaction()?;
        tx.execute(
            "DELETE FROM remote_marks WHERE plan=? AND batch=?",
            params![ctx.id, copy.run],
        )?;
        tx.execute(
            "DELETE FROM remote_copies WHERE plan=? AND run=?",
            params![ctx.id, copy.run],
        )?;
        tx.commit()?;
    }
    let mut summary = String::new();
    if removed > 0 {
        let verb = if from_local {
            "已移除外部旧副本"
        } else {
            "旧副本已移入回收站，仍占配额"
        };
        summary += &format!(" · {verb} {removed} 份")
    }
    if preserved > 0 {
        summary += &format!(" · {preserved} 份位置、内容或保护状态已变，不再自动清理")
    }
    Ok(summary)
}
