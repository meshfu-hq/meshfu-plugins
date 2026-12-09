"""The IRC gateway plugin: rooms, sign-in through MeshFu (with its limit on wrong passwords), sending in the
person's own name, viewers who read only."""
import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config

H = {"Authorization": "Bearer tok"}


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c0:          # switched on, then MeshFu restarted
        assert c0.put("/api/plugins/v2/irc", json={"enabled": True, "optional": ["messages:send?rate=lora:6/h,hf:3/h,ip:60/h,other:10/h&per=account"]}, headers=H).json()["enabled"]
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        yield c


def test_irc_gateway_for_chat_apps(client):
    import socket, time as T
    rid = client.post("/api/radios", json={"protocol": "demo", "conn": "x", "options": {"period": 3600}}, headers=H).json()["id"]
    end = T.time() + 10
    while len(client.get("/api/radios/%s/nodes" % rid, headers=H).json()) < 5 and T.time() < end:
        T.sleep(0.05)
    client.post("/api/accounts", json={"name": "amy", "role": "operator", "password": "a long password"}, headers=H)
    client.post("/api/accounts", json={"name": "vic", "role": "viewer", "password": "another password"}, headers=H)
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    assert client.put("/api/irc", json={"on": True, "port": 80}, headers=H).status_code == 400
    v = client.put("/api/irc", json={"on": True, "port": port}, headers=H).json()
    assert "Listening" in v["note"] and v["rooms"] and v["rooms"][0].startswith("#%s-0" % rid)
    room = v["rooms"][0]

    def talk(nick, pw):
        c = socket.create_connection(("127.0.0.1", port), timeout=5); c.settimeout(1.5)
        c.sendall(("CAP LS 302\r\nPASS %s\r\nNICK %s\r\nUSER %s 0 * :x\r\n" % (pw, nick, nick)).encode())
        return c

    def read(c, until, wait=6):
        got, end = b"", T.time() + wait
        while until.encode() not in got and T.time() < end:
            try:
                got += c.recv(65536)
            except socket.timeout:
                pass
        return got.decode("utf-8", "replace")
    bad = talk("amy", "wrong"); assert " 464 " in read(bad, " 464 "); bad.close()
    a = talk("amy", "a long password")
    assert " 001 amy " in read(a, " 376 ")
    a.sendall(b"LIST\r\n"); assert room in read(a, " 323 ")
    a.sendall(("JOIN %s\r\n" % room).encode()); names = read(a, " 366 ")
    assert " 353 " in names and "Alpha" in names and "amy" in names
    a.sendall(("PRIVMSG %s :hello mesh from a chat app\r\n" % room).encode())
    end = T.time() + 8
    sent = lambda: [m for m in client.get("/api/radios/%s/messages" % rid, headers=H).json() if m.get("text") == "hello mesh from a chat app"]
    while not sent() and T.time() < end:
        T.sleep(0.1)
    assert sent() and sent()[0]["direction"] == "tx" and sent()[0]["channel"] == 0
    # what the mesh says appears in the room, said by the node; a direct message arrives as a private message
    irc = client.app.state.phost.ctxs["irc"].irc
    irc._on_event(rid, "message", {"id": 9001, "direction": "rx", "channel": 0, "peer": None, "from_id": "!demo0002", "from_name": "Bravo", "text": "copy that"})
    assert ":Bravo!node@mesh PRIVMSG %s :copy that" % room in read(a, "copy that")
    irc._on_event(rid, "message", {"id": 9002, "direction": "rx", "channel": 0, "peer": "!demo0003", "from_id": "!demo0003", "from_name": "Charlie", "text": "just for you"})
    assert ":Charlie!node@mesh PRIVMSG amy :just for you" in read(a, "just for you")
    a.sendall(b"PRIVMSG Charlie :and back to you\r\nPRIVMSG Nobody :x\r\n"); assert " 401 " in read(a, " 401 ")
    end = T.time() + 8
    dm = lambda: [m for m in client.get("/api/radios/%s/messages?peer=!demo0003" % rid, headers=H).json() if m.get("text") == "and back to you"]
    while not dm() and T.time() < end:
        T.sleep(0.1)
    assert dm() and dm()[0]["peer"] == "!demo0003"
    assert client.get("/api/irc", headers=H).json()["people"] == ["amy"]
    b = talk("vic", "another password"); read(b, " 376 ")
    b.sendall(("JOIN %s\r\nPRIVMSG %s :should not go\r\n" % (room, room)).encode()); assert "read but not send" in read(b, "not send")
    a.close(); b.close()
    client.put("/api/irc", json={"on": False}, headers=H)


def test_wrong_passwords_are_limited_as_on_the_page(client):
    import socket, time as T
    client.post("/api/accounts", json={"name": "amy", "role": "operator", "password": "a long password"}, headers=H)
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    client.put("/api/irc", json={"on": True, "port": port}, headers=H)

    def attempt(pw):
        c = socket.create_connection(("127.0.0.1", port), timeout=5); c.settimeout(2)
        c.sendall(("PASS %s\r\nNICK amy\r\nUSER amy 0 * :x\r\n" % pw).encode())
        got, end = b"", T.time() + 5
        while b" 464 " not in got and b" 001 " not in got and T.time() < end:
            try:
                got += c.recv(4096)
            except socket.timeout:
                pass
        c.close()
        return got.decode()
    for _ in range(5):
        assert " 464 " in attempt("wrong")
    assert " 464 " in attempt("a long password")                   # locked for ten minutes, here and on the page
    assert client.post("/api/login", json={"name": "amy", "password": "a long password"}).status_code == 401
