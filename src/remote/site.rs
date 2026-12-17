//! Off-site points reconstruct the exact verified local ZIP. The manifest
//! is the last publication, never a delta requiring an earlier manifest.
use super::*;
use crate::{
    backup,
    core::{room, sync_dir},
};
use serde::{Deserialize, Serialize};
use std::{
    collections::HashSet,
    io::{Read, Write},
};
use storage::Store;

const CHUNK: u64 = 8 * 1024 * 1024;
const LIMIT: u64 = 32 * 1024 * 1024;
const FORMAT: &str = "cloud-drive-point-1";
#[derive(Serialize, Deserialize)]
struct Piece {
    hash: String,
    bytes: u64,
}
#[derive(Serialize, Deserialize)]
struct Point {
    format: String,
    version: String,
    created: i64,
    bytes: u64,
    archive: String,
    owner: String,
    run: String,
    pieces: Vec<Piece>,
}
fn hash_ok(s: &str) -> bool {
    s.len() == 64 && s.bytes().all(|b| b.is_ascii_hexdigit())
}
pub(super) fn point_name(name: &str) -> Result<()> {
    if !name.strip_suffix(".json").is_some_and(hash_ok) {
        return err("请选择有效的整站备份时间点");
    }
    Ok(())
}
fn base(path: &str) -> String {
    format!("{path}/cloud-drive-v1")
}
fn read(store: &Store, path: &str, work: &Path, max: u64) -> Result<Vec<u8>> {
    let temp = work.join(format!("read-{}", token()));
    if !store.stat(path)?.is_some_and(|e| !e.dir && e.size <= max) {
        return err("恢复点内容丢失或长度不符，请核对目录");
    }
    store.get(path, &temp)?;
    let data = (|| -> Result<_> {
        if fs::symlink_metadata(&temp)?.len() > max {
            return err("恢复点内容超出大小限制");
        }
        Ok(fs::read(&temp)?)
    })();
    fs::remove_file(temp)?;
    data
}
fn read_point(store: &Store, dir: &str, name: &str, work: &Path) -> Result<Point> {
    point_name(name)?;
    let data = read(store, &format!("{dir}/points/{name}"), work, LIMIT)?;
    if format!("{}.json", hex::encode(Sha256::digest(&data))) != name {
        return err("恢复点清单摘要不符，请核对外部存储");
    }
    let p: Point = serde_json::from_slice(&data).map_err(|_| conflict("无法识别恢复点清单"))?;
    if p.format != FORMAT
        || !hash_ok(&p.archive)
        || !hash_ok(&p.owner)
        || !hash_ok(&p.run)
        || p.bytes == 0
        || p.pieces
            .iter()
            .any(|x| !hash_ok(&x.hash) || x.bytes == 0 || x.bytes > CHUNK)
        || p.pieces
            .iter()
            .try_fold(0u64, |n, x| n.checked_add(x.bytes))
            != Some(p.bytes)
    {
        return err("恢复点清单缺失或损坏");
    }
    Ok(p)
}
pub(super) fn list(store: &Store, path: &str, root: &Path) -> Result<Vec<Value>> {
    let dir = base(path);
    let work = root.join("remote-work");
    let mut items = Vec::new();
    for entry in store.list(&format!("{dir}/points"))? {
        if entry.dir || point_name(&entry.name).is_err() {
            continue;
        }
        // One damaged point must not hide the earlier working ones.
        match read_point(store, &dir, &entry.name, &work) {
            Ok(p) => items.push(
                json!({"name":entry.name,"version":p.version,"created":p.created,"bytes":p.bytes}),
            ),
            Err(e) => items.push(
                json!({"name":entry.name,"version":"无法核验","created":0,"bytes":0,"error":e.1}),
            ),
        }
    }
    items.sort_by_key(|v| std::cmp::Reverse(num(v, "created")));
    Ok(items)
}
fn write_verified(ctx: &Context, path: &str, data: &[u8]) -> Result<bool> {
    let temp = ctx.work.join("piece");
    let new = ctx.store.stat(path)?.is_none();
    if new {
        // Mark unpublished blocks for recovery before handing bytes to the target.
        // A retry removes only known, verified blocks after inspecting live points.
        if let Some((_, hash)) = path.rsplit_once("/blocks/") {
            ctx.app.db.lock().unwrap().execute(
                "INSERT OR IGNORE INTO remote_retired VALUES(?,?)",
                params![ctx.id, hash],
            )?;
        }
        fs::write(&temp, data)?;
        ctx.store.put(path, &temp, false)?;
        fs::remove_file(&temp)?;
    }
    let out = read(&ctx.store, path, &ctx.work, data.len() as u64)?;
    if data != out {
        return Err(conflict("外部内容与原件不符，停止写入并保留其他恢复点"));
    }
    Ok(new)
}

// Split at the uncompressed ZIP payloads so a growing database or a
// file inserted earlier in the archive does not shift every other block.
fn boundaries(path: &Path) -> Result<Vec<u64>> {
    let file = fs::File::open(path)?;
    let size = file.metadata()?.len();
    let invalid = |_| conflict("无法读取刚生成的整站快照");
    let mut archive = zip::ZipArchive::new(file).map_err(invalid)?;
    let mut cuts = vec![0, size];
    for i in 0..archive.len() {
        let e = archive.by_index(i).map_err(invalid)?;
        if e.size() >= 256 * 1024 {
            cuts.push(e.data_start());
            cuts.push(e.data_start() + e.size());
        }
    }
    cuts.sort_unstable();
    cuts.dedup();
    Ok(cuts)
}
fn transfer(ctx: &Context, dir: &str) -> Result<(Point, u64)> {
    ctx.progress(0, 0, "正在创建一致的本机快照")?;
    let archive = ctx.work.join("snapshot.zip");
    {
        let c = ctx.app.db.lock().unwrap();
        ctx.ensure(&c)?;
        backup::build(&c, &ctx.app.root, &ctx.work, &archive)?;
    }
    let cuts = boundaries(&archive)?;
    let mut input = fs::File::open(&archive)?;
    let bytes = input.metadata()?.len();
    let mut hash = Sha256::new();
    let mut offset = 0;
    let mut sent = 0;
    let mut pieces = Vec::new();
    let mut seen = HashSet::new();
    for end in cuts {
        while offset < end {
            ctx.progress(offset as i64, bytes as i64, "正在核对并传输整站数据")?;
            let len = (end - offset).min(CHUNK);
            let mut data = vec![0; len as usize];
            input.read_exact(&mut data)?;
            hash.update(&data);
            let digest = hex::encode(Sha256::digest(&data));
            if seen.insert(digest.clone())
                && write_verified(ctx, &format!("{dir}/blocks/{digest}"), &data)?
            {
                sent += len;
            }
            pieces.push(Piece {
                hash: digest,
                bytes: len,
            });
            offset += len;
        }
    }
    Ok((
        Point {
            format: FORMAT.into(),
            version: env!("CARGO_PKG_VERSION").into(),
            created: now(),
            bytes,
            archive: hex::encode(hash.finalize()),
            owner: ctx.namespace.clone(),
            run: ctx.run.clone(),
            pieces,
        },
        sent,
    ))
}

fn prepare_publication(ctx: &Context, name: &str, p: &Point) -> Result<()> {
    let c = ctx.app.db.lock().unwrap();
    ctx.ensure(&c)?;
    let tx = c.unchecked_transaction()?;
    tx.execute(
        "INSERT INTO remote_points(plan,name,run) VALUES(?,?,?)",
        params![ctx.id, name, ctx.run],
    )?;
    for part in &p.pieces {
        tx.execute(
            "DELETE FROM remote_retired WHERE plan=? AND hash=?",
            params![ctx.id, part.hash],
        )?;
        tx.execute(
            "INSERT OR IGNORE INTO remote_pieces VALUES(?,?,?)",
            params![ctx.id, name, part.hash],
        )?;
    }
    tx.commit()?;
    Ok(())
}
fn forget_point(ctx: &Context, name: &str) -> Result<()> {
    let c = ctx.app.db.lock().unwrap();
    let tx = c.unchecked_transaction()?;
    tx.execute("INSERT OR IGNORE INTO remote_retired SELECT plan,hash FROM remote_pieces x WHERE plan=? AND point=? AND NOT EXISTS (SELECT 1 FROM remote_pieces y WHERE y.plan=x.plan AND y.hash=x.hash AND y.point<>x.point)",params![ctx.id,name])?;
    tx.execute(
        "DELETE FROM remote_points WHERE plan=? AND name=?",
        params![ctx.id, name],
    )?;
    tx.commit()?;
    Ok(())
}

fn confirm(ctx: &Context, name: &str) -> Result<()> {
    ctx.app.db.lock().unwrap().execute(
        "UPDATE remote_points SET published=1 WHERE plan=? AND name=?",
        params![ctx.id, name],
    )?;
    Ok(())
}

// Record the intended digest before publishing. A restart can settle an
// uncertain write without taking ownership of an arbitrary remote manifest.
fn reconcile(ctx: &Context, dir: &str) -> Result<Option<(String, Point)>> {
    let recent = {
        let c = ctx.app.db.lock().unwrap();
        let mut q = c.prepare(
            "SELECT name,run,published FROM remote_points
            WHERE plan=? AND (published=0 OR run=?)",
        )?;
        let items = q
            .query_map(params![ctx.id, ctx.run], |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, bool>(2)?,
                ))
            })?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        items
    };
    let mut previous = None;
    for (name, run, published) in recent {
        ctx.check()?;
        point_name(&name)?;
        if !published && ctx.store.stat(&format!("{dir}/points/{name}"))?.is_none() {
            forget_point(ctx, &name)?;
            continue;
        }
        let p = read_point(&ctx.store, dir, &name, &ctx.work)?;
        if p.owner != ctx.namespace || p.run != run {
            return Err(conflict("备份归属已变化，请核对存储目录"));
        }
        confirm(ctx, &name)?;
        if run == ctx.run {
            previous = Some((name, p))
        }
    }
    Ok(previous)
}

fn owned(ctx: &Context) -> Result<Vec<String>> {
    let c = ctx.app.db.lock().unwrap();
    let mut stmt = c.prepare("SELECT name FROM remote_points WHERE plan=? ORDER BY rowid DESC")?;
    let names = stmt
        .query_map([ctx.id], |r| r.get(0))?
        .collect::<rusqlite::Result<_>>()?;
    Ok(names)
}
fn rotate(ctx: &Context, dir: &str) -> Result<usize> {
    let keep = num(&ctx.plan, "keep") as usize;
    let known = owned(ctx)?;
    if (keep == 0 || keep >= known.len())
        && !ctx
            .app
            .db
            .lock()
            .unwrap()
            .prepare("SELECT 1 FROM remote_retired WHERE plan=?")?
            .exists([ctx.id])?
    {
        return Ok(0);
    }
    let keep = if keep == 0 { known.len() } else { keep };
    let mut removed = 0;
    let external = ctx.store.list(&format!("{dir}/points"))?;
    if external.iter().any(|entry| !known.contains(&entry.name)) {
        return err("目录中发现未登记的内容，已跳过轮换");
    }
    // Recheck every retained manifest. Never drop the last valid recovery
    // point merely because an absent or altered entry was still in our ledger.
    for name in known.iter().take(keep) {
        ctx.check()?;
        if read_point(&ctx.store, dir, name, &ctx.work)?.owner != ctx.namespace {
            return err("备份归属已变化，已停止轮换");
        }
    }
    for name in known.iter().skip(keep) {
        ctx.check()?;
        let path = format!("{dir}/points/{name}");
        if ctx.store.stat(&path)?.is_some() {
            let p = read_point(&ctx.store, dir, name, &ctx.work)?;
            if p.owner != ctx.namespace {
                return err("旧清单已变化，保留原件");
            }
            ctx.check()?;
            ctx.store.remove(&path)?;
        }
        forget_point(ctx, name)?;
        removed += 1;
    }
    let garbage = {
        let c = ctx.app.db.lock().unwrap();
        let mut stmt=c.prepare("SELECT hash FROM remote_retired r WHERE plan=? AND NOT EXISTS(SELECT 1 FROM remote_pieces p WHERE p.plan=r.plan AND p.hash=r.hash)")?;
        let hashes = stmt
            .query_map([ctx.id], |r| r.get::<_, String>(0))?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        hashes
    };
    for hash in garbage {
        ctx.check()?;
        if !hash_ok(&hash) {
            return err("旧数据标识异常，已停止清理");
        }
        let path = format!("{dir}/blocks/{hash}");
        if ctx.store.stat(&path)?.is_some() {
            let data = read(&ctx.store, &path, &ctx.work, CHUNK)?;
            if hex::encode(Sha256::digest(data)) != hash {
                return err("旧数据已被修改，保留外部内容");
            }
            ctx.check()?;
            ctx.store.remove(&path)?;
        }
        ctx.app.db.lock().unwrap().execute(
            "DELETE FROM remote_retired WHERE plan=? AND hash=?",
            params![ctx.id, hash],
        )?;
    }
    Ok(removed)
}
pub(super) fn push(ctx: &Context) -> Result<String> {
    let dir = base(txt(&ctx.plan, "path"));
    let owner = format!("{dir}/owner");
    if ctx.store.stat(&owner)?.is_none() {
        if !owned(ctx)?.is_empty() {
            return Err(conflict("原备份目录已离线或移走，未新建同名目录"));
        }
        if ctx.store.stat(&dir)?.is_some() && !ctx.store.list(&dir)?.is_empty() {
            return Err(conflict("所选目录已有其他备份或文件，请另选空目录"));
        }
    }
    write_verified(ctx, &owner, ctx.namespace.as_bytes())?;
    ctx.store.mkdir(&format!("{dir}/points"))?;
    ctx.store.mkdir(&format!("{dir}/blocks"))?;
    let (name, p, sent) = if let Some((name, p)) = reconcile(ctx, &dir)? {
        for part in &p.pieces {
            ctx.check()?;
            let data = read(
                &ctx.store,
                &format!("{dir}/blocks/{}", part.hash),
                &ctx.work,
                part.bytes,
            )?;
            if hex::encode(Sha256::digest(data)) != part.hash {
                return err("恢复点数据损坏，未轮换旧点");
            }
        }
        (name, p, 0)
    } else {
        let (p, sent) = transfer(ctx, &dir)?;
        let manifest = serde_json::to_vec(&p).map_err(|_| conflict("无法生成恢复点清单"))?;
        if manifest.len() as u64 > LIMIT {
            return err("整站清单过大，请减少单个备份的内容数量");
        }
        let name = format!("{}.json", hex::encode(Sha256::digest(&manifest)));
        ctx.progress(p.bytes as i64, p.bytes as i64, "正在发布已核验的恢复点")?;
        prepare_publication(ctx, &name, &p)?;
        write_verified(ctx, &format!("{dir}/points/{name}"), &manifest)?;
        (name, p, sent)
    };
    confirm(ctx, &name)?;
    let retention = match rotate(ctx, &dir) {
        Ok(n) => format!("轮换 {n} 份旧备份"),
        Err(e) => format!("旧副本清理未完成，{}", e.1),
    };
    ctx.check()?;
    Ok(format!(
        "恢复点已核验 · 快照 {} 字节 · 新写入 {sent} 字节 · {retention}",
        p.bytes
    ))
}
pub(super) fn fetch(ctx: &Context) -> Result<String> {
    let dir = base(txt(&ctx.plan, "path"));
    let p = read_point(&ctx.store, &dir, txt(&ctx.plan, "point"), &ctx.work)?;
    let zip = ctx.work.join("recovered.zip");
    room(&ctx.app.root, p.bytes)?;
    let mut out = fs::File::create_new(&zip)?;
    let mut hash = Sha256::new();
    let mut done = 0;
    for part in &p.pieces {
        ctx.progress(done, p.bytes as i64, "正在取回并核对整站内容")?;
        let data = read(
            &ctx.store,
            &format!("{dir}/blocks/{}", part.hash),
            &ctx.work,
            part.bytes,
        )?;
        if data.len() as u64 != part.bytes || hex::encode(Sha256::digest(&data)) != part.hash {
            return err("恢复点数据损坏，未写入本机备份");
        }
        hash.update(&data);
        out.write_all(&data)?;
        done += data.len() as i64;
    }
    out.sync_all()?;
    drop(out);
    if hex::encode(hash.finalize()) != p.archive {
        return err("整站摘要不符，原实例未改变");
    }
    ctx.progress(done, done, "正在验证数据库、文件和索引")?;
    fs::create_dir(ctx.work.join("state"))?;
    backup::unpack(&zip, &ctx.work, false)?;
    let name = format!("remote-{}.zip", p.archive);
    let target = backup::archive_path(&ctx.app.root, &name)?;
    ctx.check()?;
    if target.try_exists()? {
        if !fs::symlink_metadata(&target)?.is_file() || digest(&target)? != p.archive {
            return Err(conflict("本机存在同名但内容不同的备份，已保留原文件"));
        }
    } else {
        fs::hard_link(&zip, &target)?;
        sync_dir(&ctx.app.root.join("backups"))?;
    }
    Ok(format!(
        "已取回 {name}，请在备份验证中演练。运行实例未被替换"
    ))
}
