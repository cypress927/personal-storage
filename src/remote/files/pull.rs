//! Import to ordinary user-owned files. Reserving quota, receiving bytes and
//! publishing a version are separate operations. The mapping and that new
//! version commit in one transaction, so retries never create a second version.
use super::*;
use crate::{files, library, settings};
use serde_json::json;

#[derive(Clone, PartialEq)]
struct Target {
    id: i64,
    rev: i64,
    version: i64,
    dir: bool,
    hash: String,
    size: i64,
}

fn lookup(c: &Connection, uid: i64, parent: i64, name: &str) -> Result<Option<Target>> {
    Ok(c.query_row(
        "SELECT n.id,n.rev,coalesce(n.current,0),n.folder,coalesce(o.hash,''),coalesce(v.size,0)
         FROM nodes n LEFT JOIN versions v ON v.id=n.current AND v.node=n.id LEFT JOIN objects o ON o.id=v.object
         WHERE n.uid=? AND n.parent=? AND n.name=? AND n.trash IS NULL",params![uid,parent,name],
        |r|Ok(Target{id:r.get(0)?,rev:r.get(1)?,version:r.get(2)?,dir:r.get(3)?,hash:r.get(4)?,size:r.get(5)?})
    ).optional()?)
}
fn parent_rev(c: &Connection, uid: i64, id: i64) -> Result<i64> {
    if id == 0 {
        return Ok(0);
    }
    c.query_row(
        "SELECT rev FROM nodes WHERE uid=? AND id=? AND folder=1 AND trash IS NULL",
        params![uid, id],
        |r| r.get(0),
    )
    .optional()?
    .ok_or_else(|| conflict("目标文件夹已移除，请重新选择目标"))
}

struct Location {
    parent: i64,
    rev: i64,
    name: String,
    target: Option<Target>,
}

impl Location {
    fn select(c: &Connection, job: &Job, rel: &str, parent: i64, dir: bool) -> Result<Self> {
        let uid = job.ctx.uid;
        let rev = parent_rev(c, uid, parent)?;
        let leaf = if rel.is_empty() {
            job.root.as_str()
        } else {
            split(rel).1
        };
        let old = job.prior.get(rel);
        let name = old.map_or(leaf, |m| m.dest.as_str());
        let row = lookup(c, uid, parent, name)?;
        let owned = row
            .as_ref()
            .is_some_and(|n| old.is_some_and(|m| m.node == n.id && m.version == n.version));
        let collision = row
            .as_ref()
            .is_some_and(|n| n.dir != dir || (!owned && job.conflict() != "overwrite"));
        let mut location = Self {
            parent,
            rev,
            name: name.to_owned(),
            target: row,
        };
        if collision {
            if job.conflict() != "rename" {
                return Err(mismatch(
                    name,
                    "目标同名或已被修改，请移开同名项目或选择其他冲突策略",
                ));
            }
            location.rename(c, uid, leaf, dir)?;
        }
        Ok(location)
    }

    fn rename(&mut self, c: &Connection, uid: i64, leaf: &str, dir: bool) -> Result<()> {
        for i in 2..=10000 {
            let alias = suffix(leaf, &i.to_string(), dir);
            crate::core::check_name(&alias)?;
            if lookup(c, uid, self.parent, &alias)?.is_none() {
                self.name = alias;
                self.target = None;
                return Ok(());
            }
        }
        Err(mismatch(leaf, "无法生成可用名称，请先处理同名项目"))
    }

    fn check(&self, c: &Connection, ctx: &Context) -> Result<()> {
        ctx.ensure(c)?;
        if parent_rev(c, ctx.uid, self.parent)? != self.rev
            || lookup(c, ctx.uid, self.parent, &self.name)? != self.target
        {
            return Err(mismatch(
                &self.name,
                "传输期间目标或父目录已变化，未覆盖本地文件",
            ));
        }
        Ok(())
    }

    fn reserve(&self, ctx: &Context, size: u64) -> Result<i64> {
        let c = ctx.app.db.lock().unwrap();
        self.check(&c, ctx)?;
        let tx = c.unchecked_transaction()?;
        let mut request = json!({"name":self.name,"parent":self.parent,"size":size});
        if let Some(ref old) = self.target {
            if !settings::read(&tx)?.history {
                return Err(mismatch(
                    &self.name,
                    "新增历史版本已关闭，请先开启或选择另存，旧版本保留",
                ));
            }
            request["target"] = json!(old.id);
            request["target_rev"] = json!(old.rev);
        }
        let task = upload::command(&tx, &ctx.app.root, ctx.uid, "createUpload", &request)?;
        if task["status"] != "uploading" {
            return Err(mismatch(&self.name, txt(&task, "error")));
        }
        let id = num(&task, "id");
        tx.execute(
            "INSERT INTO remote_incoming(plan,upload) VALUES(?,?)",
            params![ctx.id, id],
        )?;
        tx.commit()?;
        Ok(id)
    }

    fn commit(&self, job: &Job, rel: &str, id: Option<i64>) -> Result<i64> {
        let ctx = job.ctx;
        let c = ctx.app.db.lock().unwrap();
        self.check(&c, ctx)?;
        let tx = c.unchecked_transaction()?;
        if job.copies() {
            copies::check_local_progress(&tx, job)?;
        }
        if let Some(upload) = id {
            let rev: i64 = tx.query_row(
                "SELECT rev FROM uploads WHERE uid=? AND id=? AND status='ready'",
                params![ctx.uid, upload],
                |r| r.get(0),
            )?;
            if tx.execute(
                "DELETE FROM remote_incoming WHERE plan=? AND upload=?",
                params![ctx.id, upload],
            )? != 1
            {
                return err("备份预留已失效，请重试");
            }
            let v = json!({"id":upload,"rev":rev,"key":format!("remote:save:{upload}")});
            let result = upload::command(&tx, &ctx.app.root, ctx.uid, "saveUpload", &v)
                .map_err(|e| mismatch(&self.name, &e.1))?;
            library::complete(&tx, ctx.uid, "saveUpload", &v, &result, None)?;
            // The durable receipt belongs to this plan, not the browser queue.
            tx.execute("DELETE FROM uploads WHERE id=?", [upload])?;
        } else if self.target.is_none() {
            files::command(
                &tx,
                ctx.uid,
                "mkdir",
                &json!({"name":self.name,"parent":self.parent,"parentRev":self.rev}),
            )?;
        }
        let result = lookup(&tx, ctx.uid, self.parent, &self.name)?
            .ok_or_else(|| conflict("目标已不存在"))?;
        job.remember(
            &tx,
            rel,
            &Mark {
                dest: self.name.clone(),
                hash: result.hash,
                node: result.id,
                version: result.version,
            },
        )?;
        if job.copies() {
            let root = lookup(&tx, ctx.uid, num(&ctx.plan, "node"), &job.root)?
                .ok_or_else(|| mismatch(&job.root, "目标已变化"))?;
            tx.execute(
                "UPDATE remote_copies SET node=?,rev=? WHERE plan=? AND run=?",
                params![root.id, root.rev, ctx.id, job.batch],
            )?;
        }
        tx.commit()?;
        Ok(result.id)
    }
}

fn import(job: &Job, rel: &str, mut loc: Location, entry: &External, path: &str) -> Result<bool> {
    let ctx = job.ctx;
    // A comparison doesn't create a logical reference. It must work even
    // when the last successful import has used the entire account quota.
    let mut compared = None;
    if let Some(previous) = loc.target.as_ref().filter(|n| n.size as u64 == entry.size) {
        let (input, hash) = read(ctx, path, entry)?;
        if hash == previous.hash {
            loc.commit(job, rel, None)?;
            return Ok(false);
        }
        compared = Some((input, hash));
    }
    if loc.target.is_some() {
        if job.copies() {
            return Err(mismatch(path, "副本传输期间来源已改变，请停止本次再重试"));
        }
        if job.conflict() == "rename" {
            let c = ctx.app.db.lock().unwrap();
            loc.check(&c, ctx)?;
            if !settings::read(&c)?.history {
                loc.rename(&c, ctx.uid, split(path).1, false)?;
            }
        }
    }
    let upload = loc.reserve(ctx, entry.size)?;
    let (input, hash) = match compared {
        Some(content) => content,
        None => read(ctx, path, entry)?,
    };
    upload::import_local(&ctx.app.db, &ctx.app.root, ctx.uid, upload, &input.0, &hash)?;
    loc.commit(job, rel, Some(upload))?;
    Ok(true)
}

pub(super) fn receive(job: &mut Job) -> Result<()> {
    let ctx = job.ctx;
    let source = txt(&ctx.plan, "path");
    let tree = scan(ctx, source)?;
    if tree[""].dir != (ctx.plan["folder"] == true) {
        return Err(mismatch(source, "来源类型已变化"));
    }
    if !copies::begin(
        job,
        false,
        tree.values().any(|entry| !entry.dir),
        |previous| {
            if tree.len() != previous.len() {
                return Ok(false);
            }
            for (rel, entry) in &tree {
                let Some(mark) = previous.get(rel) else {
                    return Ok(false);
                };
                if entry.dir != mark.hash.is_empty()
                    || (!entry.dir && read(ctx, &join(source, rel), entry)?.1 != mark.hash)
                {
                    return Ok(false);
                }
            }
            Ok(true)
        },
    )? {
        return Ok(());
    }
    job.check_members(&tree)?;
    let mut dirs = Tree::new();
    let parent = num(&ctx.plan, "node");
    ctx.progress(0, tree.len() as i64, "正在核对来源")?;
    for (rel, entry) in &tree {
        ctx.check()?;
        let path = join(source, rel);
        let folder = if rel.is_empty() {
            parent
        } else {
            *dirs
                .get(split(rel).0)
                .ok_or_else(|| mismatch(rel, "缺少父目录"))?
        };
        let loc = Location::select(&ctx.app.db.lock().unwrap(), job, rel, folder, entry.dir)?;
        let changed = if entry.dir {
            dirs.insert(rel.clone(), loc.commit(job, rel, None)?);
            loc.target.is_none()
        } else {
            import(job, rel, loc, entry, &path)?
        };
        job.step(tree.len(), changed, &path)?;
    }
    if scan(ctx, source)? != tree {
        return Err(mismatch(
            source,
            "读取时来源目录已变化，已完成的文件保留，请重试",
        ));
    }
    if job.copies() {
        let c = ctx.app.db.lock().unwrap();
        ctx.ensure(&c)?;
        copies::check_local_progress(&c, job)?;
        let root = lookup(&c, ctx.uid, parent, &job.root)?
            .ok_or_else(|| mismatch(&job.root, "目标已改变"))?;
        copies::finish(&c, job, root.id, root.rev)?;
    }
    Ok(())
}
