-- Intent and schedule are distinct from the currently leased run.
CREATE TABLE remote_stores(
 id INTEGER PRIMARY KEY AUTOINCREMENT, rev INTEGER NOT NULL DEFAULT 1,
 name TEXT UNIQUE NOT NULL, config TEXT NOT NULL, secret TEXT NOT NULL,
 authorized INTEGER NOT NULL DEFAULT 1, anchor TEXT NOT NULL DEFAULT ''
);
CREATE TABLE remote_plans(
 id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 store INTEGER NOT NULL REFERENCES remote_stores(id), rev INTEGER NOT NULL DEFAULT 1,
 config TEXT NOT NULL, mode TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'idle',
 next INTEGER NOT NULL DEFAULT 0, run TEXT NOT NULL DEFAULT '', attempt INTEGER NOT NULL DEFAULT 0,
 last_ok INTEGER NOT NULL DEFAULT 0, last_run INTEGER NOT NULL DEFAULT 0,
 done INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL DEFAULT 0, message TEXT NOT NULL DEFAULT '',
 dirty INTEGER NOT NULL DEFAULT 1, observed TEXT NOT NULL DEFAULT '', namespace TEXT NOT NULL UNIQUE
);
CREATE TABLE remote_history(
 id INTEGER PRIMARY KEY AUTOINCREMENT, plan INTEGER NOT NULL, name TEXT NOT NULL,
 status TEXT NOT NULL, message TEXT NOT NULL, created INTEGER NOT NULL
);
-- Only these publications authorize rotation. A restored site has no such authority.
CREATE TABLE remote_points(
 plan INTEGER NOT NULL REFERENCES remote_plans(id) ON DELETE CASCADE, name TEXT NOT NULL,
 run TEXT NOT NULL, published INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(plan,name), UNIQUE(plan,run)
);
CREATE TABLE remote_pieces(
 plan INTEGER NOT NULL, point TEXT NOT NULL, hash TEXT NOT NULL,
 PRIMARY KEY(plan,point,hash), FOREIGN KEY(plan,point) REFERENCES remote_points(plan,name) ON DELETE CASCADE
);
CREATE INDEX remote_refs ON remote_pieces(plan,hash);
CREATE TABLE remote_retired(
 plan INTEGER NOT NULL REFERENCES remote_plans(id) ON DELETE CASCADE, hash TEXT NOT NULL,
 PRIMARY KEY(plan,hash)
);

-- A quiet drive should not require repeated recursive directory scans.
-- Changes during a run are observed again after that run commits.
CREATE TRIGGER backup_added AFTER INSERT ON nodes BEGIN
 UPDATE remote_plans SET dirty=1 WHERE dirty=0 AND uid=NEW.uid;
END;
CREATE TRIGGER backup_updated AFTER UPDATE OF name,parent,current,trash ON nodes BEGIN
 UPDATE remote_plans SET dirty=1 WHERE dirty=0 AND uid=NEW.uid;
END;
CREATE TRIGGER backup_removed AFTER DELETE ON nodes BEGIN
 UPDATE remote_plans SET dirty=1 WHERE dirty=0 AND uid=OLD.uid;
END;
