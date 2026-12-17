use super::*;
use crate::core::{now, num, space, token, Db, Result};
use crate::database;
use rusqlite::params;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use storage::stage;

struct Instance {
    db: Db,
    root: PathBuf,
}

impl Instance {
    fn new() -> Self {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join(".work/tmp")
            .join(token());
        for child in ["objects", "staging"] {
            fs::create_dir_all(root.join(child)).unwrap();
        }
        let c = database::memory().unwrap();
        c.execute(
            "INSERT INTO users(name,password,quota) VALUES('a','',8),('b','',8)",
            [],
        )
        .unwrap();
        Self {
            db: std::sync::Arc::new(Mutex::new(c)),
            root,
        }
    }

    fn run(&self, uid: i64, action: &str, data: Value) -> Result<Value> {
        let c = self.db.lock().unwrap();
        let tx = c.unchecked_transaction()?;
        let reply = command(&tx, &self.root, uid, action, &data)?;
        tx.commit()?;
        gc(&c, &self.root)?;
        Ok(reply)
    }

    fn create(&self, uid: i64, size: i64) -> i64 {
        num(
            &self
                .run(uid, "createUpload", json!({"name":"a.txt","size":size}))
                .unwrap(),
            "id",
        )
    }

    fn write(&self, uid: i64, id: i64, offset: i64, bytes: &[u8]) -> Result<Value> {
        part(&self.db.lock().unwrap(), &self.root, uid, id, offset, bytes)
    }

    fn finish(&self, uid: i64, id: i64) -> Result<Value> {
        finish(&self.db, &self.root, uid, id)
    }

    fn count(&self, subdir: &str) -> usize {
        fs::read_dir(self.root.join(subdir)).unwrap().count()
    }
}

#[test]
fn invalid_destinations_never_fall_back_to_the_root() {
    let app = Instance::new();
    for field in ["parent", "autoSave", "target"] {
        let mut request = json!({"name":"name.txt","size":1});
        request[field] = Value::Null;
        assert!(app.run(1, "createUpload", request).is_err());
    }
    let id = app.create(1, 0);
    let mut ready = app.finish(1, id).unwrap();
    ready["parent"] = Value::Null;
    assert!(app.run(1, "saveUpload", ready).is_err());
    assert_eq!(app.finish(1, id).unwrap()["status"], "ready");
}

impl Drop for Instance {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.root).unwrap();
    }
}

#[test]
fn duplicates_share_bytes_but_keep_independent_quota_and_lifetime() {
    let app = Instance::new();
    let a = app.create(1, 4);
    let b = app.create(2, 4);
    assert!(app.write(2, a, 0, b"test").is_err());
    for (uid, id) in [(1, a), (2, b)] {
        app.write(uid, id, 0, b"test").unwrap();
        assert_eq!(app.write(uid, id, 0, b"test").unwrap()["received"], 4);
        assert!(app.write(uid, id, 0, b"oops").is_err());
        assert_eq!(app.finish(uid, id).unwrap()["rev"], 2);
        assert!(app.write(uid, id, 0, b"test").is_err());
    }
    assert_eq!(app.count("objects"), 1);
    assert_eq!(app.count("staging"), 0);
    let save = json!({"id":a,"rev":2});
    let saved = app.run(1, "saveUpload", save.clone()).unwrap();
    assert_eq!(saved, app.run(1, "saveUpload", save.clone()).unwrap());
    assert!(app.run(1, "cancelUpload", save).is_err());
    {
        let c = app.db.lock().unwrap();
        assert_eq!(space(&c, 1).unwrap(), (8, 4, 0));
        assert_eq!(space(&c, 2).unwrap(), (8, 0, 4));
        c.execute("DELETE FROM nodes WHERE uid=1", []).unwrap();
        gc(&c, &app.root).unwrap();
        assert_eq!(app.count("objects"), 1);
    }
    app.run(2, "cancelUpload", json!({"id":b,"rev":2})).unwrap();
    assert_eq!(app.count("objects"), 0);
}

#[test]
fn quota_retry_expiry_and_invalidated_prefix() {
    let app = Instance::new();
    let a = app.create(1, 6);
    let b = app.create(1, 6);
    assert!(app.write(1, b, 0, b"x").is_err());
    app.write(1, a, 0, b"123").unwrap();
    {
        let c = app.db.lock().unwrap();
        assert_eq!(state(&c, 1).unwrap()[0]["status"], "waiting");
        c.execute("UPDATE uploads SET updated=0", []).unwrap();
        expire(&c, &app.root).unwrap();
    }
    assert!(app.write(1, a, 3, b"456").is_err());
    assert_eq!(app.count("staging"), 0);
    app.run(1, "retryUpload", json!({"id":b,"rev":1})).unwrap();
    app.write(1, b, 0, b"123").unwrap();
    app.write(1, b, 3, b"456").unwrap();
    fs::write(stage(&app.root, b), b"123xxx").unwrap();
    assert!(app.finish(1, b).is_err());
    assert_eq!(state(&app.db.lock().unwrap(), 1).unwrap()[0]["received"], 3);
    app.write(1, b, 3, b"456").unwrap();
    let ready = app.finish(1, b).unwrap();
    {
        let c = app.db.lock().unwrap();
        c.execute("UPDATE users SET quota=1", []).unwrap();
        c.execute("UPDATE uploads SET updated=0", []).unwrap();
        expire(&c, &app.root).unwrap();
    }
    app.run(1, "saveUpload", ready).unwrap();
    assert_eq!(space(&app.db.lock().unwrap(), 1).unwrap(), (1, 6, 0));
}

#[test]
fn truncated_staging_rewinds_to_a_complete_receipt_without_restarting() {
    let app = Instance::new();
    let id = app.create(1, 6);
    app.write(1, id, 0, b"ab").unwrap();
    app.write(1, id, 2, b"cd").unwrap();
    fs::write(stage(&app.root, id), b"abc").unwrap();
    assert!(app.write(1, id, 4, b"ef").is_err());
    {
        let c = app.db.lock().unwrap();
        assert_eq!(state(&c, 1).unwrap()[0]["received"], 2);
        assert_eq!(part_list(&c, 1, id).unwrap().as_array().unwrap().len(), 1);
        assert_eq!(part_list(&c, 2, id).unwrap(), json!([]));
    }
    app.write(1, id, 2, b"cdef").unwrap();
    assert_eq!(app.finish(1, id).unwrap()["status"], "ready");
}

#[test]
fn crash_after_rename_preserves_ready_bytes_and_save_conflicts_are_retriable() {
    let app = Instance::new();
    let a = app.create(1, 0);
    let first = app.finish(1, a).unwrap();
    app.run(1, "saveUpload", first).unwrap();
    let b = app.create(1, 4);
    app.write(1, b, 0, b"test").unwrap();
    {
        let c = app.db.lock().unwrap();
        let key = token();
        let digest = hex::encode(Sha256::digest(b"test"));
        c.execute("UPDATE uploads SET status='importing' WHERE id=?", [b])
            .unwrap();
        c.execute(
            "UPDATE upload_stages SET candidate=?,digest=? WHERE upload=?",
            params![key, digest, b],
        )
        .unwrap();
        fs::rename(stage(&app.root, b), object_path(&app.root, &key).unwrap()).unwrap();
        recover(&c, &app.root).unwrap();
        recover(&c, &app.root).unwrap();
        assert_eq!(state(&c, 1).unwrap()[0]["status"], "ready");
    }
    let mut data = app.finish(1, b).unwrap();
    assert!(app.run(1, "saveUpload", data.clone()).is_err());
    data["name"] = json!("b.txt");
    data["confirm"] = json!(true);
    app.run(1, "saveUpload", data).unwrap();
    assert_eq!(space(&app.db.lock().unwrap(), 1).unwrap(), (8, 4, 0));
}

#[test]
fn cancelled_import_collects_a_renamed_but_unpublished_candidate() {
    let app = Instance::new();
    let id = app.create(1, 4);
    app.write(1, id, 0, b"test").unwrap();
    let c = app.db.lock().unwrap();
    let key = token();
    let candidate = object_path(&app.root, &key).unwrap();
    let digest = hex::encode(Sha256::digest(b"test"));
    c.execute(
        "UPDATE upload_stages SET candidate=?,digest=? WHERE upload=?",
        params![key, digest, id],
    )
    .unwrap();
    fs::rename(stage(&app.root, id), &candidate).unwrap();
    c.execute("DELETE FROM uploads WHERE id=?", [id]).unwrap();
    fs::write(&candidate, b"unrelated").unwrap();
    assert!(gc(&c, &app.root).is_err());
    assert!(candidate.exists());
    fs::write(&candidate, b"test").unwrap();
    gc(&c, &app.root).unwrap();
    gc(&c, &app.root).unwrap();
    assert!(!candidate.exists());
}

#[test]
fn updates_require_the_original_revision_and_explicit_loss_of_history() {
    let app = Instance::new();
    let first = app.create(1, 2);
    app.write(1, first, 0, b"v1").unwrap();
    let saved = app
        .run(1, "saveUpload", app.finish(1, first).unwrap())
        .unwrap();
    let node = num(&saved, "node");
    let plan = json!({"size":2,"target":node,"target_rev":1});
    let second = num(&app.run(1, "createUpload", plan.clone()).unwrap(), "id");
    let late = num(&app.run(1, "createUpload", plan).unwrap(), "id");
    app.write(1, second, 0, b"v2").unwrap();
    app.write(1, late, 0, b"v3").unwrap();
    let mut save = app.finish(1, second).unwrap();
    let stale = app.finish(1, late).unwrap();
    {
        let c = app.db.lock().unwrap();
        c.execute("INSERT INTO settings VALUES('history','false')", [])
            .unwrap();
    }
    assert!(app.run(1, "saveUpload", save.clone()).is_err());
    save["discardHistory"] = json!(true);
    {
        let c = app.db.lock().unwrap();
        c.execute(
            "INSERT INTO shares(uid,token,expires) VALUES(1,'abc',?)",
            [now() + 3600],
        )
        .unwrap();
        c.execute(
            "INSERT INTO share_versions SELECT ?,current,name,0 FROM nodes WHERE id=?",
            params![c.last_insert_rowid(), node],
        )
        .unwrap();
    }
    assert!(app.run(1, "saveUpload", save.clone()).is_err());
    app.db
        .lock()
        .unwrap()
        .execute("DELETE FROM shares", [])
        .unwrap();
    app.run(1, "saveUpload", save).unwrap();
    assert!(app.run(1, "saveUpload", stale).is_err());
    assert_eq!(space(&app.db.lock().unwrap(), 1).unwrap(), (8, 2, 2));
    assert_eq!(app.count("objects"), 2);
}

#[test]
fn changing_an_overwrite_target_requires_the_new_files_revision() {
    let app = Instance::new();
    let mut files = Vec::new();
    for name in ["first.txt", "second.txt"] {
        let id = app.create(1, 0);
        let mut ready = app.finish(1, id).unwrap();
        ready["name"] = json!(name);
        ready["confirm"] = json!(true);
        files.push(app.run(1, "saveUpload", ready).unwrap()["node"].clone());
    }
    // Both files have revision one. The first file's revision is never a
    // confirmation for the second, even though their numbers happen to match.
    let task = app
        .run(
            1,
            "createUpload",
            json!({
                "size":0, "target":files[0], "target_rev":1
            }),
        )
        .unwrap();
    let mut ready = app.finish(1, num(&task, "id")).unwrap();
    ready["confirm"] = json!(true);
    ready["target"] = files[1].clone();
    assert!(app.run(1, "saveUpload", ready.clone()).is_err());
    ready["target_rev"] = json!(1);
    assert_eq!(app.run(1, "saveUpload", ready).unwrap()["node"], files[1]);
}

#[test]
fn gc_skips_uncommitted_deletes_and_concurrent_finish_cannot_publish_twice() {
    let app = Instance::new();
    let id = app.create(1, 4);
    app.write(1, id, 0, b"data").unwrap();
    std::thread::scope(|scope| {
        let one = scope.spawn(|| app.finish(1, id).unwrap());
        let two = scope.spawn(|| app.finish(1, id).unwrap());
        assert_eq!(one.join().unwrap(), two.join().unwrap());
    });
    let c = app.db.lock().unwrap();
    let tx = c.unchecked_transaction().unwrap();
    command(&tx, &app.root, 1, "cancelUpload", &json!({"id":id,"rev":2})).unwrap();
    gc(&tx, &app.root).unwrap();
    tx.rollback().unwrap();
    assert_eq!(app.count("objects"), 1);
    assert_eq!(space(&c, 1).unwrap(), (8, 0, 4));
}

#[test]
fn changed_directory_must_be_reconfirmed_and_unowned_staging_files_are_preserved() {
    let app = Instance::new();
    app.db
        .lock()
        .unwrap()
        .execute(
            "INSERT INTO nodes(uid,name,folder,modified) VALUES(1,'original',1,0)",
            [],
        )
        .unwrap();
    let id = num(
        &app.run(1, "createUpload", json!({"size":2,"name":"a","parent":1}))
            .unwrap(),
        "id",
    );
    app.db
        .lock()
        .unwrap()
        .execute("UPDATE nodes SET name='changed',rev=2", [])
        .unwrap();
    app.write(1, id, 0, b"ok").unwrap();
    let mut ready = app.finish(1, id).unwrap();
    assert!(app.run(1, "saveUpload", ready.clone()).is_err());
    ready["confirm"] = json!(true);
    assert!(app.run(1, "saveUpload", ready.clone()).is_err());
    ready["parentRev"] = json!(1);
    assert!(app.run(1, "saveUpload", ready.clone()).is_err());
    ready["parentRev"] = json!(2);
    app.run(1, "saveUpload", ready).unwrap();
    let next = app.create(1, 1);
    let unexpected = stage(&app.root, next);
    fs::write(&unexpected, b"unknown").unwrap();
    assert!(app.write(1, next, 0, b"x").is_err());
    app.run(1, "cancelUpload", json!({"id":next,"rev":1}))
        .unwrap();
    assert_eq!(fs::read(unexpected).unwrap(), b"unknown");
}
