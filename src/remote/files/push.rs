//! Export readable originals. Only the previous receipt (or an explicit
//! conflict choice) grants permission to overwrite an existing target.
use super::*;

#[derive(Default, PartialEq)]
struct Original {
    dir: bool,
    id: i64,
    rev: i64,
    key: String,
    hash: String,
    size: i64,
}
fn source(c: &Connection, ctx: &Context) -> Result<Tree<Original>> {
    let node = num(&ctx.plan, "node");
    let mut tree = Tree::new();
    if node == 0 {
        tree.insert(
            String::new(),
            Original {
                dir: true,
                ..Default::default()
            },
        );
    }
    let mut q = c.prepare(
        "WITH RECURSIVE tree(id,rel,depth) AS (
           SELECT id,CASE WHEN ?2=0 THEN name ELSE '' END,0 FROM nodes
           WHERE uid=?1 AND trash IS NULL AND parent>=0
           AND ((?2=0 AND parent=0) OR (?2<>0 AND id=?2))
           UNION ALL
           SELECT n.id,CASE WHEN t.rel='' THEN n.name ELSE t.rel||'/'||n.name END,t.depth+1
           FROM tree t JOIN nodes n ON n.parent=t.id
           WHERE n.uid=?1 AND n.trash IS NULL AND t.depth<129
         )
         SELECT t.rel,n.folder,n.id,n.rev,v.object,o.hash,v.size
         FROM tree t JOIN nodes n ON t.id=n.id
         LEFT JOIN versions v ON n.current=v.id AND v.node=n.id
         LEFT JOIN objects o ON o.id=v.object AND o.size=v.size",
    )?;
    let mut rows = q.query(params![ctx.uid, node])?;
    while let Some(row) = rows.next()? {
        let rel: String = row.get(0)?;
        if !rel.is_empty() {
            storage::safe(&rel)?;
            if rel.matches('/').count() >= 128 {
                return Err(mismatch(&rel, "超过 128 层目录"));
            }
        }
        let mut entry = Original {
            dir: row.get(1)?,
            id: row.get(2)?,
            rev: row.get(3)?,
            ..Default::default()
        };
        if !entry.dir {
            entry.key = row.get(4)?;
            entry.hash = row.get(5)?;
            entry.size = row.get(6)?;
        }
        tree.insert(rel, entry);
    }
    if tree.get("").map(|e| e.dir) != ctx.plan["folder"].as_bool() {
        return Err(conflict(
            "来源已移除、移入回收站或类型发生了变化，外部原件保留",
        ));
    }
    Ok(tree)
}

enum Action {
    Skip,
    Create,
    Replace(External),
}

fn match_target(job: &Job, rel: &str, target: &str, item: &Original) -> Result<(String, Action)> {
    let ctx = job.ctx;
    let old = job
        .prior
        .get(rel)
        .filter(|m| split(&m.dest).0 == split(target).0);
    if job.copies() && old.is_some_and(|m| m.hash != item.hash) {
        return Err(mismatch(
            target,
            "创建副本时来源已变化，请停止本次并重新运行",
        ));
    }
    let allow = job.conflict();
    // A lost acknowledgement must not create yet another alternate name.
    let pending = ctx
        .app
        .db
        .lock()
        .unwrap()
        .query_row(
            "SELECT dest FROM remote_puts WHERE plan=? AND source=? AND hash=?",
            params![ctx.id, rel, item.hash],
            |r| r.get::<_, String>(0),
        )
        .optional()?
        .filter(|p| split(p).0 == split(target).0);
    let path = pending
        .as_deref()
        .unwrap_or_else(|| old.map_or(target, |m| m.dest.as_str()));
    let Some(entry) = ctx.store.stat(path)?.map(External::from) else {
        return Ok((path.into(), Action::Create));
    };
    if entry.dir
        && item.dir
        && (allow == "overwrite"
            || pending.is_some()
            || old.is_some_and(|m| m.dest == path && m.hash.is_empty()))
    {
        return Ok((path.into(), Action::Skip));
    }
    if !entry.dir && !item.dir {
        let (_, current) = read(ctx, path, &entry)?;
        let managed = old.is_some_and(|m| m.hash == current && m.dest == path);
        if current == item.hash {
            if managed || pending.is_some() || allow == "overwrite" {
                return Ok((path.into(), Action::Skip));
            }
        } else if !job.copies() && (managed || allow == "overwrite") {
            return Ok((path.into(), Action::Replace(entry)));
        }
    }
    if allow == "rename" {
        let (parent, name) = split(target);
        for i in 2..=10000 {
            ctx.check()?;
            let alias = join(parent, &suffix(name, &i.to_string(), item.dir));
            storage::safe(&alias)?;
            if ctx.store.stat(&alias)?.is_none() {
                return Ok((alias, Action::Create));
            }
        }
    }
    Err(mismatch(
        path,
        "目标已存在或被修改，请另存、调整冲突策略或移开同名项目",
    ))
}

fn publish(ctx: &Context, rel: &str, item: &Original, path: &str, action: Action) -> Result<bool> {
    ctx.check()?;
    let expected = match action {
        Action::Skip => return Ok(false),
        Action::Replace(entry) => Some(entry),
        Action::Create => None,
    };
    let input = if item.dir {
        None
    } else {
        let source = upload::object_path(&ctx.app.root, &item.key)?;
        let meta = source.symlink_metadata()?;
        if !meta.is_file() || meta.len() != item.size as u64 || digest(&source)? != item.hash {
            return Err(mismatch(path, "网盘原件已变化或校验不符，请执行存储检查"));
        }
        Some(source)
    };
    if ctx.store.stat(path)?.map(External::from) != expected {
        return Err(mismatch(path, "传输前目标已变化，请重新核对"));
    }
    {
        let c = ctx.app.db.lock().unwrap();
        ctx.ensure(&c)?;
        if item.id != 0
            && !c
                .prepare("SELECT 1 FROM nodes WHERE uid=? AND id=? AND rev=? AND trash IS NULL")?
                .exists(params![ctx.uid, item.id, item.rev])?
        {
            return Err(mismatch(path, "来源已变更，请重试"));
        }
        c.execute(
            "INSERT OR REPLACE INTO remote_puts VALUES(?,?,?,?)",
            params![ctx.id, rel, path, item.hash],
        )?;
    }
    let Some(source) = input else {
        ctx.store.mkdir(path)?;
        return Ok(true);
    };
    ctx.store.put(path, &source, expected.is_some())?;
    let published = ctx
        .store
        .stat(path)?
        .ok_or_else(|| mismatch(path, "目标未发布，请核对后重试"))?;
    if published.dir
        || published.size != item.size as u64
        || read(ctx, path, &published.into())?.1 != item.hash
    {
        return Err(mismatch(
            path,
            "外部副本回读不一致，请核对目标后重试，网盘原件未改变",
        ));
    }
    Ok(true)
}

pub(super) fn send(job: &mut Job) -> Result<()> {
    let ctx = job.ctx;
    let tree = source(&ctx.app.db.lock().unwrap(), ctx)?;
    if !copies::begin(
        job,
        true,
        tree.values().any(|entry| !entry.dir),
        |previous| {
            Ok(tree.len() == previous.len()
                && tree
                    .iter()
                    .all(|(rel, n)| previous.get(rel).is_some_and(|old| old.hash == n.hash)))
        },
    )? {
        return Ok(());
    }
    job.check_members(&tree)?;
    let mut dirs: Tree<String> = Tree::new();
    let mut used = std::collections::BTreeSet::new();
    ctx.progress(0, tree.len() as i64, "正在比对外部文件")?;
    for (rel, item) in &tree {
        ctx.check()?;
        let dest = if rel.is_empty() {
            job.root.clone()
        } else {
            let (parent, name) = split(rel);
            join(
                dirs.get(parent)
                    .ok_or_else(|| mismatch(rel, "缺少父目录"))?,
                name,
            )
        };
        storage::safe(&dest)?;
        let (target, action) = match_target(job, rel, &dest, item)?;
        if !used.insert(target.to_lowercase()) {
            return Err(mismatch(
                &target,
                "多个来源对应同一目标，请检查文件名及大小写",
            ));
        }
        let write = publish(ctx, rel, item, &target, action)?;
        if item.dir {
            dirs.insert(rel.clone(), target.clone());
        }
        {
            let c = ctx.app.db.lock().unwrap();
            ctx.ensure(&c)?;
            let tx = c.unchecked_transaction()?;
            job.remember(
                &tx,
                rel,
                &Mark {
                    dest: target.clone(),
                    hash: item.hash.clone(),
                    ..Default::default()
                },
            )?;
            tx.execute(
                "DELETE FROM remote_puts WHERE plan=? AND source=?",
                params![ctx.id, rel],
            )?;
            tx.commit()?;
        }
        job.step(tree.len(), write, &target)?;
    }
    if job.copies() {
        let receipts = marks(&ctx.app.db.lock().unwrap(), ctx.id, job.batch)?;
        if copies::verified_external(ctx, &job.root, &receipts)?.is_none() {
            return Err(mismatch(&job.root, "副本内容已变化，未轮换旧副本"));
        }
    }
    let c = ctx.app.db.lock().unwrap();
    ctx.ensure(&c)?;
    if source(&c, ctx)? != tree {
        return Err(conflict("运行期间网盘来源已变化，请重新核对后重试"));
    }
    c.execute("DELETE FROM remote_puts WHERE plan=?", [ctx.id])?;
    copies::finish(&c, job, 0, 0)
}
