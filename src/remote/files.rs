//! Ordinary files, never opaque archives. A receipt belongs to one plan and
//! source path. Absent source paths never cause the deletion of a destination.
use super::{conflict, digest, storage, Context};
use crate::core::{err, now, num, room, token, txt, Error, Result};
use crate::upload;
use rusqlite::{params, Connection, OptionalExtension};
use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};

mod copies;
mod pull;
mod push;

type Tree<T> = BTreeMap<String, T>;

#[derive(Default)]
struct Mark {
    dest: String,
    hash: String, // empty only for a directory
    node: i64,
    version: i64,
}

fn marks(c: &Connection, plan: i64, batch: &str) -> Result<Tree<Mark>> {
    let mut query = c.prepare(
        "SELECT source,dest,hash,node,version FROM remote_marks WHERE plan=? AND batch=?",
    )?;
    let rows = query.query_map(params![plan, batch], |r| {
        Ok((
            r.get(0)?,
            Mark {
                dest: r.get(1)?,
                hash: r.get(2)?,
                node: r.get(3)?,
                version: r.get(4)?,
            },
        ))
    })?;
    Ok(rows.collect::<rusqlite::Result<_>>()?)
}

struct Job<'a> {
    ctx: &'a Context,
    batch: &'a str,
    root: String,
    prior: Tree<Mark>,
    done: i64,
    changed: i64,
}

impl Job<'_> {
    fn copies(&self) -> bool {
        !self.batch.is_empty()
    }
    fn check_members<T>(&self, tree: &Tree<T>) -> Result<()> {
        if self.copies() && self.prior.keys().any(|key| !tree.contains_key(key)) {
            return Err(mismatch(
                &self.root,
                "来源在创建副本期间减少，请停止本次再重新运行",
            ));
        }
        Ok(())
    }
    fn conflict(&self) -> &str {
        if self.copies() {
            "stop"
        } else {
            txt(&self.ctx.plan, "conflict")
        }
    }
    fn remember(&self, c: &Connection, rel: &str, mark: &Mark) -> Result<()> {
        c.execute(
            "INSERT OR REPLACE INTO remote_marks(plan,batch,source,dest,hash,node,version)
            VALUES(?,?,?,?,?,?,?)",
            params![
                self.ctx.id,
                self.batch,
                rel,
                mark.dest,
                mark.hash,
                mark.node,
                mark.version
            ],
        )?;
        Ok(())
    }
    fn step(&mut self, total: usize, changed: bool, path: &str) -> Result<()> {
        self.done += 1;
        self.changed += i64::from(changed);
        self.ctx.progress(self.done, total as i64, path)
    }
}

fn join(parent: &str, name: &str) -> String {
    if name.is_empty() {
        parent.to_string()
    } else if parent.is_empty() {
        name.to_string()
    } else {
        format!("{parent}/{name}")
    }
}
fn split(path: &str) -> (&str, &str) {
    path.rsplit_once('/').unwrap_or(("", path))
}
fn suffix(name: &str, extra: &str, dir: bool) -> String {
    if !dir {
        if let Some((base, ext)) = name.rsplit_once('.').filter(|(base, _)| !base.is_empty()) {
            return format!("{base} ({extra}).{ext}");
        }
    }
    format!("{name} ({extra})")
}

fn mismatch(path: &str, why: &str) -> Error {
    conflict(&format!("{path} · {why}"))
}

#[derive(Clone, Debug, PartialEq)]
struct External {
    dir: bool,
    size: u64,
    stamp: String,
}
impl From<storage::Entry> for External {
    fn from(e: storage::Entry) -> Self {
        Self {
            dir: e.dir,
            size: e.size,
            stamp: e.stamp,
        }
    }
}

// Complete a bounded, read-only traversal before making any destination changes.
fn scan(ctx: &Context, root: &str) -> Result<Tree<External>> {
    storage::safe(root)?;
    let mut nodes = Tree::new();
    let mut queue = vec![(
        String::new(),
        External::from(
            ctx.store
                .stat(root)?
                .ok_or_else(|| mismatch(root, "位置不存在，请检查来源和连接"))?,
        ),
    )];
    while let Some((rel, entry)) = queue.pop() {
        ctx.check()?;
        let path = join(root, &rel);
        if rel.matches('/').count() >= 128 || nodes.contains_key(&rel) {
            return Err(mismatch(&path, "目录过深或包含重复路径"));
        }
        if entry.dir {
            for child in ctx.store.list(&path)? {
                crate::export::component(&child.name)?;
                let key = join(&rel, &child.name);
                storage::safe(&join(root, &key))?;
                queue.push((key, External::from(child)));
            }
        }
        nodes.insert(rel, entry);
    }
    Ok(nodes)
}

// Even a backend with second-resolution timestamps can change a file to
// another of the same length. Compare the actual bytes, not the timestamp.
struct Scratch(PathBuf);
impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.0);
    }
}
fn read(ctx: &Context, path: &str, expected: &External) -> Result<(Scratch, String)> {
    ctx.check()?;
    room(&ctx.work, expected.size)?;
    let tmp = Scratch(ctx.work.join(token()));
    ctx.store.get(path, &tmp.0)?;
    let meta = tmp.0.symlink_metadata()?;
    if !meta.is_file()
        || meta.len() != expected.size
        || ctx.store.stat(path)?.map(External::from).as_ref() != Some(expected)
    {
        return Err(mismatch(path, "文件传输过程中发生了变化，请重新运行"));
    }
    let hash = digest(&tmp.0)?;
    ctx.check()?;
    Ok((tmp, hash))
}

pub(super) fn detach(c: &Connection) -> Result<()> {
    c.execute_batch("DELETE FROM uploads WHERE id IN (SELECT upload FROM remote_incoming);
        DELETE FROM remote_incoming; DELETE FROM remote_puts; DELETE FROM remote_marks; DELETE FROM remote_copies;")?;
    Ok(())
}

fn release(c: &Connection, root: &Path, id: i64) -> Result<()> {
    if c.execute(
        "DELETE FROM uploads WHERE id IN(SELECT upload FROM remote_incoming WHERE plan=?)",
        [id],
    )? > 0
    {
        upload::gc(c, root)?;
    }
    Ok(())
}
pub(super) fn cancel(c: &Connection, root: &Path, id: i64) -> Result<()> {
    release(c, root, id)?;
    c.execute("DELETE FROM remote_puts WHERE plan=?", [id])?;
    c.execute(
        "DELETE FROM remote_marks WHERE plan=? AND batch IN
        (SELECT run FROM remote_copies WHERE plan=? AND complete=0)",
        params![id, id],
    )?;
    c.execute(
        "DELETE FROM remote_copies WHERE plan=? AND complete=0",
        [id],
    )?;
    Ok(())
}

pub(super) fn run(ctx: &Context) -> Result<String> {
    ctx.check()?;
    let from_local = txt(&ctx.plan, "kind") == "push";
    let path = txt(&ctx.plan, "path");
    storage::safe(path)?;
    let dest = if from_local { path } else { split(path).1 };
    let copies = txt(&ctx.plan, "policy") == "copies";
    let batch = if copies { ctx.run.as_str() } else { "" };
    let prior = {
        let c = ctx.app.db.lock().unwrap();
        ctx.ensure(&c)?;
        release(&c, &ctx.app.root, ctx.id)?;
        marks(&c, ctx.id, batch)?
    };
    let mut job = Job {
        ctx,
        batch,
        root: dest.to_owned(),
        prior,
        done: 0,
        changed: 0,
    };
    let result = if from_local {
        push::send(&mut job)
    } else {
        pull::receive(&mut job)
    };
    if !from_local {
        release(&ctx.app.db.lock().unwrap(), &ctx.app.root, ctx.id)?;
    }
    result?;
    let mut message = format!("已核对 {} 项，新增或更新 {} 项", job.done, job.changed);
    if copies {
        message += &copies::rotate(ctx, from_local, num(&ctx.plan, "keep"))?;
    }
    Ok(message)
}
