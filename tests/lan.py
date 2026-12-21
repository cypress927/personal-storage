"""Explicit, trusted-network exercise. Never run during regular regression tests."""
import argparse
import http.client
import os
import secrets
import time

from support import Client, CONTENT, instance, public, selection, server


def check(binary, ip):
    credentials = dict(name="owner", password=secrets.token_hex(20))
    with server(binary, lan=ip) as local:
        remote = Client(local.port, local.lan_ip)
        assert local.state()["setup"]
        pending = remote.state()
        assert pending["remote"] and not pending["setup"] and pending["setupPending"]
        remote.action("setup", expected=409, **credentials)
        local.action("setup", **credentials)
        state = local.state()
        address = f"{local.lan_ip}:{local.port}"
        assert state["lan"] == "http://" + address and not state["remote"]
        assert not remote.state()["setupPending"]
        remote.cookie = local.cookie
        assert "user" not in remote.state()
        remote.action("login", **credentials)
        assert remote.state()["remote"] and "lanIp" not in remote.state()
        remote.action("localAccess", address="", previous=address, revision=state["lanRevision"], expected=409)

        node = remote.action("saveUpload", **remote.upload("lan.bin"))["node"]
        version = local.node(node)["current"]
        assert remote.request(f"/api/download?version={version}") == CONTENT
        link = local.action("collShare", items=selection(local, (node, version)), days=1)
        public(remote, link["token"], expected=409)
        local.action("lanShare", id=link["id"], rev=local.node(node)["rev"],
                     revision=state["lanRevision"], value=True)
        assert public(remote, link["token"]) == CONTENT
        local.action("localAccess", address="", previous=address, revision=state["lanRevision"])
        assert not local.state()["lan"] and public(local, link["token"]) == CONTENT
        deadline = time.monotonic() + 3
        while True:
            try:
                remote.state()
            except (OSError, http.client.HTTPException):
                break
            assert time.monotonic() < deadline, "关闭后仍能连接局域网监听"
            time.sleep(0.05)
        local.action("localAccess", address=address, previous="", revision="", confirm=True)
        assert "user" not in remote.state()
        public(remote, link["token"], expected=409)
        remote.action("login", **credentials)
        assert remote.node(node)["current"] == version
    with server(binary) as local_only:
        local_only.action("login", **credentials)
        assert not local_only.state()["lan"]
    with server(binary, lan=local.lan_ip) as again:
        assert again.lan_ip == local.lan_ip
        old = Client(again.port, again.lan_ip)
        old.cookie = remote.cookie
        assert "user" not in old.state()
        public(old, link["token"], expected=409)
        again.action("login", **credentials)
    print("局域网实测通过，首次初始化、登录、上传下载、分享授权、关闭与重启均符合预期")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="临时网盘会在私有地址上监听，请仅在可信局域网运行")
    parser.add_argument("--lan", required=True, nargs="?", const="auto", help="可指定本机私有 IPv4")
    options = parser.parse_args()
    os.environ.setdefault("PROFILE", "release")
    with instance("lan") as program:
        check(program, options.lan)
