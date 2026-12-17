//! A LAN listener is an explicit, temporary grant for this process only.
use crate::accounts::{cookie, require_admin};
use crate::core::{err, now, num, token, txt, Error, Result};
use crate::{server, shares, App};
use axum::http::{HeaderMap, StatusCode};
use rusqlite::{params, Connection, OptionalExtension};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::net::{SocketAddr, SocketAddrV4, TcpListener};
use tokio::sync::mpsc;
pub type Change = Option<(TcpListener, String)>;
const MARK: &str = "x-drive-lan";

pub fn close(c: &Connection) -> Result<()> {
    c.execute(
        "DELETE FROM sessions WHERE token IN (SELECT token FROM lan_sessions)",
        [],
    )?;
    c.execute("DELETE FROM local_access", [])?;
    Ok(())
}
pub fn remote(h: &HeaderMap) -> Option<&str> {
    h.get(MARK)?.to_str().ok()
}
pub fn check_session(c: &Connection, h: &HeaderMap) -> Result<()> {
    let generation: Option<String> = c
        .query_row(
            "SELECT generation FROM lan_sessions WHERE token=?",
            [cookie(h)],
            |r| r.get(0),
        )
        .optional()?;
    if remote(h) != generation.as_deref() {
        return Err(Error(
            StatusCode::UNAUTHORIZED,
            "访问范围已变化，请重新登录".into(),
        ));
    }
    Ok(())
}
pub fn share_allowed(c: &Connection, h: &HeaderMap, token: &str) -> Result<()> {
    if let Some(id) = remote(h) {
        if !c.query_row("SELECT EXISTS(SELECT 1 FROM shares s JOIN lan_shares l ON l.share=s.id WHERE s.token=? AND l.generation=?)",
            params![token,id],|r|r.get::<_,bool>(0))? {return err("此链接未开放局域网访问")}
    }
    Ok(())
}
fn revision(c: &Connection) -> Result<String> {
    let generation: Option<String> = c
        .query_row("SELECT generation FROM local_access", [], |r| r.get(0))
        .optional()?;
    Ok(generation
        .map(|id| hex::encode(Sha256::digest(id)))
        .unwrap_or_default())
}
pub fn grant(c: &Connection, uid: i64, v: &Value) -> Result<Value> {
    let id = num(v, "id");
    if revision(c)? != txt(v, "revision") {
        return err("访问范围已变化，请刷新");
    }
    let Some(enabled) = v["value"].as_bool() else {
        return err("请选择是否允许局域网访问");
    };
    let (_, expires) = shares::checked_link(c, uid, v)?;
    if enabled && expires <= now() {
        return err("分享链接已过期，请新建链接");
    }
    if c.query_row(
        "SELECT EXISTS(SELECT 1 FROM lan_shares WHERE share=?)",
        [id],
        |r| r.get::<_, bool>(0),
    )? == enabled
    {
        return Ok(json!({"ok":true,"unchanged":true}));
    }
    if enabled {
        if c.execute(
            "INSERT INTO lan_shares SELECT ?,generation FROM local_access",
            [id],
        )? != 1
        {
            return err("局域网未开启，请先核对站点访问范围");
        }
    } else {
        c.execute("DELETE FROM lan_shares WHERE share=?", [id])?;
    }
    shares::touch_members(c, uid, &[id])?;
    Ok(json!({"ok":true}))
}
pub fn configure(c: &Connection, h: &HeaderMap, uid: i64, v: &Value) -> Result<Change> {
    require_admin(c, uid)?;
    if remote(h).is_some() {
        return err("请在本机更改访问范围");
    }
    let previous: Option<String> = c
        .query_row("SELECT address FROM local_access", [], |r| r.get(0))
        .optional()?;
    if revision(c)? != txt(v, "revision")
        || txt(v, "previous") != previous.as_deref().unwrap_or_default()
    {
        return err("访问范围已变化，请刷新");
    }
    let Some(address) = v["address"].as_str() else {
        return err("请明确指定访问地址，或选择关闭局域网访问");
    };
    if address.is_empty() {
        close(c)?;
        return Ok(None);
    }
    let Ok(addr) = address.parse::<SocketAddrV4>() else {
        return err("请填写本机的私有 IPv4 地址和端口");
    };
    if !addr.ip().is_private() || addr.port() < 1024 || v["confirm"] != true {
        return err("仅允许私有 IPv4 地址、1024 以上端口，请确认网络可信");
    }
    let listener = TcpListener::bind(addr).map_err(|_| {
        Error(
            StatusCode::CONFLICT,
            "监听失败，请检查本机地址和端口是否可用".into(),
        )
    })?;
    listener.set_nonblocking(true)?;
    close(c)?;
    let generation = token();
    c.execute(
        "INSERT INTO local_access VALUES(?,?)",
        params![addr.to_string(), generation],
    )?;
    Ok(Some((listener, generation)))
}
pub fn annotate(c: &Connection, h: &HeaderMap, uid: i64, data: &mut Value) -> Result<()> {
    data["lanRevision"] = json!(revision(c)?);
    data["remote"] = json!(remote(h).is_some());
    let addr: Option<String> = c
        .query_row("SELECT address FROM local_access", [], |r| r.get(0))
        .optional()?;
    data["lan"] = json!(addr.map(|a| format!("http://{a}")).unwrap_or_default());
    let mut q =
        c.prepare("SELECT l.share FROM lan_shares l JOIN shares s ON s.id=l.share WHERE s.uid=?")?;
    data["lanShares"] = json!(q
        .query_map([uid], |r| r.get::<_, i64>(0))?
        .collect::<rusqlite::Result<Vec<_>>>()?);
    Ok(())
}
pub fn admit(req: &mut axum::extract::Request, lan: Option<&(SocketAddr, String)>) -> bool {
    req.headers_mut().remove(MARK);
    let host = req
        .headers()
        .get("host")
        .and_then(|h| h.to_str().ok())
        .unwrap_or("");
    if let Some((addr, generation)) = lan {
        if host != addr.to_string() {
            return false;
        }
        req.headers_mut().insert(MARK, generation.parse().unwrap());
        true
    } else {
        matches!(host.split(':').next(), Some("localhost" | "127.0.0.1"))
    }
}
// Dropping an Axum listener alone leaves accepted keep-alive connections
// and long downloads running. Tie every socket to its listener's lifetime.
use std::{
    future::Future,
    io,
    pin::Pin,
    task::{Context, Poll},
};
use tokio::{
    io::{AsyncRead, AsyncWrite, ReadBuf},
    net::TcpStream,
    sync::watch,
};

struct BoundListener(tokio::net::TcpListener, watch::Sender<()>);
struct BoundSocket {
    stream: TcpStream,
    aborted: bool,
    closed: Pin<Box<dyn Future<Output = ()> + Send>>,
}
impl BoundSocket {
    fn check(&mut self, cx: &mut Context<'_>) -> io::Result<()> {
        if self.aborted || self.closed.as_mut().poll(cx).is_ready() {
            self.aborted = true;
            Err(io::ErrorKind::ConnectionAborted.into())
        } else {
            Ok(())
        }
    }
}
impl AsyncRead for BoundSocket {
    fn poll_read(
        mut self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        buf: &mut ReadBuf<'_>,
    ) -> Poll<io::Result<()>> {
        self.check(cx)?;
        Pin::new(&mut self.stream).poll_read(cx, buf)
    }
}
impl AsyncWrite for BoundSocket {
    fn poll_write(
        mut self: Pin<&mut Self>,
        cx: &mut Context<'_>,
        buf: &[u8],
    ) -> Poll<io::Result<usize>> {
        self.check(cx)?;
        Pin::new(&mut self.stream).poll_write(cx, buf)
    }
    fn poll_flush(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        self.check(cx)?;
        Pin::new(&mut self.stream).poll_flush(cx)
    }
    fn poll_shutdown(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        Pin::new(&mut self.stream).poll_shutdown(cx)
    }
}
impl axum::serve::Listener for BoundListener {
    type Io = BoundSocket;
    type Addr = SocketAddr;
    fn local_addr(&self) -> io::Result<SocketAddr> {
        self.0.local_addr()
    }
    async fn accept(&mut self) -> (Self::Io, SocketAddr) {
        loop {
            let (stream, peer) = axum::serve::Listener::accept(&mut self.0).await;
            if !matches!(peer.ip(),std::net::IpAddr::V4(ip) if ip.is_private()) {
                continue;
            }
            let mut shutdown = self.1.subscribe();
            let closed = Box::pin(async move {
                let _ = shutdown.changed().await;
            });
            return (
                BoundSocket {
                    stream,
                    closed,
                    aborted: false,
                },
                peer,
            );
        }
    }
}

pub async fn supervise(app: App, mut rx: mpsc::UnboundedReceiver<Change>) {
    let mut next = rx.recv().await;
    while let Some(change) = next {
        let Some((listener, generation)) = change else {
            next = rx.recv().await;
            continue;
        };
        let Ok(listener) = tokio::net::TcpListener::from_std(listener) else {
            break;
        };
        let Ok(addr) = listener.local_addr() else {
            break;
        };
        let service = server::router(Some((addr, generation))).with_state(app.clone());
        let listener = BoundListener(listener, watch::channel(()).0);
        tokio::select! {
            _=axum::serve(listener,service)=>break,
            change=rx.recv()=>{next=change;}
        }
    }
    if let Ok(c) = app.db.lock() {
        let _ = close(&c);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::accounts::{login, user};
    use crate::database;

    #[test]
    fn lan_share_requires_the_reviewed_link_and_listener() -> Result<()> {
        let c = database::memory()?;
        c.execute_batch(
            "INSERT INTO users(name,password,quota) VALUES('user','unused',1000);
             INSERT INTO objects VALUES('one','unused',10);
             INSERT INTO nodes(uid,name,current,modified) VALUES(1,'a.txt',1,1);
             INSERT INTO versions(node,object,size,created) VALUES(1,'one',10,1);
             INSERT INTO shares(uid,token,expires) VALUES(1,'token',9223372036854775807);
             INSERT INTO share_versions VALUES(1,1,'a.txt',0);
             INSERT INTO local_access VALUES('test','first');",
        )?;
        let mut grant_request = json!({"id":1,"rev":1,"revision":revision(&c)?,"value":true});
        shares::update(&c, 1, "pauseShare", &grant_request)?;
        assert!(grant(&c, 1, &grant_request).is_err());
        assert!(!c.prepare("SELECT 1 FROM lan_shares")?.exists([])?);
        grant_request["rev"] = json!(2);
        grant(&c, 1, &grant_request)?;
        assert!(c.prepare("SELECT 1 FROM lan_shares")?.exists([])?);
        assert!(shares::update(&c, 1, "pauseShare", &grant_request).is_err());
        grant_request["rev"] = json!(3);
        assert_eq!(grant(&c, 1, &grant_request)?["unchanged"], true);
        close(&c)?;
        c.execute("INSERT INTO local_access VALUES('test','second')", [])?;
        assert!(grant(&c, 1, &grant_request).is_err());
        Ok(())
    }

    #[test]
    fn remote_sessions_cannot_outlive_their_scope() -> Result<()> {
        let mut c = database::memory()?;
        let mut local = HeaderMap::new();
        let mut credentials = json!({"action":"setup","name":"user","password":"abc-1234"});
        let (_, value) = login(&mut c, &credentials, &local)?;
        local.insert("cookie", value.parse().unwrap());
        c.execute("INSERT INTO local_access VALUES('test','first')", [])?;
        let mut remote = HeaderMap::new();
        remote.insert(MARK, "first".parse().unwrap());
        credentials["action"] = json!("login");
        let (_, value) = login(&mut c, &credentials, &remote)?;
        remote.insert("cookie", value.parse().unwrap());
        let uid = user(&c, &local)?;
        assert_eq!(uid, user(&c, &remote)?);
        let mut wrong = remote.clone();
        wrong.remove(MARK);
        assert!(user(&c, &wrong).is_err());
        let request = json!({"revision":revision(&c)?,"previous":"test","address":""});
        assert!(configure(&c, &remote, uid, &request).is_err());
        configure(&c, &local, uid, &request)?;
        assert_eq!(uid, user(&c, &local)?);
        assert!(user(&c, &remote).is_err());
        c.execute("INSERT INTO local_access VALUES('test','second')", [])?;
        assert!(user(&c, &remote).is_err());
        assert!(configure(&c, &local, uid, &request).is_err());
        Ok(())
    }
}
