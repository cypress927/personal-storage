//! HTTP boundaries shared by the loopback and temporary LAN listeners.
use crate::accounts::{require_admin, user};
use crate::core::{err, space, Error, Result};
use crate::{
    access, admin, assets, background, blocking, commands, download, export, files, jobs, library,
    live, models, operations, photos, portable, records, search, settings, shares, upload, App,
};
use axum::body::{to_bytes, Body};
use axum::extract::{DefaultBodyLimit, Query, State};
use axum::http::{header, HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use rusqlite::Connection;
use serde_json::{json, Value};
use std::path::Path;

pub(crate) fn writable(h: &HeaderMap) -> Result<()> {
    if h.get("x-drive").and_then(|v| v.to_str().ok()) != Some("1") {
        return err("请从本站提交操作");
    }
    Ok(())
}

async fn api(State(app): State<App>, h: HeaderMap, Json(v): Json<Value>) -> Result<Response> {
    writable(&h)?;
    blocking(app, move |s| commands::execute(s, &h, &v)).await
}
async fn state(State(app): State<App>, h: HeaderMap) -> Result<Json<Value>> {
    blocking(app, move |s| {
        let mut data = snapshot(&s.db.lock().unwrap(), &s.root, &h)?;
        // A laptop can change networks while running. Refresh the suggestion
        // outside the database lock without moving an existing listener.
        if data.get("admin").is_some() && access::remote(&h).is_none() {
            data["lanIp"] = json!(access::suggested_ip());
        }
        Ok(Json(data))
    })
    .await
}
#[derive(serde::Deserialize)]
struct Part {
    id: i64,
    offset: i64,
}
async fn part(
    State(app): State<App>,
    Query(q): Query<Part>,
    h: HeaderMap,
    body: Body,
) -> Result<Json<Value>> {
    writable(&h)?;
    let slot = app.parts.clone().acquire_owned().await.unwrap();
    let body = to_bytes(body, upload::MAX_PART).await.map_err(|_| {
        Error(
            StatusCode::BAD_REQUEST,
            "读取分片失败，单片不能超过 8 MB".into(),
        )
    })?;
    blocking(app, move |s| {
        let _slot = slot;
        let c = s.db.lock().unwrap();
        upload::part(&c, &s.root, user(&c, &h)?, q.id, q.offset, &body).map(Json)
    })
    .await
}

async fn stop(State(app): State<App>, h: HeaderMap) -> Result<Json<Value>> {
    writable(&h)?;
    blocking(app, move |s| {
        let c = s.db.lock().unwrap();
        require_admin(&c, user(&c, &h)?)?;
        s.stop.send_replace(true);
        Ok(Json(json!({"ok":true})))
    })
    .await
}

pub fn router(lan: Option<(std::net::SocketAddr, String)>) -> Router<App> {
    Router::new()
        .merge(assets::routes())
        .merge(models::routes())
        .merge(crate::remote::routes())
        .route("/api/thumb", get(live::thumb))
        .merge(portable::routes())
        .route("/api/share-list", post(download::manifest))
        .route("/api/jobs", get(jobs::list))
        .route("/api/background", get(background::status))
        .route("/api/visual", post(crate::visual::search_image))
        .route("/api/semantic", post(background::semantic))
        .route("/api/search", post(search::search))
        .route("/api/state", get(state))
        .route("/api/action", post(api))
        .route(
            "/api/part",
            post(part).layer(DefaultBodyLimit::max(upload::MAX_PART)),
        )
        .route("/api/download", get(download::private))
        .route("/api/backup", get(download::archive))
        .route("/api/public", post(download::public))
        .route("/api/export", post(export::bundle))
        .route("/api/stop", post(stop))
        .layer(axum::middleware::from_fn(
            move |mut req: axum::extract::Request, next: axum::middleware::Next| {
                let allowed = access::admit(&mut req, lan.as_ref());
                async move {
                    if !allowed {
                        return StatusCode::FORBIDDEN.into_response();
                    }
                    let mut r = next.run(req).await;
                    let h = r.headers_mut();
                    h.insert(header::CACHE_CONTROL, "no-store".parse().unwrap());
                    h.insert("x-content-type-options", "nosniff".parse().unwrap());
                    h.insert("referrer-policy", "no-referrer".parse().unwrap());
                    h.insert("x-frame-options", "SAMEORIGIN".parse().unwrap());
                    r
                }
            },
        ))
}

fn snapshot(c: &Connection, root: &Path, h: &HeaderMap) -> Result<Value> {
    let uid = match user(c, h) {
        Ok(uid) => uid,
        Err(Error(StatusCode::UNAUTHORIZED, _)) => {
            let users: bool =
                c.query_row("SELECT EXISTS(SELECT 1 FROM users)", [], |r| r.get(0))?;
            let remote = access::remote(h).is_some();
            return Ok(
                json!({"setup":!users && !remote, "setupPending":!users && remote, "remote":remote}),
            );
        }
        Err(e) => return Err(e),
    };
    let (name, admin, prefs): (String, bool, String) = c.query_row(
        "SELECT name,admin,prefs FROM users WHERE id=?",
        [uid],
        |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)),
    )?;
    let (quota, used, reserved) = space(c, uid)?;
    let mut data = files::state(c, uid)?;
    data["user"] = json!({"id":uid,"name":name,"admin":admin,"quota":quota,"used":used,"reserved":reserved,
        "prefs":serde_json::from_str::<Value>(&prefs).unwrap_or(json!({}))});
    if admin {
        let backup_bytes:i64=c.query_row(
            "SELECT coalesce(sum(u.size),0) FROM remote_incoming i JOIN uploads u ON u.id=i.upload WHERE u.uid=?",
            [uid],|row|row.get(0))?;
        data["user"]["backupReserved"] = json!(backup_bytes);
    }
    data["uploads"] = upload::state(c, uid)?;
    data["settings"] = json!(settings::read(c)?);
    search::annotate(c, uid, &mut data)?;
    library::annotate(c, uid, &mut data)?;
    access::annotate(c, h, uid, &mut data)?;
    data["mediaTools"] = json!({"video":crate::video::available(root,false),"speech":crate::video::available(root,true)});
    photos::annotate(c, uid, &mut data)?;
    background::annotate(c, uid, &mut data)?;
    live::annotate(c, uid, &mut data)?;
    data["collections"] = shares::state(c, uid)?;
    records::annotate(c, uid, &mut data)?;
    if admin {
        data["admin"] = admin::state(c, root)?;
        data["admin"]["settings"] = data["settings"].clone();
        data["admin"]["ops"] = operations::state(c, root)?;
    }
    Ok(data)
}
