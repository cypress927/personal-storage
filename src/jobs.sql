-- File batches retain the user's confirmed snapshot until each item commits.
-- Similarity reports retain only version references and tiny fingerprints.
CREATE TABLE IF NOT EXISTS file_jobs(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 uid INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 kind TEXT NOT NULL CHECK(kind IN ('move','copy','restore','trash','purge','similar')),
 photos INTEGER NOT NULL DEFAULT 0,
 state TEXT NOT NULL DEFAULT 'running' CHECK(state IN ('running','paused','blocked','done','stopped')),
 rev INTEGER NOT NULL DEFAULT 1, total INTEGER NOT NULL,
 done INTEGER NOT NULL DEFAULT 0, skipped INTEGER NOT NULL DEFAULT 0,
 lost INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '', updated INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS similar_scope ON file_jobs(uid,photos) WHERE kind='similar';
CREATE INDEX IF NOT EXISTS job_queue ON file_jobs(state,id);
CREATE TABLE IF NOT EXISTS file_job_items(
 seq INTEGER PRIMARY KEY AUTOINCREMENT,
 job INTEGER NOT NULL REFERENCES file_jobs(id) ON DELETE CASCADE,
 node INTEGER NOT NULL, rev INTEGER NOT NULL DEFAULT 0,
 parent INTEGER NOT NULL DEFAULT 0, parent_rev INTEGER NOT NULL DEFAULT 0,
 name TEXT NOT NULL DEFAULT '',
 version INTEGER REFERENCES versions(id) ON DELETE CASCADE, signature INTEGER,
 red INTEGER, green INTEGER, blue INTEGER, issue TEXT NOT NULL DEFAULT '',
 UNIQUE(job,node)
);
CREATE INDEX IF NOT EXISTS file_job_order ON file_job_items(job,seq);
CREATE INDEX IF NOT EXISTS file_job_pending ON file_job_items(job,seq)
 WHERE signature IS NULL AND issue='';
CREATE INDEX IF NOT EXISTS file_job_versions ON file_job_items(version);
-- Only uploads with an explicit save policy delegate completion to the server.
-- Removing this row consumes the single automatic save attempt.
CREATE TABLE IF NOT EXISTS upload_finish(
 upload INTEGER PRIMARY KEY REFERENCES uploads(id) ON DELETE CASCADE
);
