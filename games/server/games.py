"""Games over the mesh, as three plugins: tic-tac-toe, checkers and chess. Two nodes play by direct message.

Tic-tac-toe speaks what the Mesh-Tac-Toe app speaks (github.com/dev-specfive/Mesh-Tac-Toe, GPL-3.0, by SpecFive.com),
so a MeshFu player and a player on that app can play each other:

    invite                      ask for a game
    invite_accepted-X-O         yes: the one who says it plays X, and O moves first
    invite_rejected             no
    X:4                         X takes cell 4 (cells 0 to 8, left to right, top to bottom)
    playAgain-O-X               another game: the one who says it now plays O, and X moves first
    left_game                   leaving

The checkers and chess apps of the same maker have not published their formats, so those two games use MeshFu's own
lines, short enough for any mesh, and play only against another MeshFu:

    CHESS invite | CHESS yes w | CHESS no | CHESS bye        (yes names the side of the one who says it)
    CHESS 3 g1f3                move 3 of the game, in the notation chess programs use (from square, to square)
    CHESS = 3 <position>        the position after move 3, to put two boards that disagree back in step
    CHECKERS 1 11-15            the squares are numbered 1 to 32 as in printed checkers; a jump is 11x18, or 11x18x25

Every line here is sent because a person pressed something: nothing in this file transmits by itself. The rules of
chess come from the python-chess library when it is installed; checkers (American rules: dark moves first, a jump
must be taken) and tic-tac-toe are small enough to be written out here."""
import asyncio, json, re, time

try:
    import chess as _chess
except ImportError:                                 # the chess plugin says what to install; the other two work without it
    _chess = None

KINDS = {"tictactoe": "Tic-tac-toe", "checkers": "Checkers", "chess": "Chess"}
TAG = {"checkers": "CHECKERS", "chess": "CHESS"}
OWN = re.compile(r"^(CHECKERS|CHESS) (.{1,180})$")
LINES = ((0, 1, 2), (3, 4, 5), (6, 7, 8), (0, 3, 6), (1, 4, 7), (2, 5, 8), (0, 4, 8), (2, 4, 6))
INVITE_S = 15 * 60                                  # an invitation nobody answered is closed after this long


class GameError(Exception):
    pass


# ---- tic-tac-toe
class TicTacToe:
    sides, first = ("X", "O"), None                 # who moves first is said in the accept line

    @staticmethod
    def new():
        return "." * 9

    @staticmethod
    def legal(pos, side):
        return [str(i) for i, c in enumerate(pos) if c == "."]

    @staticmethod
    def play(pos, side, move):
        if move not in TicTacToe.legal(pos, side):
            raise GameError("That cell is taken.")
        i = int(move)
        return pos[:i] + side + pos[i + 1:]

    @staticmethod
    def result(pos, to_move):
        for a, b, c in LINES:
            if pos[a] != "." and pos[a] == pos[b] == pos[c]:
                return pos[a]
        return "draw" if "." not in pos else None

    @staticmethod
    def grid(pos):
        return [[("" if c == "." else c) for c in pos[r * 3:r * 3 + 3]] for r in range(3)]


# ---- checkers
def _rc(n):
    r = (n - 1) // 4
    return r, 2 * ((n - 1) % 4) + (1 if r % 2 == 0 else 0)


def _sq(r, c):
    return r * 4 + c // 2 + 1 if 0 <= r < 8 and 0 <= c < 8 and (r + c) % 2 == 1 else None


class Checkers:
    sides, first = ("b", "w"), "b"                  # dark (b) starts on squares 1 to 12 and moves first

    @staticmethod
    def new():
        return "b" * 12 + "." * 8 + "w" * 12

    @staticmethod
    def _dirs(piece):
        return ((1, -1), (1, 1), (-1, -1), (-1, 1)) if piece in "BW" else ((1, -1), (1, 1)) if piece == "b" else ((-1, -1), (-1, 1))

    @classmethod
    def _jumps(cls, pos, n, piece, taken):
        r, c = _rc(n)
        out = []
        for dr, dc in cls._dirs(piece):
            over, to = _sq(r + dr, c + dc), _sq(r + 2 * dr, c + 2 * dc)
            if over is None or to is None or over in taken or pos[to - 1] != "." or pos[over - 1] == "." or pos[over - 1].lower() == piece.lower():
                continue
            crowned = piece in "bw" and _rc(to)[0] == (7 if piece == "b" else 0)       # a man that reaches the far row stops there
            more = [] if crowned else cls._jumps(pos[:n - 1] + "." + pos[n:], to, piece, taken | {over})
            out += [[to] + m for m in more] or [[to]]
        return out

    @classmethod
    def legal(cls, pos, side):
        jumps, steps = [], []
        for n in range(1, 33):
            piece = pos[n - 1]
            if piece.lower() != side:
                continue
            jumps += ["x".join(str(s) for s in [n] + path) for path in cls._jumps(pos, n, piece, frozenset())]
            r, c = _rc(n)
            for dr, dc in cls._dirs(piece):
                to = _sq(r + dr, c + dc)
                if to is not None and pos[to - 1] == ".":
                    steps.append("%d-%d" % (n, to))
        return jumps or steps                       # a jump must be taken when there is one

    @classmethod
    def play(cls, pos, side, move):
        if move not in cls.legal(pos, side):
            raise GameError("That move is not allowed." + (" A jump must be taken." if any("x" in m for m in cls.legal(pos, side)) else ""))
        squares = [int(s) for s in re.split("[-x]", move)]
        b, piece = list(pos), pos[squares[0] - 1]
        b[squares[0] - 1] = "."
        if "x" in move:
            for a, z in zip(squares, squares[1:]):
                (ra, ca), (rz, cz) = _rc(a), _rc(z)
                b[_sq((ra + rz) // 2, (ca + cz) // 2) - 1] = "."
        if piece in "bw" and _rc(squares[-1])[0] == (7 if piece == "b" else 0):
            piece = piece.upper()
        b[squares[-1] - 1] = piece
        return "".join(b)

    @classmethod
    def result(cls, pos, to_move):
        return None if cls.legal(pos, to_move) else ("w" if to_move == "b" else "b")       # no piece or no move left: the other side wins

    @staticmethod
    def grid(pos):
        return [[(pos[_sq(r, c) - 1].replace(".", "") if _sq(r, c) else "") for c in range(8)] for r in range(8)]


# ---- chess (the rules are python-chess's)
class Chess:
    sides, first = ("w", "b"), "w"

    @staticmethod
    def _board(pos):
        if _chess is None:
            raise GameError("Chess needs the python-chess package on the server (pip install chess).")
        try:
            return _chess.Board(pos)
        except ValueError:
            raise GameError("That is not a chess position.")

    @staticmethod
    def new():
        return "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"

    @classmethod
    def legal(cls, pos, side):
        return sorted(m.uci() for m in cls._board(pos).legal_moves)

    @classmethod
    def play(cls, pos, side, move):
        b = cls._board(pos)
        try:
            m = _chess.Move.from_uci(str(move).lower())
        except ValueError:
            m = None
        if m is None or m not in b.legal_moves:
            raise GameError("That move is not allowed.")
        b.push(m)
        return b.fen()

    @classmethod
    def result(cls, pos, to_move):
        b = cls._board(pos)
        if b.is_checkmate():
            return "b" if b.turn else "w"
        return "draw" if b.is_stalemate() or b.is_insufficient_material() or b.is_seventyfive_moves() or b.is_fivefold_repetition() else None

    @staticmethod
    def grid(pos):
        rows = []
        for rank in pos.split(" ")[0].split("/"):
            row = []
            for ch in rank:
                row += [""] * int(ch) if ch.isdigit() else [ch]
            rows.append(row)
        return rows

    @classmethod
    def check(cls, pos):
        return bool(_chess) and cls._board(pos).is_check()


RULES = {"tictactoe": TicTacToe, "checkers": Checkers, "chess": Chess}


def other(kind, side):
    a, b = RULES[kind].sides
    return b if side == a else a


class Db:
    """The plugin's own database (ctx.db()), with the three calls the games use."""

    def __init__(self, conn):
        self.c = conn

    def one(self, sql, args=()):
        r = self.c.execute(sql, args).fetchone()
        return dict(r) if r else None

    def all(self, sql, args=()):
        return [dict(r) for r in self.c.execute(sql, args).fetchall()]

    def run(self, sql, args=()):
        return self.c.execute(sql, args)


SCHEMA = """CREATE TABLE IF NOT EXISTS games (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, radio_id TEXT NOT NULL, peer TEXT NOT NULL,
  status TEXT NOT NULL, side TEXT, state TEXT NOT NULL, note TEXT, who TEXT, t REAL NOT NULL, updated REAL NOT NULL);
CREATE INDEX IF NOT EXISTS games_kind ON games (kind, updated);"""


class Games:
    """send(radio, text, peer) is a coroutine; changed(kind) tells the page; on(kind) says whether a game is offered."""

    def __init__(self, db, send, changed, on=lambda kind: True):
        self.store, self._send_text, self._tell, self.on = db, send, changed, on
        for stmt in SCHEMA.split(";"):
            if stmt.strip():
                db.c.execute(stmt)

    # ---- reading
    def _row(self, gid, kind=None):
        r = self.store.one("SELECT * FROM games WHERE id=?", (gid,))
        if not r or (kind and r["kind"] != kind):
            raise GameError("That game no longer exists.")
        return r

    def view(self, r):
        s, rules = json.loads(r["state"]), RULES[r["kind"]]
        mine = r["status"] == "playing" and s.get("turn") == r["side"]
        out = dict(r, state=None, pos=s.get("pos"), turn=s.get("turn"), n=s.get("n", 0), last=s.get("last"), result=s.get("result"), my_turn=mine, legal=[], grid=[], check=False)
        del out["state"]
        try:
            if s.get("pos"):
                out["grid"] = rules.grid(s["pos"])
                out["legal"] = rules.legal(s["pos"], r["side"]) if mine else []
                out["check"] = r["kind"] == "chess" and r["status"] == "playing" and Chess.check(s["pos"])
        except GameError as e:
            out["note"] = str(e)
        return out

    def list(self, kind):
        self.store.run("UPDATE games SET status='over', note='The invitation was not answered.' WHERE status IN ('invited_out','invited_in') AND updated<?", (time.time() - INVITE_S,))
        return [self.view(r) for r in self.store.all("SELECT * FROM games WHERE kind=? ORDER BY status='over', updated DESC LIMIT 60", (kind,))]

    def _between(self, kind, radio_id, peer):
        return self.store.one("SELECT * FROM games WHERE kind=? AND radio_id=? AND peer=? AND status!='over' ORDER BY id DESC LIMIT 1", (kind, radio_id, peer))

    def _save(self, gid, status=None, side=None, state=None, note=""):
        r = self._row(gid)
        self.store.run("UPDATE games SET status=?, side=?, state=?, note=?, updated=? WHERE id=?",
                        (status or r["status"], side if side is not None else r["side"], json.dumps(state) if state is not None else r["state"], note, time.time(), gid))
        self._changed(r["kind"])
        return self.view(self._row(gid))

    def _changed(self, kind):
        self._tell(kind)

    def _new(self, kind, radio_id, peer, status, who=""):
        self.store.run("UPDATE games SET status='over', note='Replaced by a new game.' WHERE kind=? AND radio_id=? AND peer=? AND status!='over'", (kind, radio_id, peer))
        now = time.time()
        cur = self.store.run("INSERT INTO games (kind, radio_id, peer, status, side, state, note, who, t, updated) VALUES (?,?,?,?,?,?,?,?,?,?)",
                              (kind, radio_id, peer, status, "", json.dumps({}), "", who, now, now))
        self._changed(kind)
        return cur.lastrowid

    @staticmethod
    def _start(kind, first):
        return {"pos": RULES[kind].new(), "turn": first, "n": 0, "last": None, "result": None}

    async def _send(self, r, text):
        await self._send_text(r["radio_id"], text, r["peer"])

    def _line(self, kind, words):
        return "%s %s" % (TAG[kind], words)

    # ---- what a person does on the page
    async def invite(self, kind, radio_id, peer, who):
        if kind not in KINDS or not peer:
            raise GameError("Choose a node to play against.")
        if kind == "chess":
            Chess._board(Chess.new())               # say now, not at the first move, that the rules library is missing
        # sent first: a refused send (over the limit, radio not connected) leaves no invitation shown as sent, and the game
        # already going with that node stays as it was
        await self._send({"radio_id": radio_id, "peer": str(peer)}, "invite" if kind == "tictactoe" else self._line(kind, "invite"))
        gid = self._new(kind, radio_id, str(peer), "invited_out", who)
        return self.view(self._row(gid))

    async def answer(self, gid, kind, yes, side=None, first=None):
        r = self._row(gid, kind)
        if r["status"] != "invited_in":
            raise GameError("There is no invitation to answer.")
        if not yes:
            await self._send(r, "invite_rejected" if kind == "tictactoe" else self._line(kind, "no"))
            return self._save(gid, "over", note="You declined.")
        rules = RULES[kind]
        side = side if side in rules.sides else rules.sides[int(time.time() * 1000) % 2]
        first = rules.first or (first if first in rules.sides else rules.sides[int(time.time() * 977) % 2])
        await self._send(r, "invite_accepted-%s-%s" % (side, first) if kind == "tictactoe" else self._line(kind, "yes " + side))
        return self._save(gid, "playing", side, self._start(kind, first))

    async def move(self, gid, kind, move):
        r, rules = self._row(gid, kind), RULES[kind]
        s = json.loads(r["state"])
        if r["status"] != "playing" or s.get("turn") != r["side"]:
            raise GameError("It is not your move.")
        move = str(move or "").strip()
        pos = rules.play(s["pos"], r["side"], move)
        s = {"pos": pos, "turn": other(kind, r["side"]), "n": s.get("n", 0) + 1, "last": move, "result": None}
        s["result"] = rules.result(pos, s["turn"])
        await self._send(r, "%s:%s" % (r["side"], move) if kind == "tictactoe" else self._line(kind, "%d %s" % (s["n"], move)))
        return self._save(gid, "over" if s["result"] else "playing", state=s)

    async def leave(self, gid, kind):
        r = self._row(gid, kind)
        if r["status"] != "over":                   # sent to the other player only; the app it copies announces this on the public channel, which MeshFu does not do
            await self._send(r, "left_game" if kind == "tictactoe" else self._line(kind, "bye"))
        return self._save(gid, "over", note="You left the game.")

    async def again(self, gid, kind):
        """Tic-tac-toe only: the same two play again with the marks swapped; the other one moves first."""
        r = self._row(gid, kind)
        if kind != "tictactoe" or r["status"] != "over" or not r["side"]:
            raise GameError("A new game can be offered once this one is over.")
        side = other(kind, r["side"])
        first = other(kind, side)
        await self._send(r, "playAgain-%s-%s" % (side, first))    # first: a refused send leaves no empty game behind
        new = self._new(kind, r["radio_id"], r["peer"], "playing", r["who"])
        return self._save(new, "playing", side, self._start(kind, first))

    async def sync(self, gid, kind):
        """Checkers and chess: send the position as this side has it, so the other board can take it over."""
        r = self._row(gid, kind)
        s = json.loads(r["state"])
        if kind == "tictactoe" or r["status"] != "playing":
            raise GameError("There is no position to send.")
        await self._send(r, self._line(kind, "= %d %s" % (s["n"], s["pos"] if kind == "chess" else "%s/%s" % (s["pos"], s["turn"]))))
        return self._save(gid, note="Position sent.")

    def remove(self, gid, kind):
        r = self._row(gid, kind)
        if r["status"] != "over":
            raise GameError("Leave the game first.")
        self.store.run("DELETE FROM games WHERE id=?", (gid,))
        self._changed(kind)

    # ---- what arrives from the other player
    def _on_event(self, radio_id, kind, m):
        if kind != "message" or not m or m.get("direction") != "rx" or m.get("emoji") or not m.get("from_id"):
            return
        text = (m.get("text") or "").strip()
        try:
            own = OWN.match(text)
            if own and m.get("peer"):
                game = "chess" if own.group(1) == "CHESS" else "checkers"
                if self.on(game):
                    self._heard_own(game, radio_id, m["from_id"], own.group(2).strip())
            elif self.on("tictactoe") and (m.get("peer") or text.lower() == "left_game"):
                self._heard_ttt(radio_id, m["from_id"], text)
        except GameError:
            pass
        except Exception:
            pass                                    # a line that cannot be read is somebody's ordinary message

    def _apply(self, r, s, side, move):
        rules, kind = RULES[r["kind"]], r["kind"]
        pos = rules.play(s["pos"], side, move)
        s = {"pos": pos, "turn": other(kind, side), "n": s.get("n", 0) + 1, "last": move, "result": None}
        s["result"] = rules.result(pos, s["turn"])
        self._save(r["id"], "over" if s["result"] else "playing", state=s)

    def _heard_ttt(self, radio_id, peer, text):
        low, kind = text.lower(), "tictactoe"
        r = self._between(kind, radio_id, peer)
        if low == "invite":
            if not r or r["status"] != "playing":
                self._new(kind, radio_id, peer, "invited_in")
        elif low == "invite_rejected":
            if r and r["status"] == "invited_out":
                self._save(r["id"], "over", note="The invitation was declined.")
        elif low == "left_game":
            if r:
                self._save(r["id"], "over", note="The other player left.")
        elif low.startswith("invite_accepted") or text.startswith("playAgain"):
            parts = text.split("-")
            if len(parts) != 3 or parts[1].upper() not in ("X", "O") or parts[2].upper() not in ("X", "O"):
                return
            theirs, first = parts[1].upper(), parts[2].upper()
            if low.startswith("invite_accepted"):
                if r and r["status"] == "invited_out":
                    self._save(r["id"], "playing", other(kind, theirs), self._start(kind, first))
            else:
                last = self.store.one("SELECT * FROM games WHERE kind=? AND radio_id=? AND peer=? ORDER BY id DESC LIMIT 1", (kind, radio_id, peer))
                if last and last["side"]:           # only someone we have played may start the next game without asking
                    self._save(self._new(kind, radio_id, peer, "playing", last["who"]), "playing", other(kind, theirs), self._start(kind, first))
        elif re.fullmatch(r"[XOxo]:[0-8]", text) and r and r["status"] == "playing":
            s, side = json.loads(r["state"]), text[0].upper()
            if side == r["side"] or s.get("turn") != side:
                return                              # our own mark, or the same move heard twice
            try:
                self._apply(r, s, side, text[2])
            except GameError:                       # a cell already taken here: a move was lost or came out of order
                self._save(r["id"], note="The other player marked a square this board already has (%s). The two boards are out of step." % text[2])

    def _heard_own(self, kind, radio_id, peer, words):
        r, low = self._between(kind, radio_id, peer), words.lower()
        if low == "invite":
            if not r or r["status"] != "playing":
                self._new(kind, radio_id, peer, "invited_in")
        elif low == "no":
            if r and r["status"] == "invited_out":
                self._save(r["id"], "over", note="The invitation was declined.")
        elif low == "bye":
            if r:
                self._save(r["id"], "over", note="The other player left.")
        elif low.startswith("yes "):
            theirs = low[4:].strip()
            if r and r["status"] == "invited_out" and theirs in RULES[kind].sides:
                self._save(r["id"], "playing", other(kind, theirs), self._start(kind, RULES[kind].first))
        elif not r or r["status"] != "playing":
            return
        elif words.startswith("= "):
            _, n, pos = (words.split(" ", 2) + ["", ""])[:3]
            s, turn = json.loads(r["state"]), None
            if kind == "chess":
                turn = "w" if Chess._board(pos).turn else "b"
            elif re.fullmatch(r"[bBwW.]{32}/[bw]", pos):
                pos, turn = pos.split("/")
            if turn and n.isdigit():
                s = {"pos": pos, "turn": turn, "n": int(n), "last": s.get("last"), "result": RULES[kind].result(pos, turn)}
                self._save(r["id"], "over" if s["result"] else "playing", state=s, note="The other player sent the position; this board now matches it.")
        else:
            n, _, move = words.partition(" ")
            s = json.loads(r["state"])
            if not n.isdigit() or int(n) <= s.get("n", 0):
                return                              # a move already played, heard again
            if int(n) != s.get("n", 0) + 1 or s.get("turn") == r["side"]:
                self._save(r["id"], note="The two boards are out of step (a move was lost). One player should send the position.")
                return
            try:
                self._apply(r, s, other(kind, r["side"]), move.strip())
            except GameError:
                self._save(r["id"], note="The other player sent a move this board does not allow (%s). One player should send the position." % move.strip()[:12])
