-- Photo library. Derived data is independent of edits and survives the bin.
CREATE TABLE photo_data(
 node INTEGER PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE,
 uploaded INTEGER NOT NULL,
 edited_taken TEXT, edited_lat REAL, edited_lng REAL, edited_place TEXT,
 lost_albums INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE photo_albums(
 id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 name TEXT NOT NULL, position INTEGER NOT NULL,
 cover INTEGER REFERENCES photo_data(node) ON DELETE SET NULL,
 rev INTEGER NOT NULL DEFAULT 1, UNIQUE(uid,name)
);
CREATE TABLE photo_members(
 album INTEGER NOT NULL REFERENCES photo_albums(id) ON DELETE CASCADE,
 node INTEGER NOT NULL REFERENCES photo_data(node) ON DELETE CASCADE,
 PRIMARY KEY(album,node)
);
CREATE INDEX photo_by_node ON photo_members(node);
-- Analysis follows the owner's immutable bytes, including historical versions.
-- The library stores only membership and local overrides. A file needs neither.
CREATE TABLE media_sources(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 uid INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 object TEXT NOT NULL REFERENCES objects(id) ON DELETE CASCADE,
 UNIQUE(uid,object)
);
CREATE INDEX media_by_object ON media_sources(object);
CREATE VIEW media_current(node,source,uid,version,object) AS
 SELECT n.id,s.id,n.uid,v.id,v.object FROM nodes n
 JOIN versions v ON v.id=n.current AND v.node=n.id
 JOIN media_sources s ON s.uid=n.uid AND s.object=v.object;
CREATE TRIGGER media_reference AFTER INSERT ON versions BEGIN
 INSERT INTO media_sources(uid,object) SELECT uid,NEW.object FROM nodes
 WHERE id=NEW.node ON CONFLICT(uid,object) DO NOTHING;
END;
CREATE TRIGGER release_media AFTER DELETE ON versions BEGIN
 DELETE FROM media_sources WHERE object=OLD.object AND NOT EXISTS(
  SELECT 1 FROM versions v JOIN nodes n ON v.node=n.id
  WHERE v.object=OLD.object AND n.uid=media_sources.uid);
END;
CREATE TABLE photo_people(
 id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 name TEXT NOT NULL, hidden INTEGER NOT NULL DEFAULT 0,
 cover INTEGER REFERENCES nodes(id) ON DELETE SET NULL,
 manual INTEGER NOT NULL DEFAULT 0, rev INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX photo_by_owner ON photo_people(uid);
CREATE TABLE photo_faces(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 source INTEGER NOT NULL REFERENCES media_sources(id) ON DELETE CASCADE,
 person INTEGER REFERENCES photo_people(id) ON DELETE SET NULL,
 time REAL NOT NULL DEFAULT 0, box TEXT NOT NULL, embedding BLOB, ignored INTEGER NOT NULL DEFAULT 0,
 manual INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX photo_faces_source ON photo_faces(source);
CREATE INDEX photo_faces_person ON photo_faces(person);
CREATE TABLE photo_analysis(
 source INTEGER NOT NULL REFERENCES media_sources(id) ON DELETE CASCADE,
 kind TEXT NOT NULL, result TEXT NOT NULL, error TEXT NOT NULL,
 PRIMARY KEY(source,kind)
);
-- Matches INDEX_STATS in photos.rs. Count UTF-8 bytes on writes so each
-- admin refresh can read the totals without loading large video indexes.
CREATE INDEX photo_analysis_sizes ON photo_analysis(
 kind, length(CAST(result AS BLOB))+length(CAST(error AS BLOB))
);
CREATE TABLE photo_settings(
 id INTEGER PRIMARY KEY CHECK(id=1), epoch INTEGER NOT NULL DEFAULT 1,
 faces INTEGER NOT NULL DEFAULT 0, scenes INTEGER NOT NULL DEFAULT 0,
 semantic INTEGER NOT NULL DEFAULT 0, geo INTEGER NOT NULL DEFAULT 1,
 thumbs INTEGER NOT NULL DEFAULT 1, meta INTEGER NOT NULL DEFAULT 1,
 speech INTEGER NOT NULL DEFAULT 0, visual INTEGER NOT NULL DEFAULT 1,
 visual_step INTEGER NOT NULL DEFAULT 1 CHECK(visual_step IN (1,2,5))
);
INSERT INTO photo_settings(id) VALUES(1);
CREATE TRIGGER forget_cover AFTER UPDATE OF current ON nodes
 WHEN OLD.current IS NOT NEW.current AND OLD.current IS NOT NULL BEGIN
 UPDATE photo_people SET cover=NULL,rev=rev+1 WHERE cover=NEW.id AND NOT EXISTS(
  SELECT 1 FROM media_current m JOIN photo_faces f ON f.source=m.source
  WHERE m.node=NEW.id AND f.person=photo_people.id AND NOT f.ignored);
END;
CREATE TRIGGER release_auto_person AFTER DELETE ON photo_faces WHEN OLD.person IS NOT NULL BEGIN
 UPDATE photo_people SET rev=rev+1 WHERE id=OLD.person;
 DELETE FROM photo_people WHERE id=OLD.person AND NOT manual
 AND NOT EXISTS(SELECT 1 FROM photo_faces WHERE person=OLD.person);
END;
