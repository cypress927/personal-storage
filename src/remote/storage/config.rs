//! Syntactic validation runs before saving, without network or filesystem I/O.
//! Opening a Store performs the corresponding live checks outside the DB lock.
use super::{safe, segment};
use crate::core::{err, txt, Result};
use serde_json::Value;
use std::net::{IpAddr, ToSocketAddrs};
use std::path::{Component, Path};
use url::Url;

pub(super) fn overlap(root: &Path, path: &Path) -> Result<()> {
    let Some(app) = root.parent() else {
        return err("网盘数据目录无效");
    };
    for reserved in [root.to_owned(), app.join("models"), app.join("helpers")] {
        if path.starts_with(&reserved) || reserved.starts_with(path) {
            return err("备份位置与网盘程序、数据、模型或助手目录重叠");
        }
    }
    Ok(())
}

pub fn validate(root: &Path, v: &Value) -> Result<()> {
    for key in [
        "root", "host", "user", "password", "share", "domain", "hostKey",
    ] {
        if let Some(field) = v.get(key) {
            if !field
                .as_str()
                .is_some_and(|value| value.len() <= 4096 && !value.chars().any(char::is_control))
            {
                return err("连接参数格式不正确或过长");
            }
        }
    }
    let base = txt(v, "root");
    let kind = txt(v, "kind");
    if kind == "local" {
        let path = Path::new(base);
        if !path.is_absolute()
            || path
                .components()
                .any(|component| matches!(component, Component::ParentDir))
        {
            return err("请选择已存在的绝对目录，不允许跳转到上一级");
        }
        #[cfg(windows)]
        if !matches!(path.components().next(),Some(Component::Prefix(prefix)) if matches!(prefix.kind(),std::path::Prefix::Disk(_)))
        {
            return err("本地目录请使用已挂载的盘符，网络共享请选择 SMB");
        }
        return overlap(root, path);
    }
    let relative = if kind == "sftp" {
        base.strip_prefix('/').unwrap_or(base)
    } else {
        base
    };
    if !relative.is_empty() {
        safe(relative)?;
    }
    let (host, _) = endpoint(v)?;
    if !allowed_host(&host) {
        return err("不能使用系统保留地址、元数据服务或无效主机名");
    }
    let user = txt(v, "user");
    let pass = txt(v, "password");
    match kind {
        "webdav" if user.is_empty() != pass.is_empty() => {
            err("WebDAV 请同时填写账号和密码，匿名读取时同时留空")
        }
        "webdav" if user.is_empty() && v["readOnly"] == false => err("匿名 WebDAV 仅支持只读连接"),
        "webdav" => Ok(()),
        "smb" if user.is_empty() => err("请指定 SMB 登录账号"),
        "smb" => segment(txt(v, "share")),
        "sftp" if user.is_empty() || pass.is_empty() => err("SFTP 需要登录账号与密码"),
        "sftp" => host_key(v).map(|_| ()),
        _ => err("不支持的存储类型"),
    }
}

pub(super) fn endpoint(v: &Value) -> Result<(String, u16)> {
    let host = txt(v, "host");
    if host.is_empty()
        || host.contains(['@', '\\', '?', '#'])
        || host.chars().any(char::is_whitespace)
    {
        return err("请核对主机地址，请勿在地址中附带用户、密码或查询参数");
    }
    if txt(v, "kind") == "webdav" {
        let Ok(url) = Url::parse(host) else {
            return err("请填写完整的 WebDAV HTTPS 地址");
        };
        let Some(name) = url.host_str() else {
            return err("缺少 WebDAV 主机名");
        };
        let name = name.trim_matches(['[', ']']);
        if url.scheme() != "https"
            && !(url.scheme() == "http" && name.parse::<IpAddr>().is_ok_and(|ip| ip.is_loopback()))
        {
            return err("WebDAV 请使用 HTTPS，只有本机回环地址可使用 HTTP");
        }
        // URL parsers normalize dot segments. Reject them in the original
        // address too so the folder shown to the owner is the one we open.
        let lower = host.to_ascii_lowercase();
        if !lower.starts_with(&format!("{}://", url.scheme()))
            || lower.split('/').any(|s| matches!(s, "." | ".."))
            || ["%2e", "%2f", "%5c", "%00", "%25"]
                .iter()
                .any(|encoded| lower.contains(encoded))
            || url.port() == Some(0)
        {
            return err("WebDAV 根地址不能包含路径跳转或无效端口");
        }
        return Ok((name.into(), url.port_or_known_default().unwrap_or(443)));
    }
    let default = if txt(v, "kind") == "sftp" { 22 } else { 445 };
    let port = match v.get("port") {
        None => default,
        Some(port) => port
            .as_u64()
            .and_then(|p| u16::try_from(p).ok())
            .unwrap_or(0),
    };
    if port == 0 {
        return err("端口号应为 1 至 65535");
    }
    Ok((host.into(), port))
}

fn allowed_ip(ip: IpAddr) -> bool {
    let ip = ip.to_canonical();
    if ip.is_multicast() || ip.is_unspecified() {
        return false;
    }
    match ip {
        IpAddr::V4(addr) => {
            !addr.is_link_local()
                && !addr.is_broadcast()
                && !matches!(
                    addr.octets(),
                    [100, 100, 100, 200] | [168, 63, 129, 16] | [0, _, _, _]
                )
        }
        IpAddr::V6(addr) => {
            !addr.is_unicast_link_local()
                && addr.segments() != [0xfd00, 0xec2, 0, 0, 0, 0, 0, 0x254]
        }
    }
}

fn allowed_host(host: &str) -> bool {
    if let Ok(ip) = host.parse::<IpAddr>() {
        return allowed_ip(ip);
    }
    let name = host.to_ascii_lowercase();
    host.len() <= 253
        && !matches!(
            name.as_str(),
            "metadata"
                | "metadata.google.internal"
                | "instance-data"
                | "instance-data.ec2.internal"
        )
        && host.split('.').all(|label| {
            !label.is_empty()
                && label.len() <= 63
                && !label.starts_with('-')
                && !label.ends_with('-')
                && label
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || c == b'-')
        })
        && !host.bytes().all(|b| b.is_ascii_digit() || b == b'.')
}

pub(super) fn resolve(host: &str, port: u16) -> Result<()> {
    let Ok(addrs) = (host, port).to_socket_addrs() else {
        return err("无法解析存储地址，请检查主机名和网络");
    };
    let mut count = 0;
    for addr in addrs {
        if !allowed_ip(addr.ip()) {
            return err("存储主机解析到不允许的系统地址");
        }
        count += 1;
    }
    if count == 0 {
        return err("未找到存储地址");
    }
    Ok(())
}

/// Both the two-column host public key and a single OpenSSH known_hosts
/// line are accepted. A key for another host must not be silently repinned.
pub(super) fn host_key(v: &Value) -> Result<String> {
    let (host, port) = endpoint(v)?;
    let fields: Vec<_> = txt(v, "hostKey").split_whitespace().collect();
    let (kind, data) = match fields.as_slice() {
        [kind, data] => (*kind, *data),
        [name, kind, data, ..]
            if *name == format!("[{host}]:{port}") || (*name == host && port == 22) =>
        {
            (*kind, *data)
        }
        _ => return err("SFTP 需要可信主机公钥或对应主机的 known_hosts 行"),
    };
    if !matches!(
        kind,
        "ssh-ed25519"
            | "ssh-rsa"
            | "ecdsa-sha2-nistp256"
            | "ecdsa-sha2-nistp384"
            | "ecdsa-sha2-nistp521"
    ) || data.len() < 32
        || !data
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"+/=".contains(&b))
    {
        return err("请复制完整的 SFTP 主机公钥，不能仅填写指纹");
    }
    Ok(format!("{kind} {data}"))
}
