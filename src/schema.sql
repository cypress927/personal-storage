CREATE TABLE users(
 id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE NOT NULL, password TEXT NOT NULL,
 admin INTEGER NOT NULL DEFAULT 0, disabled INTEGER NOT NULL DEFAULT 0,
 quota INTEGER NOT NULL, prefs TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE sessions(token TEXT PRIMARY KEY, uid INTEGER NOT NULL, expires INTEGER NOT NULL);
CREATE TABLE nodes(
 id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL, parent INTEGER NOT NULL DEFAULT 0,
 name TEXT NOT NULL, folder INTEGER NOT NULL DEFAULT 0, current INTEGER,
 trash INTEGER, trashed_at INTEGER, fav INTEGER NOT NULL DEFAULT 0, tags TEXT NOT NULL DEFAULT '',
 modified INTEGER NOT NULL, rev INTEGER NOT NULL DEFAULT 1
);
CREATE UNIQUE INDEX node_names ON nodes(uid,parent,name) WHERE trash IS NULL AND parent<>-1;
CREATE INDEX node_list ON nodes(uid,trash,parent);
CREATE TABLE plans(
 id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL, node INTEGER NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
 action TEXT NOT NULL, rev INTEGER NOT NULL, parent INTEGER NOT NULL, name TEXT NOT NULL,
 created INTEGER NOT NULL
);
CREATE TABLE objects(
 id TEXT PRIMARY KEY, hash TEXT NOT NULL, size INTEGER NOT NULL
);
CREATE INDEX object_hash ON objects(hash,size);
CREATE TABLE versions(
 id INTEGER PRIMARY KEY AUTOINCREMENT, node INTEGER NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
 object TEXT NOT NULL REFERENCES objects(id), size INTEGER NOT NULL, created INTEGER NOT NULL
);
CREATE INDEX v_node ON versions(node);
CREATE INDEX v_object ON versions(object);
CREATE TABLE shares(
 id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 token TEXT NOT NULL UNIQUE, code TEXT NOT NULL DEFAULT '',
 paused INTEGER NOT NULL DEFAULT 0, expires INTEGER NOT NULL
);
-- Every link has a frozen, ordered manifest. Position zero is the default download.
CREATE TABLE share_versions(
 share INTEGER NOT NULL REFERENCES shares(id) ON DELETE CASCADE,
 version INTEGER NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
 name TEXT NOT NULL, position INTEGER NOT NULL CHECK(position>=0),
 PRIMARY KEY(share,position), UNIQUE(share,version)
);
CREATE INDEX shared_versions ON share_versions(version);
-- A link can never change its membership, even when removing an expired version.
CREATE TRIGGER expire_manifest BEFORE DELETE ON versions BEGIN
 DELETE FROM shares WHERE id IN (SELECT share FROM share_versions WHERE version=OLD.id);
END;
CREATE TABLE uploads(
 id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL, name TEXT NOT NULL, parent INTEGER NOT NULL,
 size INTEGER NOT NULL, received INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'uploading',
 object TEXT, updated INTEGER NOT NULL, rev INTEGER NOT NULL DEFAULT 1,
 auto_save INTEGER NOT NULL DEFAULT 1, resume_hours INTEGER NOT NULL DEFAULT 24,
 node INTEGER, target INTEGER, target_rev INTEGER, path TEXT NOT NULL DEFAULT '', error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX upload_status ON uploads(uid,status);
CREATE INDEX upload_objects ON uploads(object);
CREATE TABLE upload_parts(
 upload INTEGER NOT NULL REFERENCES uploads(id) ON DELETE CASCADE,
 offset INTEGER NOT NULL, size INTEGER NOT NULL, hash TEXT NOT NULL,
 PRIMARY KEY(upload, offset)
);
-- Stages outlive deleted tasks until the corresponding temporary files are removed.
CREATE TABLE upload_stages(
 upload INTEGER PRIMARY KEY, candidate TEXT, digest TEXT
);

CREATE TABLE actions(
 uid INTEGER NOT NULL, key TEXT NOT NULL, digest TEXT NOT NULL,
 action TEXT NOT NULL, result TEXT NOT NULL, created INTEGER NOT NULL, PRIMARY KEY(uid,key)
);

CREATE TABLE descriptions(
 node INTEGER PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE,
 body TEXT NOT NULL
);
CREATE TABLE content_index(
 uid INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 object TEXT NOT NULL REFERENCES objects(id) ON DELETE CASCADE,
 kind TEXT NOT NULL, body TEXT NOT NULL, error TEXT NOT NULL,
 PRIMARY KEY(uid,object,kind)
);
CREATE INDEX indexed_object ON content_index(object);

CREATE TABLE version_notes(
 version INTEGER PRIMARY KEY REFERENCES versions(id) ON DELETE CASCADE,
 note TEXT NOT NULL, keep INTEGER NOT NULL
);
CREATE TABLE ops_jobs(
 kind TEXT PRIMARY KEY CHECK(kind IN ('scan','backup')),
 mode TEXT NOT NULL DEFAULT 'off' CHECK(mode IN ('off','paused','on')),
 hours INTEGER NOT NULL DEFAULT 24 CHECK(hours BETWEEN 1 AND 8760),
 keep INTEGER NOT NULL DEFAULT 7 CHECK(keep BETWEEN 1 AND 100),
 rev INTEGER NOT NULL DEFAULT 1, next_run INTEGER NOT NULL DEFAULT 0,
 last_run INTEGER NOT NULL DEFAULT 0, last_ok INTEGER NOT NULL DEFAULT 1,
 message TEXT NOT NULL DEFAULT '', cursor TEXT NOT NULL DEFAULT '',
 inspected INTEGER NOT NULL DEFAULT 0, hashed INTEGER NOT NULL DEFAULT 0
);
INSERT INTO ops_jobs(kind) VALUES ('backup'),('scan');
CREATE TABLE ops_verified(
 object TEXT PRIMARY KEY REFERENCES objects(id) ON DELETE CASCADE,
 hash TEXT NOT NULL, modified INTEGER NOT NULL, checked INTEGER NOT NULL
);
CREATE TABLE ops_archives(
 seq INTEGER PRIMARY KEY AUTOINCREMENT, request TEXT UNIQUE NOT NULL,
 name TEXT UNIQUE NOT NULL, digest TEXT NOT NULL, created INTEGER NOT NULL
);
CREATE TABLE ops_reports(
 kind TEXT PRIMARY KEY, created INTEGER NOT NULL, result TEXT NOT NULL
);

CREATE TABLE recycle_rules(
 uid INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, enabled INTEGER NOT NULL,
 days INTEGER NOT NULL, rev INTEGER NOT NULL, last_run INTEGER NOT NULL DEFAULT 0,
 photos INTEGER NOT NULL DEFAULT 0 CHECK(photos IN (0,1)), PRIMARY KEY(uid,photos)
);
CREATE TABLE live_pairs(
 photo INTEGER PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE,
 version INTEGER NOT NULL UNIQUE REFERENCES versions(id) ON DELETE CASCADE,
 name TEXT NOT NULL
);
CREATE TABLE recycle_items(
 node INTEGER PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE
);
CREATE TABLE capacity(
 uid INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 day INTEGER NOT NULL, used INTEGER NOT NULL, reserved INTEGER NOT NULL, quota INTEGER NOT NULL,
 PRIMARY KEY(uid, day)
);
CREATE TABLE local_access(
 address TEXT PRIMARY KEY, generation TEXT NOT NULL UNIQUE
);
CREATE TABLE lan_sessions(
 token TEXT PRIMARY KEY REFERENCES sessions(token) ON DELETE CASCADE,
 generation TEXT NOT NULL REFERENCES local_access(generation) ON DELETE CASCADE
);
CREATE TABLE lan_shares(
 share INTEGER PRIMARY KEY REFERENCES shares(id) ON DELETE CASCADE,
 generation TEXT NOT NULL REFERENCES local_access(generation) ON DELETE CASCADE
);
CREATE TABLE action_failures(
 uid INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, key TEXT NOT NULL,
 action TEXT NOT NULL, node INTEGER, message TEXT NOT NULL, created INTEGER NOT NULL,
 PRIMARY KEY(uid,key)
);
CREATE TABLE action_nodes(
 uid INTEGER NOT NULL, key TEXT NOT NULL, node INTEGER NOT NULL, name TEXT NOT NULL,
 PRIMARY KEY(uid,key), FOREIGN KEY(uid,key) REFERENCES actions(uid,key) ON DELETE CASCADE
);

-- The text and layout are one derived result. Delete either on last reference
-- loss, never on pause. A composite FK also covers account/object deletion.
CREATE TABLE ocr_layout(
 uid INTEGER NOT NULL, object TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'ocr' CHECK(kind='ocr'),
 layout TEXT NOT NULL, PRIMARY KEY(uid,object),
 FOREIGN KEY(uid,object,kind) REFERENCES content_index(uid,object,kind) ON DELETE CASCADE
);
CREATE TABLE index_tasks(
 version INTEGER NOT NULL REFERENCES versions(id) ON DELETE CASCADE,
 category TEXT NOT NULL, format TEXT NOT NULL, rebuild INTEGER NOT NULL DEFAULT 0,
 attempts INTEGER NOT NULL DEFAULT 0, again INTEGER NOT NULL DEFAULT 0,
 issue TEXT NOT NULL DEFAULT '', ticket TEXT NOT NULL,
 PRIMARY KEY(version,category)
);
CREATE INDEX pending_work ON index_tasks(category,again,version);
CREATE UNIQUE INDEX index_ticket ON index_tasks(ticket);
CREATE INDEX active_version ON nodes(current) WHERE trash IS NULL;
CREATE TABLE index_control(
 owner INTEGER NOT NULL, category TEXT NOT NULL, paused INTEGER NOT NULL,
 PRIMARY KEY(owner,category)
);
CREATE TRIGGER drop_controls AFTER DELETE ON users BEGIN
 DELETE FROM index_control WHERE owner=OLD.id;
END;
CREATE TRIGGER expire_old_task AFTER UPDATE OF current ON nodes
 WHEN OLD.current IS NOT NEW.current
 BEGIN DELETE FROM index_tasks WHERE version=OLD.current; END;
CREATE TRIGGER expire_photo_task AFTER UPDATE OF parent ON nodes
 WHEN OLD.parent=-1 AND NEW.parent<>-1
 BEGIN DELETE FROM index_tasks WHERE version=OLD.current AND category NOT IN ('documents','ocr'); END;

-- A small transactional outbox. No mutation path, including scheduled work,
-- needs to know whether an indexer or a browser happens to be running.
CREATE TABLE index_dirty(node INTEGER PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE);
CREATE TRIGGER index_new AFTER INSERT ON nodes WHEN NEW.folder=0 BEGIN
 INSERT OR IGNORE INTO index_dirty VALUES(NEW.id);
END;
CREATE TRIGGER index_change AFTER UPDATE OF current,name,parent,trash ON nodes WHEN NEW.folder=0 BEGIN
 INSERT OR IGNORE INTO index_dirty VALUES(NEW.id);
END;
CREATE TABLE index_revision(uid INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, rev INTEGER NOT NULL);
