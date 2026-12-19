use super::*;
use crate::{database, photos::analysis};

fn fixture() -> Result<Connection> {
    let c = database::memory()?;
    c.execute_batch(
        "INSERT INTO users(id,name,password,admin,quota) VALUES(1,'owner','',1,100),(2,'guest','',0,100);
         INSERT INTO objects VALUES ('a','same',1),('b','same',1),('c','other',1);
         INSERT INTO nodes(id,uid,parent,name,folder,modified,current) VALUES
            (10,1,0,'folder',1,0,NULL),(11,1,10,'one.mp4',0,0,41),
            (12,1,-1,'two.mp4',0,0,42),(13,2,0,'guest.mp4',0,0,43),
            (14,1,10,'duplicate.mp4',0,0,44),(15,1,10,'another.jpg',0,0,45);
         INSERT INTO versions VALUES (41,11,'a',1,0),(42,12,'a',1,0),
            (43,13,'a',1,0),(44,14,'b',1,0),(45,15,'c',1,0);
         INSERT INTO photo_data(node,uploaded) VALUES(12,0);",
    )?;
    Ok(c)
}

fn revisions(c: &Connection) -> Result<Vec<i64>> {
    Ok(c.prepare("SELECT rev FROM nodes ORDER BY id")?
        .query_map([], |r| r.get(0))?
        .collect::<rusqlite::Result<_>>()?)
}

fn faces(c: &Connection, source: i64) -> Result<Vec<(i64, i64, f64)>> {
    Ok(
        c.prepare("SELECT id,person,time FROM photo_faces WHERE source=? ORDER BY time,id")?
            .query_map([source], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))?
            .collect::<rusqlite::Result<_>>()?,
    )
}

fn sample() -> Value {
    json!({"box":[0.,0.,0.3,0.3],"vector":vec![0.;128]})
}

fn video() -> Value {
    json!({"frames":[{"time":0.5,"result":[sample()]},{"time":3.75,"result":[sample()]}]})
}

#[test]
fn manual_identity_cannot_be_reassigned_to_a_second_face() -> Result<()> {
    let c = fixture()?;
    let source = media_source(&c, 1, 15, None)?;
    let other = media_source(&c, 1, 11, None)?;
    let id = new_person(&c, 1, Some("named"))?;
    c.execute(
        "INSERT INTO photo_faces(source,person,box,manual,embedding) VALUES
          (?1,?3,'[0,0,0.3,0.3]',1,NULL),(?2,?3,'[0,0,0.3,0.3]',0,zeroblob(512))",
        params![source, other, id],
    )?;
    let results = json!([{"box":[0.6,0.6,0.3,0.3],"vector":vec![0.0;128]}]);
    assign(&c, 1, source, &[(0., &results)])?;
    let found = faces(&c, source)?;
    assert_eq!(found.len(), 2);
    assert_ne!(found[0].1, found[1].1);
    Ok(())
}

#[test]
fn frames_share_people_across_spaces_but_never_between_owners() -> Result<()> {
    let mut c = fixture()?;
    let source = media_source(&c, 1, 11, None)?;
    let guest = media_source(&c, 2, 13, None)?;
    assert_eq!(source, media_source(&c, 1, 12, None)?);
    assert_ne!(source, guest);
    let tx = c.transaction()?;
    analysis::publish(&tx, 1, source, "faces", video(), false)?;
    analysis::publish(&tx, 2, guest, "faces", video(), false)?;
    assert!(analysis::publish(&tx, 1, guest, "faces", video(), true).is_err());
    let found = faces(&tx, source)?;
    let who = found[0].1;
    assert_eq!(found.len(), 2);
    assert_eq!(found[1].1, who);
    assert_eq!([found[0].2, found[1].2], [0.5, 3.75]);
    assert_ne!(faces(&tx, guest)?[0].1, who);
    assert!(face(
        &tx,
        2,
        &json!({"id":13,"rev":1,"face":found[0].0,"name":"他人"})
    )
    .is_err());
    assert!(face(&tx, 2, &json!({"id":13,"rev":1,"person":who})).is_err());
    let rev: i64 = tx.query_row("SELECT rev FROM photo_people WHERE id=?", [who], |r| {
        r.get(0)
    })?;
    person(
        &tx,
        1,
        &json!({"id":who,"rev":rev,"name":"小明","cover":11}),
    )?;
    assert_eq!(revisions(&tx)?, [2, 2, 2, 1, 1, 1]);
    // Ignore from the other space. The cover is valid until its last visible
    // sample is ignored. Concurrent stale edits to another copy must fail.
    let cover = || {
        tx.query_row("SELECT cover FROM photo_people WHERE id=?", [who], |r| {
            r.get::<_, Option<i64>>(0)
        })
    };
    face(
        &tx,
        1,
        &json!({"id":12,"rev":2,"face":found[0].0,"ignore":true}),
    )?;
    assert_eq!(cover()?, Some(11));
    assert!(face(
        &tx,
        1,
        &json!({"id":11,"rev":2,"face":found[1].0,"ignore":true})
    )
    .is_err());
    face(
        &tx,
        1,
        &json!({"id":12,"rev":3,"face":found[1].0,"ignore":true}),
    )?;
    assert_eq!(cover()?, None);
    assert_eq!(revisions(&tx)?, [4, 4, 4, 1, 1, 1]);
    Ok(())
}

#[test]
fn later_correction_guides_earlier_frame_after_clear_and_rebuild() -> Result<()> {
    let mut c = fixture()?;
    let source = media_source(&c, 1, 11, None)?;
    let tx = c.transaction()?;
    analysis::publish(&tx, 1, source, "faces", video(), false)?;
    let fid = faces(&tx, source)?[1].0;
    let changed = face(&tx, 1, &json!({"id":12,"rev":1,"face":fid,"name":"小林"}))?;
    let who = num(&changed, "person");
    analysis::admin(
        &tx,
        1,
        "photoClear",
        &json!({"epoch":1,"kind":"faces","confirm":true}),
    )?;
    assert_eq!(faces(&tx, source)?, [(fid, who, 3.75)]);
    let count: i64 = tx.query_row("SELECT count(*) FROM photo_people", [], |r| r.get(0))?;
    assert_eq!(count, 1);
    let cleared: bool = tx.query_row(
        "SELECT embedding IS NULL FROM photo_faces WHERE id=?",
        [fid],
        |r| r.get(0),
    )?;
    assert!(cleared);
    analysis::admin(&tx, 1, "photoSettings", &json!({"epoch":2,"faces":true}))?;
    analysis::publish(&tx, 1, source, "faces", video(), true)?;
    let found = faces(&tx, source)?;
    assert_eq!(found[0].1, who);
    assert_eq!(found[1], (fid, who, 3.75));
    // Identical boxes at another time must not override a manual suppression.
    face(&tx, 1, &json!({"id":11,"rev":2,"face":fid,"ignore":true}))?;
    analysis::publish(&tx, 1, source, "faces", video(), true)?;
    let visible: Vec<_> = regions(&tx, source)?
        .into_iter()
        .filter(|f| !f.ignored)
        .map(|f| f.time)
        .collect();
    assert_eq!(visible, [0.5]);
    Ok(())
}

#[test]
fn consolidation_prefers_a_correction_and_rejects_conflicting_corrections() -> Result<()> {
    let mut c = fixture()?;
    let target = media_source(&c, 1, 11, None)?;
    let duplicate = media_source(&c, 1, 14, None)?;
    let guest = media_source(&c, 2, 13, None)?;
    let tx = c.transaction()?;
    analysis::publish(&tx, 1, target, "faces", video(), false)?;
    analysis::publish(&tx, 1, duplicate, "faces", video(), false)?;
    analysis::publish(&tx, 1, duplicate, "geo", json!([1, 2]), false)?;
    let fid = faces(&tx, duplicate)?[0].0;
    let named = face(&tx, 1, &json!({"id":14,"rev":1,"face":fid,"name":"小芳"}))?;
    tx.commit()?;
    {
        let tx = c.transaction()?;
        let other = faces(&tx, target)?[0].0;
        face(&tx, 1, &json!({"id":11,"rev":1,"face":other,"name":"小梅"}))?;
        assert!(merge_sources(&tx, "a", "b").is_err());
    }
    let tx = c.transaction()?;
    merge_sources(&tx, "a", "b")?;
    tx.execute("UPDATE versions SET object='a' WHERE object='b'", [])?;
    assert_eq!(media_source(&tx, 1, 14, None)?, target);
    assert_eq!(media_source(&tx, 2, 13, None)?, guest);
    assert!(faces(&tx, guest)?.is_empty());
    let found = faces(&tx, target)?;
    assert_eq!(found.len(), 2);
    assert_eq!(found[0], (fid, num(&named, "person"), 0.5));
    let value: String = tx.query_row(
        "SELECT result FROM photo_analysis WHERE source=? AND kind='geo'",
        [target],
        |r| r.get(0),
    )?;
    assert_eq!(value, "[1,2]");
    Ok(())
}

#[test]
fn failed_rebuild_preserves_published_people_until_last_reference_disappears() -> Result<()> {
    let mut c = fixture()?;
    let source = media_source(&c, 1, 11, None)?;
    let tx = c.transaction()?;
    analysis::publish(&tx, 1, source, "faces", video(), false)?;
    let initial = faces(&tx, source)?;
    tx.commit()?;
    {
        let tx = c.transaction()?;
        let mut invalid = video();
        invalid["frames"][1]["result"][0]["vector"] = json!([0]);
        assert!(analysis::publish(&tx, 1, source, "faces", invalid, true).is_err());
    }
    assert_eq!(faces(&c, source)?, initial);
    c.execute("DELETE FROM nodes WHERE id=11", [])?;
    assert_eq!(faces(&c, source)?, initial);
    c.execute("DELETE FROM nodes WHERE id=12", [])?;
    assert!(faces(&c, source)?.is_empty());
    let count: i64 = c.query_row("SELECT count(*) FROM photo_people", [], |r| r.get(0))?;
    assert_eq!(count, 0);
    Ok(())
}
