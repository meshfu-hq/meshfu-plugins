import asyncio, os, socket, subprocess, sys
import pytest

pytest.importorskip("meshfu_loom")
from meshfu.drivers.base import RadioError
from meshfu.drivers.host import DriverHost
from mfdrv_reticulum.reticulum_driver import parse_conn


def test_conn():
    assert parse_conn("rns:10.0.0.1:4242") == ("managed", ("10.0.0.1", 4242))
    assert parse_conn("loom:") == ("managed", None)
    assert parse_conn("loom:http://10.0.0.5:8740") == ("remote", "http://10.0.0.5:8740")
    with pytest.raises(RadioError):
        parse_conn("tcp:host:1")


def test_messages_with_a_loopback_peer(tmp_path):
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    peer = subprocess.Popen([sys.executable, os.path.join(os.path.dirname(__file__), "helpers", "reticulum_peer.py"), str(tmp_path / "peer"), str(port)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    try:
        address = peer.stdout.readline().strip()
        pages = peer.stdout.readline().strip()
        assert len(address) == 32 and len(pages) == 32

        async def go():
            packets = []
            host = DriverHost(lambda rid, p: packets.append(p), lambda *a: None, limits={"threads": 200})
            r = host.add("rn1", "reticulum", "rns:127.0.0.1:%d" % port, {"dir": str(tmp_path / "me"), "name": "Tester"})
            r.start()
            facts = lambda kind: [f for p in packets for f in p.get("facts", []) if f.get("fact") == kind]
            for _ in range(400):
                if r.status["state"] == "connected" and any(f.get("long_name") == "Echo peer" for f in facts("node")):
                    break
                await asyncio.sleep(0.1)
            assert r.status["state"] == "connected", r.status
            assert len(r.status["me"]["id"]) == 32 and any(f.get("long_name") == "Echo peer" for f in facts("node"))
            with pytest.raises(RadioError):
                await r.call("send_text", text="to nobody", channel=0)
            await r.call("send_text", text="hello", peer=address)
            for _ in range(900):                 # the answer needs a link back to us to be set up first; that can take most of a minute
                if facts("message") and facts("ack"):
                    break
                await asyncio.sleep(0.1)
            assert [f["text"] for f in facts("message")] == ["echo: hello"] and facts("message")[0]["from_name"] == "Echo peer"
            assert facts("ack")[0]["ack"] == "delivered"
            ids = tmp_path / "me" / "loom" / "identities"
            assert [oct(os.stat(str(p)).st_mode)[-3:] for p in ids.iterdir()] == ["600"]
            # ---- a file there and back
            import base64
            events = []
            host.on_event = lambda rid, kind, data: events.append((kind, data))
            with pytest.raises(RadioError):
                await r.call("send_file", peer=address, name="x", data_b64="")
            sent = await r.call("send_file", peer=address, name="../../etc/notes one.txt", data_b64=base64.b64encode(b"hello file").decode(), text="see this")
            assert "notes one.txt" in sent["text"] and "/" not in sent["text"].split("\n")[-1].split(" (")[0]
            for _ in range(600):
                if await r.call("files"):
                    break
                await asyncio.sleep(0.1)
            got = await r.call("files")
            assert [f["name"] for f in got] == ["notes one.txt"] and got[0]["size"] == 10
            assert base64.b64decode((await r.call("file", file_id=got[0]["id"]))["data_b64"]) == b"hello file"
            assert any("notes one.txt" in f["text"] and f["text"].startswith("echo: see this") for f in facts("message"))
            with pytest.raises(RadioError):
                await r.call("file", file_id="../identity")
            # ---- pages
            for _ in range(300):
                if await r.call("page_nodes"):
                    break
                await asyncio.sleep(0.1)
            nodes = await r.call("page_nodes")
            assert nodes and nodes[0]["id"] == pages and nodes[0]["name"] == "Test pages"
            with pytest.raises(RadioError):
                await r.call("page_ask", node=pages, path="/page/../secret")
            page_events = lambda: [d for k, d in events if k == "page"]
            await r.call("page_ask", node=pages)
            await r.call("page_ask", node=pages, path="/page/more.mu")
            await r.call("page_ask", node=pages, path="/file/notes.txt")
            await r.call("page_ask", node=pages, path="/page/none.mu")
            for _ in range(900):
                if len(page_events()) >= 4:
                    break
                await asyncio.sleep(0.1)
            by = {d["path"]: d for d in page_events()}
            assert by["/page/index.mu"]["text"].startswith(">Welcome") and by["/page/more.mu"]["text"] == "More text.\n"
            assert by["/file/notes.txt"]["file"]["name"] == "notes.txt" and not by["/page/none.mu"]["ok"]
            assert sorted(f["name"] for f in await r.call("files")) == ["notes one.txt", "notes.txt"]
            await r.call("forget_file", file_id=by["/file/notes.txt"]["file"]["id"])
            # ---- position: asked of the peer, it lands on MeshFu's map; ours goes to Loom; the contact card
            await r.call("node_tool", name="position", node_id=address)
            for _ in range(900):
                if any(f.get("node_id") == address for f in facts("position")):
                    break
                await asyncio.sleep(0.1)
            pos = [f for f in facts("position") if f.get("node_id") == address][0]
            assert abs(pos["lat"] - 44.26) < 1e-6 and abs(pos["lon"] + 72.58) < 1e-6 and pos["alt"] == 250
            assert any(k == "tool" and d["node_id"] == address and d["ok"] for k, d in events)
            assert not [f for f in facts("message") if not f["text"].startswith("echo:")]        # the answer is not a message
            await r.call("set_position", lat=44.1, lon=-72.4, alt=300)
            assert any(f.get("source") == "station" and f["lat"] == 44.1 for f in facts("position"))
            assert (await r.call("export_card")).startswith("lxma://" + r.status["me"]["id"] + ":")
            with pytest.raises(RadioError):
                await r.call("import_contact", text="nonsense")
            # ---- a group is a private channel: sent to each member, bridgeable
            import json, urllib.request
            ep = await r.call("loom_endpoint")
            req = urllib.request.Request(ep["url"] + "/api/groups", method="POST", data=json.dumps({"name": "Echo team", "members": [address]}).encode(),
                                         headers={"Authorization": "Bearer " + ep["token"], "Content-Type": "application/json"})
            gid = json.loads(urllib.request.urlopen(req).read())["id"]
            for _ in range(100):
                if await r.call("channels"):
                    break
                await asyncio.sleep(0.1)
            chans = await r.call("channels")
            assert chans[0]["name"] == "Echo team" and chans[0]["private"] and len(chans[0]["fp"]) == 16 and chans[0]["index"] == 0
            # its location setting works like a Meshtastic channel's precision; a person's like a MeshCore contact's
            assert chans[0]["precision"] == 0
            assert (await r.call("set_channel", index=0, name="Echo team", key_b64="", precision=16))[0]["precision"] == 16
            with pytest.raises(RadioError):
                await r.call("set_channel", index=0, name="Renamed", key_b64="", precision=None)
            cl = await r.call("contact_location", node_id=address)
            assert cl["known"] and cl["setting"] is None and cl["share"] is False
            assert (await r.call("contact_location", node_id=address, bits=13))["setting"] == 13
            assert (await r.call("contact_location", node_id=address, bits=None))["setting"] is None
            with pytest.raises(RadioError, match="Remote administration"):
                await r.call("rnx_command", node_id=address, command="uptime")
            sent = await r.call("send_text", text="to the team", channel=0)
            for _ in range(900):
                if any(f["text"] == "echo: to the team" for f in facts("message")):
                    break
                await asyncio.sleep(0.1)
            assert any(f["text"] == "echo: to the team" for f in facts("message"))      # the echo peer answers it directly
            assert sent["packet_id"] and gid
            with pytest.raises(RadioError):
                await r.call("send_text", text="x", channel=5)
            # ---- the node that holds messages: none chosen, so nothing to ask
            assert (await r.call("propagation"))["node"] is None
            with pytest.raises(RadioError):
                await r.call("sync")
            assert (await r.call("set_propagation", node="ab" * 16))["node"] == "ab" * 16
            assert (await r.call("set_propagation"))["node"] is None
            await host.close()

        asyncio.run(go())
    finally:
        peer.kill()


def test_settings_of_the_node(tmp_path):
    """Every Loom setting and each interface's fields, through the radio's settings; location stays off."""
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()     # nothing listens there: the node runs alone

    async def go():
        host = DriverHost(lambda rid, p: None, lambda *a: None, limits={"threads": 200})
        r = host.add("rn1", "reticulum", "rns:127.0.0.1:%d" % port, {"dir": str(tmp_path / "me"), "name": "Tester"})
        r.start()
        for _ in range(300):
            if r.status["state"] == "connected":
                break
            await asyncio.sleep(0.1)
        assert r.status["state"] == "connected", r.status
        node = await r.call("loom_status")                   # the node card on the Reticulum page
        assert node["address"] == r.status["me"]["id"] and node["version"] and isinstance(node["interfaces"], list) and "managed" in node
        f = {x["key"]: x for x in await r.call("settings")}
        assert {x["section"] for x in f.values()} >= {"Identity", "Network", "Propagation", "Messages", "Location", "Advanced", "Interface: Reticulum node"}
        assert f["share_location"]["value"] is False and f["telemetry_with_messages"]["value"] is False and f["allow_pipe_interface"]["value"] is False
        assert f["if.Reticulum node.target_port"]["value"] == port and f["if.Reticulum node.type"]["off"]
        done = await r.call("set_settings", values={"name": "Base", "announce_every_min": 60, "stamp_cost": 8, "telemetry_answer": "nobody", "sync_every_min": 5})
        assert "restart of the node" not in done and "stamp cost" in done
        f = {x["key"]: x for x in await r.call("settings")}
        assert (f["name"]["value"], f["announce_every_min"]["value"], f["stamp_cost"]["value"], f["telemetry_answer"]["value"], f["sync_every_min"]["value"]) == ("Base", 60, 8, "nobody", 5)
        for bad in ({"stamp_cost": 9}, {"announce_every_min": -1}, {"propagation_node": "xyz"}, {"if.Reticulum node.type": "x"}, {"nope": 1}):
            with pytest.raises(RadioError):
                await r.call("set_settings", values=bad)
        done = await r.call("set_settings", values={"if.Reticulum node.target_port": port + 1 if port < 65535 else port - 1})
        assert done[-1] == "restart of the node"
        await asyncio.sleep(4)
        for _ in range(300):                     # Loom restarts; the radio carries on with it
            await asyncio.sleep(0.2)
            try:
                f = {x["key"]: x for x in await r.call("settings")}
                break
            except RadioError:
                f = None
        assert f and f["if.Reticulum node.target_port"]["value"] != port and f["name"]["value"] == "Base"
        await r.stop()                               # (a coroutine: not awaited, nothing stopped and Loom outlived the test)
        # Loom was restarted in place; it must not outlive the radio (found by its data folder, unique to this test)
        mine = str(tmp_path / "me" / "loom")

        def looms():
            out = []
            for pid in (x for x in os.listdir("/proc") if x.isdigit()):
                try:
                    cmd = open("/proc/%s/cmdline" % pid, "rb").read().split(b"\0")
                    if b"meshfu_loom" in cmd and mine.encode() in cmd and open("/proc/%s/stat" % pid).read().rsplit(")", 1)[1].split()[0] != "Z":
                        out.append(pid)
                except OSError:
                    pass
            return out
        for _ in range(100):
            if not looms():
                break
            await asyncio.sleep(0.1)
        assert not looms(), "MeshFu Loom kept running after the radio stopped"

    asyncio.run(go())
