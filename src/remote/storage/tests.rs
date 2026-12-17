use super::*;
use crate::core::token;
use serde_json::json;
use std::net::{TcpListener, TcpStream};
use std::process::{Child, Command, Stdio};
use std::time::Duration;

struct Fixture(PathBuf);

impl Fixture {
    fn new() -> Self {
        let f = Self(
            PathBuf::from(env!("CARGO_MANIFEST_DIR"))
                .join(".work")
                .join(format!("store-{}", token())),
        );
        fs::create_dir_all(f.data().join("remote-work")).unwrap();
        fs::create_dir_all(f.0.join("app/helpers")).unwrap();
        fs::create_dir_all(f.external()).unwrap();
        f
    }
    fn data(&self) -> PathBuf {
        self.0.join("app/data")
    }
    fn external(&self) -> PathBuf {
        self.0.join("app/external")
    }
    fn local(&self) -> Value {
        json!({"kind":"local","root":self.external(),"readOnly":false})
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn round_trip(f: &Fixture, cfg: &Value) -> Result<()> {
    let store = Store::new(&f.data(), cfg)?;
    let source = f.0.join("in");
    let dest = f.0.join("out");
    let path = "目录/导出.txt";
    fs::write(&source, b"old")?;
    assert_eq!(store.stat(path)?, None);
    store.put(path, &source, false)?;
    assert!(store.stat("目录")?.unwrap().dir);
    assert_eq!(store.list("目录")?, vec![store.stat(path)?.unwrap()]);
    assert!(store.remove("目录").is_err());
    assert!(store.rmdir("目录").is_err());
    fs::write(&source, b"new")?;
    assert!(store.put(path, &source, false).is_err());
    store.get(path, &dest)?;
    assert_eq!(fs::read(&dest)?, b"old");
    store.put(path, &source, true)?;
    assert!(store.get(path, &dest).is_err());
    assert_eq!(fs::read(&dest)?, b"old");
    fs::remove_file(&dest)?;
    let mut ro = cfg.clone();
    ro["readOnly"] = true.into();
    let reader = Store::new(&f.data(), &ro)?;
    reader.get(path, &dest)?;
    assert_eq!(fs::read(&dest)?, b"new");
    fs::remove_file(dest)?;
    assert!(reader.mkdir("other").is_err());
    assert!(reader.remove(path).is_err());
    assert!(reader.put(path, &source, true).is_err());
    assert!(reader.rmdir("目录").is_err());
    store.remove(path)?;
    store.remove(path)?;
    store.rmdir("目录")?;
    store.rmdir("目录")?;
    assert!(store.list("")?.is_empty());
    Ok(())
}

#[test]
fn mounted_storage() -> Result<()> {
    let f = Fixture::new();
    round_trip(&f, &f.local())?;
    let store = Store::new(&f.data(), &f.local())?;
    fs::remove_dir(f.external())?;
    assert!(store.mkdir("missing").is_err());
    assert!(!f.external().exists());
    Ok(())
}

#[test]
fn interrupted_or_competing_writes_keep_the_target() -> Result<()> {
    let f = Fixture::new();
    let mut store = Store::new(&f.data(), &f.local())?;
    let source = f.0.join("source");
    let target = f.external().join("copy");
    fs::write(&source, b"new")?;
    fs::write(&target, b"original")?;
    store.check_transfer(|| err("已停止"));
    assert!(store.put("copy", &source, true).is_err());
    assert!(store.get("copy", &f.0.join("out")).is_err());
    assert!(!f.0.join("out").exists());
    assert_eq!(fs::read(&target)?, b"original");

    // Another writer gets there after our initial check but before publish.
    for replace in [true, false] {
        if !replace {
            fs::remove_file(&target)?;
        }
        let other = target.clone();
        store.check_transfer(move || {
            fs::write(&other, b"someone else")?;
            Ok(())
        });
        assert!(store.put("copy", &source, replace).is_err());
        assert_eq!(fs::read(&target)?, b"someone else");
        assert_eq!(store.list("")?.len(), 1);
    }
    Ok(())
}

#[test]
fn replacement_mount_is_not_the_saved_directory() -> Result<()> {
    let f = Fixture::new();
    let first = Store::new(&f.data(), &f.local())?;
    let id = first.anchor();
    assert!(!id.is_empty());
    assert_eq!(Store::new(&f.data(), &f.local())?.anchor(), id);
    fs::rename(f.external(), f.0.join("detached"))?;
    fs::create_dir(f.external())?;
    assert!(first.mkdir("not-the-mounted-volume").is_err());
    assert_ne!(Store::new(&f.data(), &f.local())?.anchor(), id);
    assert_eq!(fs::read_dir(f.external())?.count(), 0);
    Ok(())
}

#[test]
fn path_boundaries() {
    let f = Fixture::new();
    for name in [
        "",
        "/root",
        "./x",
        "x/../y",
        "a//b",
        "a/",
        "a\\b",
        "c:/Windows",
        "a\n",
        "NUL.txt",
        "lpt²",
        " x",
        "x?",
        "a:b",
        "x.",
    ] {
        assert!(safe(name).is_err(), "{name:?}")
    }
    for root in [
        f.0.clone(),
        f.0.join("app"),
        f.data(),
        f.data().join("objects"),
        f.0.join("app/models"),
        f.0.join("app/helpers"),
        f.external().join("../data"),
    ] {
        assert!(validate(&f.data(), &json!({"kind":"local","root":root})).is_err());
    }
    assert!(safe("项目/-new (副本).md").is_ok());
}

#[cfg(unix)]
#[test]
fn links_cannot_escape_storage() -> Result<()> {
    use std::os::unix::fs::symlink;
    let f = Fixture::new();
    let store = Store::new(&f.data(), &f.local())?;
    let source = f.data().join("private");
    fs::write(&source, b"secret")?;
    symlink(f.data(), f.external().join("link"))?;
    assert!(store.put("link/x", &source, false).is_err());
    assert!(store.remove("link/private").is_err());
    assert!(store.list("").is_err());
    fs::hard_link(&source, f.external().join("copy"))?;
    assert!(store.get("copy", &f.0.join("read")).is_err());
    assert_eq!(fs::read(source)?, b"secret");
    Ok(())
}

#[test]
fn protocol_validation() -> Result<()> {
    let f = Fixture::new();
    let cfg = json!({"kind":"smb","host":"nas.lan","user":"test","share":"Drive","root":"day","domain":"HOME"});
    validate(&f.data(), &cfg)?;
    let (prefix, env) = network::settings(&cfg)?;
    assert_eq!(prefix, "external:Drive/day");
    assert_eq!(env["RCLONE_CONFIG_EXTERNAL_PORT"], "445");
    assert_eq!(env["RCLONE_CONFIG_EXTERNAL_DOMAIN"], "HOME");
    let mut bad = cfg;
    bad["share"] = json!("../admin");
    assert!(validate(&f.data(), &bad).is_err());
    for url in [
        "http://example.org/",
        "https://host/@x",
        "https://a:b@host",
        "https://host/%2e%2e",
        "https://host/../run",
        "https://169.254.169.254/path",
        "https://[::ffff:a9fe:a9fe]",
        "https://metadata.google.internal/",
    ] {
        assert!(
            validate(
                &f.data(),
                &json!({"kind":"webdav","host":url,"readOnly":true})
            )
            .is_err(),
            "{url}"
        )
    }
    let mut dav = json!({"kind":"webdav","host":"https://example.org/","readOnly":true});
    validate(&f.data(), &dav)?;
    dav["readOnly"] = false.into();
    assert!(validate(&f.data(), &dav).is_err());
    let sftp = json!({"kind":"sftp","user":"test","host":"nas.lan","password":"example"});
    assert!(validate(&f.data(), &sftp).is_err());
    Ok(())
}

struct Server(Child);
impl Drop for Server {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn start_server(
    mut command: Command,
    fixture: &Fixture,
    addr: std::net::SocketAddr,
) -> Result<Server> {
    let mut server = Server(
        command
            .current_dir(&fixture.0)
            .env("HOME", &fixture.0)
            .env("TMPDIR", &fixture.0)
            .stdin(Stdio::null())
            .spawn()?,
    );
    for _ in 0..300 {
        if server.0.try_wait()?.is_some() {
            return err("临时存储服务启动失败");
        }
        if TcpStream::connect(addr).is_ok() {
            return Ok(server);
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    err("临时存储服务未按时启动")
}

fn hostkey(f: &Fixture, name: &str) -> String {
    let path = f.0.join(name);
    assert!(Command::new("ssh-keygen")
        .current_dir(&f.0)
        .env("HOME", &f.0)
        .env("TMPDIR", &f.0)
        .args(["-q", "-t", "ed25519", "-N", "", "-f"])
        .arg(&path)
        .status()
        .unwrap()
        .success());
    fs::read_to_string(path.with_extension("pub"))
        .unwrap()
        .split_whitespace()
        .take(2)
        .collect::<Vec<_>>()
        .join(" ")
}

#[test]
#[ignore = "Requires CLOUD_DRIVE_TEST_RCLONE and ssh-keygen. Uses loopback only."]
fn network_protocols() -> Result<()> {
    let helper_src =
        std::env::var_os("CLOUD_DRIVE_TEST_RCLONE").expect("set CLOUD_DRIVE_TEST_RCLONE");
    for kind in ["webdav", "sftp"] {
        let f = Fixture::new();
        let exe = helper(&f.data());
        fs::copy(&helper_src, &exe)?;
        let addr = TcpListener::bind("127.0.0.1:0")?.local_addr()?;
        let mut command = Command::new(&exe);
        command
            .args(["--config=", "--cache-dir"])
            .arg(&f.0)
            .arg("--temp-dir")
            .arg(&f.0)
            .args(["serve", kind])
            .arg(f.external())
            .args(["--addr", &addr.to_string()])
            .env("RCLONE_USER", "tester")
            .env("RCLONE_PASS", "fixture");
        let mut cfg = json!({"kind":kind,"user":"tester","password":"fixture","readOnly":false});
        if kind == "sftp" {
            cfg["host"] = "127.0.0.1".into();
            cfg["port"] = addr.port().into();
            cfg["hostKey"] =
                format!("[127.0.0.1]:{} {}", addr.port(), hostkey(&f, "server")).into();
            command.arg("--key").arg(f.0.join("server"));
        } else {
            cfg["host"] = format!("http://{addr}/").into();
        }
        let _guard = start_server(command, &f, addr)?;
        round_trip(&f, &cfg)?;
        let mut wrong = cfg.clone();
        wrong["password"] = "wrong".into();
        assert!(Store::new(&f.data(), &wrong).is_err());
        if kind == "sftp" {
            cfg["hostKey"] = hostkey(&f, "other").into();
            assert!(Store::new(&f.data(), &cfg).is_err());
        }
    }
    Ok(())
}

/// A local Python fixture must serve ONLY the supplied empty directory as
/// DRIVE at 127.0.0.1:PORT with username tester and password fixture. Never
/// accept an existing share, host or credentials from the environment.
#[test]
#[ignore = "Requires CLOUD_DRIVE_TEST_RCLONE and CLOUD_DRIVE_TEST_SMB_FIXTURE (Python script taking PORT DIRECTORY)."]
fn smb_loopback() -> Result<()> {
    let f = Fixture::new();
    let src = std::env::var_os("CLOUD_DRIVE_TEST_RCLONE").expect("set CLOUD_DRIVE_TEST_RCLONE");
    fs::copy(src, helper(&f.data()))?;
    let fixture =
        std::env::var_os("CLOUD_DRIVE_TEST_SMB_FIXTURE").expect("set CLOUD_DRIVE_TEST_SMB_FIXTURE");
    let addr = TcpListener::bind("127.0.0.1:0")?.local_addr()?;
    let mut command = Command::new("python3");
    command
        .args(["-B", "-I"])
        .arg(fs::canonicalize(fixture)?)
        .arg(addr.port().to_string())
        .arg(f.external());
    let _guard = start_server(command, &f, addr)?;
    let mut cfg = json!({"kind":"smb","host":"127.0.0.1","port":addr.port(),"share":"DRIVE",
        "user":"tester","password":"fixture","readOnly":false});
    round_trip(&f, &cfg)?;
    cfg["password"] = "wrong".into();
    assert!(Store::new(&f.data(), &cfg).is_err());
    Ok(())
}
