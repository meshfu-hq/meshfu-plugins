"""What "Containing" means in a message rule: one of three modes.

  text    the exact text anywhere in the message, capitals ignored (rules saved before the modes keep this)
  words   words and "quoted phrases": every one must be in the message, as whole words, in any order; OR between
          groups (either group will do); -word or -"phrase" must not be there. Capitals ignored.
            water food            both words           "need water"        that phrase
            water OR food         either               help -test          help, but not with test
  regex   a regular expression (Python's), capitals ignored; may be written between slashes, /^CHECK ?IN\\b/. What
          it captures is given to the rule's text: {match} the whole match, {1} {2}… the groups, and named groups by
          name. Patterns are kept short, the text looked at is capped, and the nested repeats that can stall a
          regular expression on a long message ((a+)+, (\\w*)*…) are refused when the rule is saved.
"""
import re

MODES = ("text", "words", "regex")
MOST = 200                       # characters in "Containing"
TEXT_MOST = 1000                 # characters of a message a pattern looks at
# a group that holds a repeat, itself repeated: the shape of patterns that can take very long on some texts
NESTED = re.compile(r"\((?:[^()\\]|\\.)*(?:[+*]|\{\d*,?\d*\})\??\)\s*(?:[+*]|\{\d*,?\d*\})")


class MatchError(ValueError):
    pass


def _strip_slashes(p):
    m = re.fullmatch(r"/(.*)/[a-z]*", p, re.S)
    return m.group(1) if m else p


def _term(t):
    """A word or phrase as a whole-word, capitals-ignored pattern (edges that are not letters match anywhere)."""
    e = re.escape(t)
    left = r"(?<!\w)" if re.match(r"\w", t) else ""
    right = r"(?!\w)" if re.search(r"\w$", t) else ""
    return re.compile(left + e + right, re.I)


def _parse_words(s):
    """[[(positive terms), ...] per OR group], [negative terms]."""
    tokens = re.findall(r'-?"[^"]*"|\S+', s)
    groups, neg, cur = [], [], []
    for tok in tokens:
        if tok == "OR":
            if cur:
                groups.append(cur)
            cur = []
            continue
        minus = tok.startswith("-") and len(tok) > 1
        if minus:
            tok = tok[1:]
        if tok.startswith('"') and tok.endswith('"') and len(tok) >= 2:
            tok = tok[1:-1]
        tok = " ".join(tok.split())
        if not tok:
            continue
        (neg if minus else cur).append(tok)
    if cur:
        groups.append(cur)
    return groups, neg


class Matcher:
    def __init__(self, mode, text):
        self.mode = mode if mode in MODES else "text"
        self.text = str(text or "").strip()[:MOST]
        if self.mode == "regex":
            pat = _strip_slashes(self.text)
            if NESTED.search(pat):
                raise MatchError("That pattern repeats a group that itself repeats, such as (a+)+, which can take very long on some messages. Write it without the outer repeat.")
            try:
                self.rx = re.compile(pat, re.I)
            except re.error as e:
                raise MatchError("That pattern is not a valid regular expression: %s." % e)
        elif self.mode == "words":
            groups, neg = _parse_words(self.text)
            self.groups = [[_term(t) for t in g] for g in groups]
            self.neg = [_term(t) for t in neg]

    def match(self, message):
        """None if the rule does not fire for this message, else what it captured (empty for text and words)."""
        if not self.text:
            return {}
        msg = str(message or "")
        if self.mode == "text":
            return {} if self.text.lower() in msg.lower() else None
        if self.mode == "words":
            if any(n.search(msg) for n in self.neg):
                return None
            if not self.groups:
                return {}
            return {} if any(all(t.search(msg) for t in g) for g in self.groups) else None
        m = self.rx.search(msg[:TEXT_MOST])
        if not m:
            return None
        out = {"match": m.group(0)}
        for i, g in enumerate(m.groups(), 1):
            if i > 9:
                break
            out[str(i)] = g or ""
        for k, v in m.groupdict().items():
            out[k] = v or ""
        return out
