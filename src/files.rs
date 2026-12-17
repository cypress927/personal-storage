//! File mutations run in the caller's transaction. They change references only:
//! publishing uploaded bytes and reclaiming unreferenced objects live elsewhere.
use crate::*;
use std::collections::HashMap;

/// A blob only becomes reclaimable if every referring version is in the
/// selection and no completed upload still owns it.
pub fn purge_preview(c: &Connection, uid: i64, v: &Value) -> Result<Value> {
    if !v["ids"].is_array() {
        return err("请先选择回收项");
    }
    let (logical,physical):(i64,i64)=c.query_row(
      "WITH selected AS (
        SELECT v.object, COUNT(*) refs, SUM(v.size) bytes FROM versions v
        JOIN nodes n ON n.id=v.node
        WHERE n.uid=? AND n.trash IN (SELECT value FROM json_each(?))
        GROUP BY v.object
      ) SELECT coalesce(sum(s.bytes),0),
          coalesce(sum(CASE WHEN s.refs=(SELECT count(*) FROM versions WHERE object=s.object)
            AND NOT EXISTS(SELECT 1 FROM uploads WHERE object=s.object AND status IN ('ready','importing'))
            THEN o.size ELSE 0 END),0)
        FROM selected s JOIN objects o ON s.object=o.id",
      params![uid,v["ids"].to_string()],|r|Ok((r.get(0)?,r.get(1)?)))?;
    if is_admin(c, uid)? {
        Ok(json!({"logical":logical,"physical":physical}))
    } else {
        Ok(json!({"logical":logical}))
    }
}

pub fn state(c: &Connection, uid: i64) -> Result<Value> {
    let at = now();
    let nodes = c.prepare(
        "SELECT n.id,n.parent,n.name,n.folder,n.current,n.trash,n.trashed_at,n.fav,n.tags,
                n.modified,n.rev,coalesce(v.size,0),
                (SELECT coalesce(sum(h.size),0) FROM versions h
                 WHERE h.node=n.id AND h.id<>n.current),
                coalesce(links.count,0),coalesce((SELECT body FROM descriptions WHERE node=n.id),'')
         FROM nodes n LEFT JOIN versions v ON v.id=n.current AND v.node=n.id
         LEFT JOIN (SELECT sv.node,count(DISTINCT s.id) AS count FROM shares s JOIN share_versions x ON x.share=s.id JOIN versions sv ON sv.id=x.version
                    WHERE s.uid=?1 AND s.expires>?2 GROUP BY sv.node) links ON links.node=n.id
         WHERE n.uid=?1 ORDER BY n.id"
    )?.query_map(params![uid, at], |r| Ok(json!({
        "id":r.get::<_,i64>(0)?, "parent":r.get::<_,i64>(1)?, "name":r.get::<_,String>(2)?,
        "folder":r.get::<_,bool>(3)?, "current":r.get::<_,Option<i64>>(4)?,
        "trash":r.get::<_,Option<i64>>(5)?, "trashed_at":r.get::<_,Option<i64>>(6)?,
        "fav":r.get::<_,bool>(7)?, "tags":r.get::<_,String>(8)?, "modified":r.get::<_,i64>(9)?,
        "rev":r.get::<_,i64>(10)?, "size":r.get::<_,i64>(11)?, "description":r.get::<_,String>(14)?,
        "history":r.get::<_,i64>(12)?, "shares":r.get::<_,i64>(13)?
    })))?.collect::<rusqlite::Result<Vec<_>>>()?;
    let versions = c
        .prepare(
            "SELECT v.id,v.node,v.size,v.created,coalesce(m.note,''),coalesce(m.keep,0)
         FROM versions v JOIN nodes n ON n.id=v.node LEFT JOIN version_notes m ON m.version=v.id
         WHERE n.uid=?1 ORDER BY v.id DESC",
        )?
        .query_map([uid], |r| {
            Ok(json!({
                "id":r.get::<_,i64>(0)?, "node":r.get::<_,i64>(1)?,
                "size":r.get::<_,i64>(2)?, "created":r.get::<_,i64>(3)?,
                "note":r.get::<_,String>(4)?, "keep":r.get::<_,bool>(5)?
            }))
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let shares = c.prepare(
        "SELECT s.id,s.version,s.token,s.name,s.paused,s.expires,s.code<>'',n.id,n.rev
         FROM shares s JOIN versions v ON v.id=s.version JOIN nodes n ON n.id=v.node
         WHERE s.uid=?1 AND n.uid=?1 AND n.trash IS NULL ORDER BY s.id DESC"
    )?.query_map([uid], |r| Ok(json!({
        "id":r.get::<_,i64>(0)?, "version":r.get::<_,i64>(1)?, "token":r.get::<_,String>(2)?,
        "name":r.get::<_,String>(3)?, "paused":r.get::<_,bool>(4)?,
        "expires":r.get::<_,i64>(5)?, "protected":r.get::<_,bool>(6)?,
        "node":r.get::<_,i64>(7)?, "rev":r.get::<_,i64>(8)?
    })))?.collect::<rusqlite::Result<Vec<_>>>()?;
    let plans=c.prepare("SELECT id,node,action,rev,parent,name,created FROM plans WHERE uid=? ORDER BY id DESC")?
      .query_map([uid],|r|Ok(json!({"id":r.get::<_,i64>(0)?,"node":r.get::<_,i64>(1)?,"action":r.get::<_,String>(2)?,"rev":r.get::<_,i64>(3)?,"parent":r.get::<_,i64>(4)?,"name":r.get::<_,String>(5)?,"created":r.get::<_,i64>(6)?})))?.collect::<rusqlite::Result<Vec<_>>>()?;
    Ok(json!({"nodes":nodes,"versions":versions,"shares":shares,"plans":plans}))
}

/// A plan never owns file data and does not reserve a directory name.
pub fn plan(c: &Connection, uid: i64, a: &str, v: &Value) -> Result<Value> {
    if a == "discardPlan" {
        c.execute(
            "DELETE FROM plans WHERE uid=? AND id=?",
            params![uid, num(v, "id")],
        )?;
    } else {
        let op = txt(v, "op");
        if !matches!(op, "rename" | "move" | "restore" | "copy") {
            return err("不支持暂存此操作");
        }
        let n = node(c, uid, num(v, "id"))?;
        let name = txt(v, "name");
        check_name(name)?;
        if let Some(plan) = v["plan"].as_i64() {
            if c.execute(
                "UPDATE plans SET rev=?,parent=?,name=?,created=?
                 WHERE id=? AND uid=? AND node=? AND action=?",
                params![
                    num(v, "rev"),
                    num(v, "parent"),
                    name,
                    now(),
                    plan,
                    uid,
                    n.id,
                    op
                ],
            )? != 1
            {
                return err("该计划已处理，请刷新查看结果");
            }
            return Ok(json!({"ok":true}));
        }
        c.execute(
            "INSERT INTO plans(uid,node,action,rev,parent,name,created) VALUES(?,?,?,?,?,?,?)",
            params![uid, n.id, op, num(v, "rev"), num(v, "parent"), name, now()],
        )?;
    }
    Ok(json!({"ok":true}))
}

// A directory revision covers its complete live subtree, including links and
// history. A confirmation obtained before a child changed cannot delete it.
pub fn touch_parents(c: &Connection, uid: i64, parent: i64) -> Result<()> {
    if parent > 0 {
        touch_revisions(c, uid, &[], parent)?;
    }
    Ok(())
}

// A changed path invalidates live descendants as well as the containing
// directories. Walk up and down separately so siblings keep their revisions.
// Overlapping paths in one rename batch must only bump each node once.
pub fn touch_revisions(c: &Connection, uid: i64, paths: &[i64], old_parent: i64) -> Result<()> {
    c.execute(
        "WITH RECURSIVE changed(id) AS (SELECT value FROM json_each(?2)),
         descendants(id) AS (
           SELECT id FROM changed
           UNION SELECT n.id FROM nodes n JOIN descendants d ON n.parent=d.id
           WHERE n.uid=?1 AND n.trash IS NULL
         ), ancestors(id) AS (
           SELECT id FROM changed UNION SELECT ?3 WHERE ?3>0
           UNION SELECT n.parent FROM nodes n JOIN ancestors a ON n.id=a.id
           WHERE n.uid=?1 AND n.trash IS NULL AND n.parent>0
         ) UPDATE nodes SET rev=rev+1 WHERE uid=?1 AND trash IS NULL
           AND id IN (SELECT id FROM descendants UNION SELECT id FROM ancestors)",
        params![uid, json!(paths).to_string(), old_parent],
    )?;
    Ok(())
}

struct Node {
    id: i64,
    parent: i64,
    name: String,
    folder: bool,
    current: Option<i64>,
    trash: Option<i64>,
    rev: i64,
}

fn node(c: &Connection, uid: i64, id: i64) -> Result<Node> {
    let row = c
        .query_row(
            "SELECT parent,name,folder,current,trash,rev FROM nodes WHERE uid=?1 AND id=?2",
            params![uid, id],
            |r| {
                Ok(Node {
                    id,
                    parent: r.get(0)?,
                    name: r.get(1)?,
                    folder: r.get(2)?,
                    current: r.get(3)?,
                    trash: r.get(4)?,
                    rev: r.get(5)?,
                })
            },
        )
        .optional()?;
    match row {
        Some(n) => Ok(n),
        None => err("项目不存在或无权访问，请刷新列表"),
    }
}

// Only traverse live entries. A previously trashed child remains independent
// even if its original parent is later moved, trashed, copied or purged.
const TREE: &str = "WITH RECURSIVE tree(id,depth) AS (
    SELECT id,0 FROM nodes WHERE uid=?1 AND id=?2 AND trash IS NULL
    UNION ALL
    SELECT n.id,t.depth+1 FROM nodes n JOIN tree t ON n.parent=t.id
    WHERE n.uid=?1 AND n.trash IS NULL
) ";

fn destination(
    c: &Connection,
    uid: i64,
    parent: i64,
    name: &str,
    source: Option<&Node>,
    copying: bool,
    plan: &Value,
) -> Result<()> {
    check_name(name)?;
    if parent != 0 {
        let target = node(c, uid, parent)?;
        if !target.folder || target.trash.is_some() {
            return err("目标文件夹已不可用，请重新选择位置");
        }
        if plan.get("parentRev").is_some() && num(plan, "parentRev") != target.rev {
            return err("目标文件夹已变化，请重新核对位置");
        }
        if let Some(n) = source.filter(|n| n.folder && n.trash.is_none()) {
            let descendant: bool = c.query_row(
                &format!("{TREE} SELECT EXISTS(SELECT 1 FROM tree WHERE id=?3)"),
                params![uid, n.id, parent],
                |r| r.get(0),
            )?;
            if descendant {
                return err("不能把文件夹移动或复制到自身或其子目录");
            }
        }
    }
    let except = source.filter(|_| !copying).map_or(0, |n| n.id);
    let conflict: bool = c.query_row(
        "SELECT EXISTS(SELECT 1 FROM nodes WHERE uid=?1 AND parent=?2
         AND name=?3 AND trash IS NULL AND id<>?4)",
        params![uid, parent, name, except],
        |r| r.get(0),
    )?;
    if conflict {
        return err("该位置已有同名项目，原文件未改变。请修改名称或更换位置");
    }
    Ok(())
}

fn insert_node(c: &Connection, uid: i64, parent: i64, name: &str, folder: bool) -> Result<i64> {
    c.execute(
        "INSERT INTO nodes(uid,parent,name,folder,modified) VALUES(?1,?2,?3,?4,?5)",
        params![uid, parent, name, folder, now()],
    )?;
    Ok(c.last_insert_rowid())
}

fn copy_tree(c: &Connection, uid: i64, id: i64, parent: i64, name: &str) -> Result<i64> {
    // Materialize the complete plan before inserting anything. A copy has its
    // own version identities but reuses the immutable bytes of current versions.
    let rows = c
        .prepare(&format!(
            "{TREE}
        SELECT n.id,n.parent,n.name,n.folder,v.object,coalesce(v.size,0) FROM tree t
        JOIN nodes n ON n.id=t.id LEFT JOIN versions v ON v.id=n.current AND v.node=n.id
        ORDER BY t.depth,n.id"
        ))?
        .query_map(params![uid, id], |r| {
            Ok((
                r.get::<_, i64>(0)?,
                r.get::<_, i64>(1)?,
                r.get::<_, String>(2)?,
                r.get::<_, bool>(3)?,
                r.get::<_, Option<String>>(4)?,
                r.get::<_, i64>(5)?,
            ))
        })?
        .collect::<rusqlite::Result<Vec<_>>>()?;
    let required = rows.iter().fold(0i64, |sum, row| sum.saturating_add(row.5));
    let (quota, used, reserved) = space(c, uid)?;
    let available = quota.saturating_sub(used).saturating_sub(reserved).max(0);
    if required > available {
        return err(&format!(
            "配额不足，复制还需要 {} 字节。原文件未改变",
            required - available
        ));
    }
    let mut mapped = HashMap::new();
    for (old, old_parent, old_name, folder, object, size) in rows {
        let (dest, label) = if old == id {
            (parent, name)
        } else if let Some(&dest) = mapped.get(&old_parent) {
            (dest, old_name.as_str())
        } else {
            return err("目录结构异常，复制已取消");
        };
        let new = insert_node(c, uid, dest, label, folder)?;
        c.execute(
            "INSERT INTO descriptions(node,body) SELECT ?,body FROM descriptions WHERE node=?",
            params![new, old],
        )?;
        mapped.insert(old, new);
        if !folder {
            let Some(object) = object else {
                return err("文件当前版本缺失，复制已取消");
            };
            c.execute(
                "INSERT INTO versions(node,object,size,created) VALUES(?1,?2,?3,?4)",
                params![new, object, size, now()],
            )?;
            c.execute(
                "UPDATE nodes SET current=?1 WHERE id=?2",
                params![c.last_insert_rowid(), new],
            )?;
        }
    }
    touch_parents(c, uid, parent)?;
    match mapped.get(&id) {
        Some(&new) => Ok(new),
        None => err("源项目已改变，请重新选择"),
    }
}

/// Cross-space writes are all-or-nothing. File transfers reuse the current
/// immutable content and always validate the original selection revisions.
pub fn photo_transfer(c: &Connection, root: &Path, uid: i64, v: &Value) -> Result<Value> {
    let (Some(parent), Some(moving), Some(items)) = (
        v["parent"].as_i64(),
        v["move"].as_bool(),
        v["items"].as_array(),
    ) else {
        return err("请确认目标空间和操作");
    };
    if items.is_empty() || items.len() > 1000 || v["confirm"] != true {
        return err("请核对并确认 1 到 1000 项内容");
    }
    if parent > 0
        && v.get("parentRev").is_some()
        && node(c, uid, parent)?.rev != num(v, "parentRev")
    {
        return err("目标文件夹已变化，请重新核对位置");
    }
    let mut ids = Vec::new();
    let mut seen = std::collections::HashSet::new();
    for item in items {
        let n = node(c, uid, num(item, "id"))?;
        if n.folder
            || n.rev != num(item, "rev")
            || n.trash.is_some()
            || !seen.insert(n.id)
            || (parent == photos::LIBRARY) == (n.parent == photos::LIBRARY)
        {
            return err("所选图片已经变化、重复或不属于源空间，请重新选择");
        }
        let name = item["name"].as_str().unwrap_or(&n.name);
        check_name(name)?;
        if n.parent == photos::LIBRARY {
            if c.query_row(
                "SELECT EXISTS(SELECT 1 FROM live_pairs WHERE photo=?)",
                [n.id],
                |r| r.get::<_, bool>(0),
            )? {
                return err("请导出实况照片的原件和配套视频，不能只转移其中一项");
            }
            destination(c, uid, parent, name, None, true, &Value::Null)?;
        } else if moving
            && c.query_row(
                "SELECT EXISTS(SELECT 1 FROM versions WHERE node=?1 AND id<>?2)",
                params![n.id, n.current],
                |r| r.get::<_, bool>(0),
            )?
        {
            return err("此文件含历史版本，不能直接移入照片库。可以复制当前版本");
        }
        let id = if moving {
            if n.parent == photos::LIBRARY {
                photos::detach(c, uid, n.id)?;
            }
            c.execute(
                "UPDATE nodes SET parent=?,name=?,modified=?,rev=rev+1 WHERE id=?",
                params![parent, name, now(), n.id],
            )?;
            touch_parents(c, uid, n.parent)?;
            n.id
        } else {
            let id = copy_tree(c, uid, n.id, parent, name)?;
            c.execute(
                "UPDATE nodes SET tags=(SELECT tags FROM nodes WHERE id=?) WHERE id=?",
                params![n.id, id],
            )?;
            id
        };
        if parent == photos::LIBRARY {
            photos::attach(c, root, uid, id)?;
        }
        ids.push(id);
    }
    if moving {
        touch_parents(c, uid, parent)?;
    }
    Ok(json!({"ids":ids,"count":ids.len()}))
}

fn relocate(c: &Connection, uid: i64, a: &str, v: &Value, n: &Node) -> Result<Value> {
    let id = n.id;
    let parent = if a == "rename" || (a == "restore" && v.get("parent").is_none()) {
        n.parent
    } else if let Some(dest) = v["parent"].as_i64() {
        dest
    } else {
        return err("请选择目标文件夹");
    };
    let name = if a == "rename" || v.get("name").is_some() {
        txt(v, "name")
    } else {
        &n.name
    };
    if n.parent == photos::LIBRARY {
        if !matches!(a, "rename" | "restore") || parent != photos::LIBRARY {
            return err("照片只能在照片库内恢复或重命名。跨空间请使用复制或移动到文件空间");
        }
        photos::check_rename(&n.name, name)?;
    } else {
        destination(c, uid, parent, name, Some(n), a == "copy", v)?;
    }
    if a == "copy" {
        let new = copy_tree(c, uid, id, parent, name)?;
        return Ok(json!({"id":new}));
    }
    if a == "restore" {
        c.execute(
            "UPDATE nodes SET parent=?1,name=?2,modified=?3 WHERE uid=?4 AND id=?5",
            params![parent, name, now(), uid, id],
        )?;
        c.execute(
            "UPDATE nodes SET trash=NULL,trashed_at=NULL,rev=rev+1 WHERE uid=?1 AND trash=?2",
            params![uid, id],
        )?;
        if n.parent == photos::LIBRARY {
            let lost: i64 = c.query_row(
                "SELECT lost_albums FROM photo_data WHERE node=?",
                [id],
                |r| r.get(0),
            )?;
            c.execute("UPDATE photo_data SET lost_albums=0 WHERE node=?", [id])?;
            return Ok(json!({"id":id,"lostAlbums":lost,"rev":n.rev+1}));
        }
        touch_parents(c, uid, parent)?;
    } else {
        if parent == n.parent && name == n.name {
            return Ok(json!({"id":id,"unchanged":true}));
        }
        c.execute(
            "UPDATE nodes SET parent=?1,name=?2,modified=?3 WHERE uid=?4 AND id=?5",
            params![parent, name, now(), uid, id],
        )?;
        touch_revisions(c, uid, &[id], n.parent)?;
    }
    Ok(json!({"id":id,"oldParent":n.parent,"oldName":n.name,"rev":n.rev+1}))
}

fn update_share(c: &Connection, uid: i64, a: &str, v: &Value) -> Result<Value> {
    let id = num(v, "id");
    let row = c
        .query_row(
            "SELECT n.id,n.rev,s.paused,s.expires FROM shares s
         JOIN versions ver ON s.version=ver.id JOIN nodes n ON n.id=ver.node
         WHERE n.uid=?1 AND s.uid=?1 AND s.id=?2 AND n.trash IS NULL",
            params![uid, id],
            |r| {
                Ok((
                    r.get::<_, i64>(0)?,
                    r.get::<_, i64>(1)?,
                    r.get::<_, bool>(2)?,
                    r.get::<_, i64>(3)?,
                ))
            },
        )
        .optional()?;
    let Some((node, rev, paused, expires)) = row else {
        return err("链接已撤销或不存在，请刷新分享管理");
    };
    if v.get("rev").is_some() && num(v, "rev") != rev {
        return err("分享状态已变化，请刷新后重新确认");
    }
    if a == "revokeShare" {
        collections::revoke(c, uid, id)?;
    } else {
        let Some(value) = v["value"].as_bool() else {
            return err("请选择暂停或恢复分享");
        };
        if expires <= now() {
            return err("分享链接已过期，请新建链接");
        }
        if paused == value {
            return Ok(json!({"id":id,"unchanged":true}));
        }
        c.execute(
            "UPDATE shares SET paused=?1 WHERE uid=?2 AND id=?3",
            params![value, uid, id],
        )?;
        collections::touch_members(c, uid, id)?;
        touch_parents(c, uid, node)?;
    }
    Ok(json!({"id":id}))
}

fn version_action(c: &Connection, uid: i64, a: &str, v: &Value, n: &Node) -> Result<Value> {
    let Some(current) = n.current.filter(|_| !n.folder) else {
        return err("请选择有可用版本的文件");
    };
    let version = if a == "share" && v.get("version").is_none() {
        current
    } else {
        num(v, "version")
    };
    let found: bool = c.query_row(
        "SELECT EXISTS(SELECT 1 FROM versions WHERE node=?1 AND id=?2)",
        params![n.id, version],
        |r| r.get(0),
    )?;
    if !found {
        return err("所选版本不存在，请刷新版本列表");
    }
    let mut result = json!({"id":n.id});
    match a {
        "share" => {
            if n.parent == photos::LIBRARY && version != current {
                return err("实况照片必须成组分享");
            }
            let days = if v.get("days").is_some() {
                num(v, "days")
            } else {
                setting(c, "shareDays", "7")?.parse().unwrap_or(7)
            };
            if !(1..=3650).contains(&days) {
                return err("分享有效期应为 1 至 3650 天");
            }
            if v.get("code").is_some() && !v["code"].is_string() {
                return err("访问码格式无效");
            }
            let code = txt(v, "code");
            if code.len() > 128 || code.chars().any(char::is_control) {
                return err("访问码不能超过 128 字节或包含控制字符");
            }
            let hash = if code.is_empty() {
                String::new()
            } else {
                hash_password(code)?
            };
            let secret = token();
            let expires = now() + days * 86400;
            c.execute(
                "INSERT INTO shares(uid,version,token,name,code,expires) VALUES(?1,?2,?3,?4,?5,?6)",
                params![uid, version, secret, n.name, hash, expires],
            )?;
            let link = c.last_insert_rowid();
            if n.parent == photos::LIBRARY {
                c.execute(
                    "INSERT INTO share_files(share,version,name) SELECT ?,version,name FROM live_pairs WHERE photo=?",
                    params![link, n.id],
                )?;
            }
            result = json!({"id":link,"token":secret,"expires":expires});
        }
        "restoreVersion" => {
            if version == current {
                return Ok(json!({"id":n.id,"unchanged":true}));
            }
            c.execute(
                "UPDATE nodes SET current=?1,modified=?2 WHERE uid=?3 AND id=?4",
                params![version, now(), uid, n.id],
            )?;
        }
        "deleteVersion" => {
            if version == current {
                return err("不能单独删除当前版本，请先恢复其他版本");
            }
            collections::guard_delete(c, version)?;
            c.execute(
                "DELETE FROM versions WHERE node=?1 AND id=?2",
                params![n.id, version],
            )?;
        }
        _ => return err("未知版本操作"),
    }
    touch_parents(c, uid, n.id)?;
    Ok(result)
}

pub fn command(c: &Connection, uid: i64, a: &str, v: &Value) -> Result<Value> {
    if a == "mkdirTree" {
        // Directory import is a single metadata operation. Only after this
        // commits does the browser create independent file upload tasks.
        let Some(paths) = v["paths"].as_array() else {
            return err("缺少目录清单");
        };
        let parent = num(v, "parent");
        let name = txt(v, "name");
        destination(c, uid, parent, name, None, false, v)?;
        let root = insert_node(c, uid, parent, name, true)?;
        let mut ids = HashMap::from([(String::new(), root)]);
        for sub in paths {
            let Some(sub) = sub.as_str() else {
                return err("无效的子目录路径");
            };
            if sub.is_empty() {
                continue;
            }
            let mut prefix = String::new();
            let mut dest = root;
            for part in sub.split('/') {
                check_name(part)?;
                if !prefix.is_empty() {
                    prefix.push('/')
                }
                prefix.push_str(part);
                if let Some(id) = ids.get(&prefix) {
                    dest = *id
                } else {
                    dest = insert_node(c, uid, dest, part, true)?;
                    ids.insert(prefix.clone(), dest);
                }
            }
        }
        touch_parents(c, uid, parent)?;
        return Ok(json!({"id":root,"folders":ids}));
    }
    if a == "mkdir" {
        let parent = num(v, "parent");
        let name = txt(v, "name");
        destination(c, uid, parent, name, None, false, v)?;
        let id = insert_node(c, uid, parent, name, true)?;
        touch_parents(c, uid, parent)?;
        return Ok(json!({"id":id}));
    }
    if matches!(a, "pauseShare" | "revokeShare") {
        return update_share(c, uid, a, v);
    }
    let id = num(v, "id");
    let n = node(c, uid, id)?;
    if num(v, "rev") != n.rev {
        return err("项目或其内容已变化，请刷新后重新确认");
    }
    if matches!(a, "restore" | "purge") {
        if n.trash != Some(id) {
            return err("请在回收站选择完整的回收项");
        }
    } else if n.trash.is_some() {
        return err("项目已在回收站，请先恢复");
    }
    match a {
        "rename" | "move" | "copy" | "restore" => return relocate(c, uid, a, v, &n),
        "trash" => {
            c.execute(
                &format!(
                    "{TREE} UPDATE nodes SET trash=?2,trashed_at=?3,rev=rev+1
                 WHERE id IN (SELECT id FROM tree)"
                ),
                params![uid, id, now()],
            )?;
            c.execute(
                "DELETE FROM shares WHERE uid=?1 AND id IN
                 (SELECT x.share FROM share_versions x JOIN versions v ON x.version=v.id JOIN nodes n ON n.id=v.node
                  WHERE n.uid=?1 AND n.trash=?2)",
                params![uid, id],
            )?;
            touch_parents(c, uid, n.parent)?;
        }
        "purge" => {
            // Versions cascade. Object reclamation must still check all other
            // versions and uploads, including references from other accounts.
            if n.parent == photos::LIBRARY {
                photos::detach(c, uid, id)?;
            }
            c.execute(
                "DELETE FROM uploads WHERE uid=?1 AND status='saved' AND node IN
                (SELECT id FROM nodes WHERE uid=?1 AND trash=?2)",
                params![uid, id],
            )?;
            c.execute(
                "DELETE FROM nodes WHERE uid=?1 AND trash=?2",
                params![uid, id],
            )?;
        }
        "favorite" => {
            let Some(value) = v["value"].as_bool() else {
                return err("请选择收藏状态");
            };
            if c.execute(
                "UPDATE nodes SET fav=?1 WHERE uid=?2 AND id=?3 AND fav<>?1",
                params![value, uid, id],
            )? != 0
            {
                touch_parents(c, uid, id)?;
            }
        }
        "description" => {
            let Some(value) = v["description"].as_str() else {
                return err("请填写描述");
            };
            let body = value.trim();
            if body.chars().count() > 2000 || body.contains('\0') {
                return err("描述不能包含空字符或超过 2000 字");
            }
            let changed = if body.is_empty() {
                c.execute("DELETE FROM descriptions WHERE node=?", [id])?
            } else {
                c.execute("INSERT INTO descriptions(node,body) VALUES(?,?) ON CONFLICT(node) DO UPDATE SET body=excluded.body WHERE body<>excluded.body",params![id,body])?
            };
            if changed > 0 {
                touch_parents(c, uid, id)?;
            }
        }
        "tags" => {
            let Some(tags) = v["tags"].as_str() else {
                return err("请填写标签");
            };
            if tags.len() > 512 || tags.chars().any(char::is_control) {
                return err("标签不能超过 512 字节或包含控制字符");
            }
            if c.execute(
                "UPDATE nodes SET tags=?1 WHERE uid=?2 AND id=?3 AND tags<>?1",
                params![tags.trim(), uid, id],
            )? != 0
            {
                touch_parents(c, uid, id)?;
            }
        }
        "restoreVersion" | "deleteVersion" if n.parent == photos::LIBRARY => {
            return err("照片空间不支持替换或删除版本")
        }
        "share" | "restoreVersion" | "deleteVersion" => return version_action(c, uid, a, v, &n),
        _ => return err("未知文件操作"),
    }
    Ok(json!({"id":id}))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture() -> Result<Connection> {
        let db = Connection::open_in_memory()?;
        db.execute_batch(include_str!("schema.sql"))?;
        db.execute_batch(
            "INSERT INTO users(id,name,password,quota) VALUES(1,'a','',100),(2,'b','',100);
             INSERT INTO nodes(id,uid,parent,name,folder,current,modified) VALUES
               (1,1,0,'目录',1,NULL,0),(2,1,1,'文件',0,2,0),(3,1,1,'子目录',1,NULL,0),
               (4,2,0,'另一个账号',1,NULL,0);
             INSERT INTO objects VALUES('a','h1',10),('b','h2',20);
             INSERT INTO versions(id,node,object,size,created) VALUES(1,2,'a',10,0),(2,2,'b',20,0);",
        )?;
        Ok(db)
    }

    #[test]
    fn stale_directory_confirmation_and_foreign_targets_are_rejected() -> Result<()> {
        let db = fixture()?;
        let request = json!({"id":1,"rev":1});
        for parent in [1, 3, 4] {
            assert!(command(&db, 1, "move", &json!({"id":1,"rev":1,"parent":parent})).is_err());
        }
        assert!(command(&db, 2, "trash", &request).is_err());
        command(&db, 1, "mkdir", &json!({"parent":3,"name":"新增"}))?;
        assert!(command(&db, 1, "trash", &request).is_err());
        assert_eq!(node(&db, 1, 1)?.trash, None);
        assert_eq!(state(&db, 2)?["nodes"].as_array().unwrap().len(), 1);
        Ok(())
    }

    #[test]
    fn purging_a_directory_preserves_previously_trashed_children() -> Result<()> {
        let db = fixture()?;
        command(&db, 1, "trash", &json!({"id":2,"rev":1}))?;
        command(&db, 1, "trash", &json!({"id":1,"rev":2}))?;
        assert_eq!(node(&db, 1, 2)?.trash, Some(2));
        assert_eq!(node(&db, 1, 3)?.trash, Some(1));
        assert!(command(&db, 1, "purge", &json!({"id":3,"rev":2})).is_err());
        command(&db, 1, "purge", &json!({"id":1,"rev":3}))?;
        assert!(command(&db, 1, "restore", &json!({"id":2,"rev":2})).is_err());
        command(&db, 1, "restore", &json!({"id":2,"rev":2,"parent":0}))?;
        assert_eq!(node(&db, 1, 2)?.parent, 0);
        assert_eq!(space(&db, 1)?.1, 30);
        Ok(())
    }

    #[test]
    fn folder_copy_charges_current_versions_without_duplicating_objects() -> Result<()> {
        let db = fixture()?;
        let copy = json!({"id":1,"rev":1,"name":"副本","parent":0});
        db.execute("UPDATE users SET quota=49 WHERE id=1", [])?;
        assert!(command(&db, 1, "copy", &copy).is_err());
        db.execute("UPDATE users SET quota=50 WHERE id=1", [])?;
        let dest = command(&db, 1, "copy", &copy)?;
        assert_eq!(space(&db, 1)?.1, 50);
        assert_eq!(
            db.query_row("SELECT count(*) FROM objects", [], |r| r.get::<_, i64>(0))?,
            2
        );
        let snapshot = state(&db, 1)?;
        let duplicate = snapshot["nodes"]
            .as_array()
            .unwrap()
            .iter()
            .find(|n| n["parent"] == dest["id"] && n["folder"] == false)
            .unwrap();
        assert_eq!(duplicate["history"], 0);
        assert_ne!(duplicate["current"], 2);
        Ok(())
    }

    #[test]
    fn paused_links_pin_history_and_trashing_revokes_them_permanently() -> Result<()> {
        let db = fixture()?;
        let link = command(&db, 1, "share", &json!({"id":2,"rev":1,"version":1}))?;
        command(
            &db,
            1,
            "pauseShare",
            &json!({"id":link["id"],"value":true,"rev":2}),
        )?;
        assert!(command(
            &db,
            1,
            "deleteVersion",
            &json!({"id":2,"rev":3,"version":1})
        )
        .is_err());
        command(
            &db,
            1,
            "restoreVersion",
            &json!({"id":2,"rev":3,"version":1}),
        )?;
        assert_eq!(node(&db, 1, 2)?.current, Some(1));
        command(&db, 1, "trash", &json!({"id":2,"rev":4}))?;
        command(&db, 1, "restore", &json!({"id":2,"rev":5}))?;
        assert_eq!(state(&db, 1)?["shares"], json!([]));
        assert_eq!(space(&db, 1)?.1, 30);
        Ok(())
    }
}
