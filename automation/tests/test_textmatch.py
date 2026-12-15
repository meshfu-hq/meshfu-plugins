"""What "Containing" means in a message rule (server/textmatch.py): exact text (rules saved before the modes), words
and "quoted phrases" with OR and -not, and regular expressions whose captures reach the rule's text; patterns that can
stall are refused."""
import importlib.util, os

import pytest

_spec = importlib.util.spec_from_file_location("automation_textmatch", os.path.join(os.path.dirname(__file__), "..", "server", "textmatch.py"))
_tm = importlib.util.module_from_spec(_spec); _spec.loader.exec_module(_tm)
MatchError, Matcher = _tm.MatchError, _tm.Matcher


def fires(mode, rule, text):
    return Matcher(mode, rule).match(text) is not None


def test_exact_text_is_as_before():
    assert fires("text", "need water", "We NEED WATER at camp")
    assert not fires("text", "need water", "need some water")
    assert fires("text", "sos", "sosa")                                  # a plain contains-match, as it always was
    assert fires("text", "", "anything")


@pytest.mark.parametrize("rule,text,want", [
    ("water food", "food and water here", True),                       # every word, any order
    ("water food", "only water", False),
    ('"need water"', "we need water now", True),                       # a phrase
    ('"need water"', "need some water", False),
    ("water OR food", "out of food", True),                            # either group
    ("water OR food", "out of fuel", False),
    ("help -test", "help at the bridge", True),                        # but not with
    ("help -test", "help, this is a test", False),
    ('help -"radio check"', "help radio check please", False),
    ("sos", "sosa", False),                                            # whole words
    ("sos", "SOS!", True),
    ("#help", "please #help", True),                                   # an edge that is not a letter matches anywhere
    ('"Check In" OR checkin', "CHECKIN from Ann", True),
])
def test_words_and_phrases(rule, text, want):
    assert fires("words", rule, text) is want


def test_patterns_and_what_they_capture():
    m = Matcher("regex", r"/^WX (\w+)/")
    assert m.match("wx Barre") == {"match": "wx Barre", "1": "Barre"}       # capitals ignored, groups given
    assert m.match("the wx Barre") is None
    named = Matcher("regex", r"(?P<place>\w+) needs (?P<what>\w+)").match("Camp needs water")
    assert named["place"] == "Camp" and named["what"] == "water" and named["1"] == "Camp"
    assert Matcher("regex", "^check ?in$").match("CHECK IN") == {"match": "CHECK IN"}


@pytest.mark.parametrize("bad", ["(a+)+$", r"(\w*)*x", "([a-z]+){2,}", "(unclosed", "a{2"])
def test_patterns_that_could_stall_or_do_not_compile_are_refused(bad):
    if bad == "a{2":                                                       # Python reads this as plain text: allowed
        Matcher("regex", bad)
        return
    with pytest.raises(MatchError):
        Matcher("regex", bad)


def test_long_messages_are_capped_for_patterns():
    assert Matcher("regex", "end$").match("x" * 5000 + "end") is None        # only the first 1000 characters are looked at
