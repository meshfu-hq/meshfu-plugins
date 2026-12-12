import time

import pytest
from fastapi.testclient import TestClient
from meshfu.api.app import create_app
from meshfu.config import Config
from conftest import plugin_module
_G = plugin_module("games", "games")
Checkers, Chess, TicTacToe = _G.Checkers, _G.Chess, _G.TicTacToe

H = {"Authorization": "Bearer tok"}
KINDS = ("tictactoe", "checkers", "chess")


def make(path):
    with TestClient(create_app(Config(data_dir=str(path), demo=True, token="tok"))) as c0:      # switched on, then MeshFu restarted
        assert c0.put("/api/plugins/v2/games", json={"enabled": True}, headers=H).json()["enabled"]
    c = TestClient(create_app(Config(data_dir=str(path), demo=True, token="tok")))
    c.__enter__()
    rid = c.post("/api/radios", json={"protocol": "demo", "conn": "x", "options": {"period": 3600}}, headers=H).json()["id"]
    for _ in range(100):
        if (c.app.state.host.get(rid).status or {}).get("state") == "connected":
            break
        time.sleep(0.1)
    return c, rid


@pytest.fixture
def pair(tmp_path):
    a, b = make(tmp_path / "a"), make(tmp_path / "b")
    yield a, b
    a[0].__exit__(None, None, None)
    b[0].__exit__(None, None, None)


def dm(c, rid, src, text):
    c.app.state.radios.record(rid, {"t": time.time(), "dir": "rx", "src": src, "dst": "!me", "kind": "text",
                                    "facts": [{"fact": "message", "direction": "rx", "channel": None, "peer": src, "from_id": src, "from_name": src, "text": text}]})


class Wire:
    """Carries what one side sent as direct messages to the other, as the mesh would."""
    def __init__(self, a, b):
        self.a, self.b, self.seen, self.lines = a, b, {id(a[0]): 0, id(b[0]): 0}, []

    def carry(self):
        for (src, rid), (dst, drid), me, them in ((self.a, self.b, "!A", "!B"), (self.b, self.a, "!B", "!A")):
            rows = src.app.state.store._all("SELECT id, text FROM messages WHERE direction='tx' AND peer=? AND id>? ORDER BY id", (them, self.seen[id(src)]))
            for r in rows:
                self.seen[id(src)] = r["id"]
                self.lines.append(r["text"])
                dm(dst, drid, me, r["text"])


def act(c, kind, gid, action, **body):
    r = c.post("/api/games/%s/%d/%s" % (kind, gid, action), json=body, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def game(c, kind):
    return c.get("/api/games/%s" % kind, headers=H).json()[0]


def start(pair, kind, **accept):
    (a, ra), (b, rb) = pair
    w = Wire(pair[0], pair[1])
    g = a.post("/api/games/%s" % kind, json={"radio": ra, "peer": "!B"}, headers=H).json()
    assert g["status"] == "invited_out"
    w.carry()
    gb = game(b, kind)
    assert gb["status"] == "invited_in" and gb["peer"] == "!A"
    act(b, kind, gb["id"], "accept", **accept)
    w.carry()
    return a, b, w, g["id"], gb["id"]


def test_tictactoe_speaks_mesh_tac_toe(pair):
    a, b, w, ga, gb = start(pair, "tictactoe", side="O", first="X")
    assert w.lines == ["invite", "invite_accepted-O-X"]
    assert game(a, "tictactoe")["side"] == "X" and game(a, "tictactoe")["my_turn"] and not game(b, "tictactoe")["my_turn"]
    for who, gid, cell in ((a, ga, 4), (b, gb, 0), (a, ga, 3), (b, gb, 1), (a, ga, 5)):
        act(who, "tictactoe", gid, "move", move=str(cell))
        w.carry()
    assert w.lines[2:] == ["X:4", "O:0", "X:3", "O:1", "X:5"]
    assert game(a, "tictactoe")["result"] == "X" and game(b, "tictactoe")["result"] == "X" and game(b, "tictactoe")["status"] == "over"
    assert b.post("/api/games/tictactoe/%d/move" % gb, json={"move": "8"}, headers=H).status_code == 400
    act(a, "tictactoe", ga, "again")
    w.carry()
    assert w.lines[-1] == "playAgain-O-X"
    na, nb = game(a, "tictactoe"), game(b, "tictactoe")
    assert (na["side"], nb["side"], na["my_turn"], nb["my_turn"]) == ("O", "X", False, True)
    act(b, "tictactoe", nb["id"], "leave")
    w.carry()
    assert w.lines[-1] == "left_game" and game(a, "tictactoe")["status"] == "over"


def test_tictactoe_from_the_app_side(pair):
    (a, ra), _ = pair
    dm(a, ra, "!app", "Invite")
    g = game(a, "tictactoe")
    act(a, "tictactoe", g["id"], "decline")
    assert a.app.state.store._one("SELECT text FROM messages WHERE direction='tx' ORDER BY id DESC")["text"] == "invite_rejected"
    dm(a, ra, "!app", "X:4")                                              # a move with no game is ignored
    dm(a, ra, "!stranger", "playAgain-X-O")                               # and nobody starts a game without having played
    assert all(x["status"] == "over" for x in a.get("/api/games/tictactoe", headers=H).json())


def test_checkers_rules():
    pos = Checkers.new()
    assert Checkers.legal(pos, "b") == ["9-13", "9-14", "10-14", "10-15", "11-15", "11-16", "12-16"]
    pos = Checkers.play(pos, "b", "11-15")
    pos = Checkers.play(pos, "w", "22-18")
    assert Checkers.legal(pos, "b") == ["15x22"]                          # a jump must be taken
    with pytest.raises(Exception):
        Checkers.play(pos, "b", "9-13")
    pos = Checkers.play(pos, "b", "15x22")
    assert pos[17] == "." and pos[21] == "b"
    double = list("." * 32)
    double[10], double[14], double[22] = "b", "w", "w"                    # dark on 11, light on 15 and 23
    assert Checkers.legal("".join(double), "b") == ["11x18x27"]
    crown = list("." * 32)
    crown[25], crown[0] = "b", "w"                                        # dark on 26 steps to the far row and is crowned
    assert Checkers.play("".join(crown), "b", "26-30")[29] == "B"
    assert Checkers.result("b" + "." * 31, "w") == "b"                    # no piece left: the other side wins


def test_checkers_and_chess_between_two(pair):
    a, b, w, ga, gb = start(pair, "checkers")
    side_a = game(a, "checkers")["side"]
    first, fid, second, sid = (a, ga, b, gb) if side_a == "b" else (b, gb, a, ga)
    act(first, "checkers", fid, "move", move="11-15")
    w.carry()
    act(second, "checkers", sid, "move", move="22-18")
    w.carry()
    assert game(first, "checkers")["legal"] == ["15x22"] and "CHECKERS 2 22-18" in w.lines
    assert first.post("/api/games/checkers/%d/move" % fid, json={"move": "9-13"}, headers=H).status_code == 400
    # a lost move puts the boards out of step; sending the position repairs it
    act(first, "checkers", fid, "move", move="15x22")
    w.seen[id(first)] = first.app.state.store._one("SELECT MAX(id) AS n FROM messages")["n"]
    assert game(second, "checkers")["n"] == 2
    act(first, "checkers", fid, "sync")
    w.carry()
    assert game(second, "checkers")["n"] == 3 and game(second, "checkers")["pos"] == game(first, "checkers")["pos"] and game(second, "checkers")["my_turn"]


def test_chess_to_mate(pair):
    a, b, w, ga, gb = start(pair, "chess", side="b")
    assert w.lines == ["CHESS invite", "CHESS yes b"] and game(a, "chess")["side"] == "w"
    for who, gid, mv in ((a, ga, "f2f3"), (b, gb, "e7e5"), (a, ga, "g2g4"), (b, gb, "d8h4")):
        act(who, "chess", gid, "move", move=mv)
        w.carry()
    assert w.lines[-1] == "CHESS 4 d8h4"
    ea, eb = game(a, "chess"), game(b, "chess")
    assert ea["status"] == eb["status"] == "over" and ea["result"] == eb["result"] == "b" and ea["pos"] == eb["pos"]
    assert Chess.grid(Chess.new())[0][4] == "k" and len(Chess.legal(Chess.new(), "w")) == 20
    assert a.post("/api/games/chess/%d/move" % ga, json={"move": "e2e4"}, headers=H).status_code == 400
    assert TicTacToe.result("XXX......", "O") == "X" and TicTacToe.result("XOXXOOOXX", "O") == "draw"


def test_off_until_switched_on(tmp_path):
    with TestClient(create_app(Config(data_dir=str(tmp_path), demo=True, token="tok"))) as c:
        rid = c.post("/api/radios", json={"protocol": "demo", "conn": "x", "options": {"period": 3600}}, headers=H).json()["id"]
        dm(c, rid, "!app", "invite")
        assert "games" not in c.app.state.phost.ctxs            # off: nothing of it runs


def _bare():
    import asyncio, sqlite3
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.row_factory = sqlite3.Row
    sent, refuse = [], {"on": False}

    async def send(radio, text, peer):
        if refuse["on"]:
            raise RuntimeError("Over the limit.")
        sent.append(text)
    return _G.Games(_G.Db(conn), send, lambda kind: None), sent, refuse, asyncio.run


def test_a_refused_send_leaves_no_broken_game_or_invitation():
    g, sent, refuse, run = _bare()
    refuse["on"] = True
    with pytest.raises(RuntimeError):
        run(g.invite("tictactoe", "r1", "!B", "amy"))
    assert g.list("tictactoe") == []                                              # no invitation shown as sent
    refuse["on"] = False
    gid = run(g.invite("tictactoe", "r1", "!B", "amy"))["id"]
    g._heard_ttt("r1", "!B", "invite_accepted-O-X")
    run(g.leave(gid, "tictactoe"))
    refuse["on"] = True
    with pytest.raises(RuntimeError):
        run(g.again(gid, "tictactoe"))
    assert [x["status"] for x in g.list("tictactoe")] == ["over"]                 # no empty "playing" game left behind


def test_a_tictactoe_move_this_board_refuses_is_said():
    g, sent, refuse, run = _bare()
    gid = run(g.invite("tictactoe", "r1", "!B", "amy"))["id"]
    g._heard_ttt("r1", "!B", "invite_accepted-O-X")                              # they are O, X (we) move first
    run(g.move(gid, "tictactoe", "4"))
    g._heard_ttt("r1", "!B", "O:4")                                               # the square we just took
    r = next(x for x in g.list("tictactoe") if x["id"] == gid)
    assert "out of step" in r["note"] and r["status"] == "playing"
