-- Photo library. Derived data is independent of edits and survives the bin.
CREATE TABLE photo_data(
 node INTEGER PRIMARY KEY REFERENCES nodes(id) ON DELETE CASCADE,
 uploaded INTEGER NOT NULL, taken TEXT NOT NULL, camera TEXT NOT NULL,
 width INTEGER NOT NULL, height INTEGER NOT NULL,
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
CREATE TABLE photo_people(
 id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 name TEXT NOT NULL, hidden INTEGER NOT NULL DEFAULT 0,
 cover INTEGER REFERENCES photo_data(node) ON DELETE SET NULL,
 manual INTEGER NOT NULL DEFAULT 0, rev INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX photo_by_owner ON photo_people(uid);
CREATE TABLE photo_faces(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 node INTEGER NOT NULL REFERENCES photo_data(node) ON DELETE CASCADE,
 person INTEGER REFERENCES photo_people(id) ON DELETE SET NULL,
 box TEXT NOT NULL, embedding BLOB, ignored INTEGER NOT NULL DEFAULT 0,
 manual INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX photo_faces_node ON photo_faces(node);
CREATE INDEX photo_faces_person ON photo_faces(person);
CREATE TABLE photo_analysis(
 node INTEGER NOT NULL REFERENCES photo_data(node) ON DELETE CASCADE,
 kind TEXT NOT NULL, result TEXT NOT NULL, error TEXT NOT NULL,
 PRIMARY KEY(node,kind)
);
CREATE TABLE photo_settings(
 id INTEGER PRIMARY KEY CHECK(id=1), epoch INTEGER NOT NULL DEFAULT 1,
 faces INTEGER NOT NULL DEFAULT 0, scenes INTEGER NOT NULL DEFAULT 0,
 semantic INTEGER NOT NULL DEFAULT 0, geo INTEGER NOT NULL DEFAULT 1,
 thumbs INTEGER NOT NULL DEFAULT 1
);
INSERT INTO photo_settings(id) VALUES(1);
