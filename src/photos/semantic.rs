//! Only query-time scores leave the server. The list of files never needs a
//! 512-component vector for each sampled frame of every copy of a video.
use crate::core::{err, Result};
use rusqlite::{params, Connection};
use serde::Deserialize;
use serde_json::{json, Value};

const THRESHOLD: f64 = 0.34;

#[derive(Deserialize)]
struct Frame {
    time: f64,
    value: Vec<f64>,
}
#[derive(Deserialize)]
#[serde(untagged)]
enum Features {
    Still(Vec<f64>),
    Video(Vec<Frame>),
}

fn cosine(a: &[f64], b: &[f64]) -> Option<f64> {
    if a.len() != 512 || b.len() != 512 {
        return None;
    }
    let (mut dot, mut aa, mut bb) = (0., 0., 0.);
    for (&x, &y) in a.iter().zip(b) {
        dot += x * y;
        aa += x * x;
        bb += y * y;
    }
    let result = dot / (aa * bb).sqrt();
    result.is_finite().then_some(result)
}

pub(crate) fn picture_scores(raw: &str, query: &[f64]) -> Option<Vec<(f64, f64)>> {
    match serde_json::from_str::<Features>(raw).ok()? {
        Features::Still(v) => Some(vec![(0., cosine(&v, query)?)]),
        Features::Video(frames) => frames
            .into_iter()
            .map(|f| Some((f.time, cosine(&f.value, query)?)))
            .collect(),
    }
}

fn compare(features: Features, query: &[f64]) -> Option<Value> {
    let mut times = Vec::new();
    let score = match features {
        Features::Still(v) => cosine(&v, query)?,
        Features::Video(frames) => {
            let mut best: f64 = -1.;
            for frame in frames {
                let score = cosine(&frame.value, query)?;
                best = best.max(score);
                if score >= THRESHOLD {
                    times.push(frame.time)
                }
            }
            best
        }
    };
    Some(json!({"score":score,"matched":score>=THRESHOLD,"times":times}))
}

pub(crate) fn semantic_matches(
    c: &Connection,
    uid: i64,
    trash: bool,
    vector: Value,
) -> Result<Value> {
    let Ok(query) = serde_json::from_value::<Vec<f64>>(vector) else {
        return err("无法读取语义查询结果");
    };
    if cosine(&query, &query).is_none() {
        return err("语义查询向量无效");
    }
    let mut stmt = c.prepare(
        "SELECT a.source,a.result FROM photo_analysis a JOIN
         (SELECT DISTINCT m.source FROM media_current m JOIN nodes n ON m.node=n.id
          WHERE m.uid=? AND (n.trash IS NULL OR ?)) active ON active.source=a.source
         WHERE a.kind='semantic' AND a.error=''",
    )?;
    let mut rows = stmt.query(params![uid, trash])?;
    let mut scores = json!({});
    while let Some(row) = rows.next()? {
        let Ok(features) = serde_json::from_str(&row.get::<_, String>(1)?) else {
            continue;
        };
        if let Some(score) = compare(features, &query) {
            scores[row.get::<_, i64>(0)?.to_string()] = score;
        }
    }
    Ok(scores)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn score_once_per_visible_source_and_keep_only_matching_times() -> Result<()> {
        let c = crate::database::memory()?;
        c.execute_batch(
            "INSERT INTO users VALUES(1,'a','',0,0,10,'{}'),(2,'b','',0,0,10,'{}');
            INSERT INTO objects VALUES('clip','clip',1);
            INSERT INTO nodes(id,uid,name,current,modified) VALUES
             (1,1,'one.mov',1,0),(2,1,'two.mov',2,0),(3,2,'other.mov',3,0);
            INSERT INTO versions VALUES(1,1,'clip',1,0),(2,2,'clip',1,0),(3,3,'clip',1,0);",
        )?;
        let a = vec![1.; 512];
        let b = vec![-1.; 512];
        let frames = json!([{"time":0.,"value":b},{"time":3.5,"value":a}]);
        c.execute(
            "INSERT INTO photo_analysis SELECT id,'semantic',?,''
            FROM media_sources",
            [frames.to_string()],
        )?;
        let scores = semantic_matches(&c, 1, false, json!(a))?;
        assert_eq!(scores.as_object().unwrap().len(), 1);
        assert_eq!(scores["1"]["times"], json!([3.5]));
        assert_eq!(scores["1"]["matched"], true);
        c.execute("UPDATE nodes SET trash=id WHERE uid=1", [])?;
        assert_eq!(semantic_matches(&c, 1, false, json!(a))?, json!({}));
        assert_eq!(semantic_matches(&c, 1, true, json!(a))?, scores);
        assert!(semantic_matches(&c, 1, true, json!([])).is_err());
        Ok(())
    }
}
