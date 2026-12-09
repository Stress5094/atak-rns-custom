"""Names for nodes: what a person types, and what everyone else sees.

A node has a NAME that a person can choose, and an ID that the app makes up
(six hex characters, stable for the life of the node). Teammates see both,
name first: "Alex Pixel · a1b2c3". Two phones of one model, or two trackers
somebody named alike, are then still two different entries.

THE ID IS ADDED WHERE A NAME IS SHOWN, never stored inside the name and never
sent inside the beacon. Stored in the name it would go stale the day a node
takes a new ID (a wiped tracker does), and sent in the beacon it would cost
airtime on every beacon to repeat what the envelope already carries as the
authenticated origin. Added at the point of display, it is always the ID the
frame really came from.

Pure, with no Android and no RNS, so every rule here is a plain unit test. The
Kotlin side keeps the chosen name and hands it to Python; Python cleans it
here, once, so the app and the beacon cannot disagree about what it says.
"""

import re
import secrets

# Between a name and its id. A middle dot cannot be typed on a phone keyboard
# by accident and does not appear in the names people choose.
SEP = " · "

# What a phone's beacon can carry (rns_bridge._BEACON_NAME_MAX_B). The field
# in the app holds no more than this, so the name a person types is the name
# teammates see, not a cut-down version of it.
MAX_NAME_BYTES = 16

# A tracker's firmware keeps its node name in 32 bytes, NUL included.
MAX_TRACKER_NAME_BYTES = 31

TRACKER_SUFFIX = "trkr"

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SPACES = re.compile(r"\s+")


def clean(name, max_bytes=MAX_NAME_BYTES):
    """What a node actually calls itself: control characters removed, runs of
    space collapsed, ends trimmed, and cut to `max_bytes` of UTF-8 without
    splitting a character."""
    s = _CONTROL.sub(" ", str(name if name is not None else ""))
    s = _SPACES.sub(" ", s).strip()
    while len(s.encode("utf-8")) > max_bytes:
        s = s[:-1]
    return s.rstrip()


def with_id(name, node_id):
    """The name with the node id after it, for display.

    No name: the id alone. A name that already ends in the id (somebody typed
    it, or an older build put it there) is left as it is rather than showing
    the id twice.
    """
    node_id = (node_id or "").strip()
    name = clean(name, max_bytes=MAX_TRACKER_NAME_BYTES)
    if not name:
        return node_id
    if not node_id:
        return name
    low, ident = name.lower(), node_id.lower()
    if low == ident or re.search(r"(^|[^0-9a-z])" + re.escape(ident) + r"$", low):
        return name
    return name + SEP + node_id


def phone_label(name, node_id):
    """What teammates will see for a phone with this typed name: the name as a
    beacon will carry it, then the id. For the rename box's preview."""
    return with_id(clean(name), node_id)


def tracker_name(words=None, choice=secrets.choice):
    """A name for a new tracker: one everyday word, then "trkr", as in
    "maple-trkr". `words` defaults to the passphrase word list's short plain
    words; `choice` is injectable so a test can pin the draw."""
    if words is None:
        import passphrase_gen
        words = [w for w in passphrase_gen.WORDS if w.isalpha() and 3 <= len(w) <= 5]
    return "%s-%s" % (choice(words), TRACKER_SUFFIX)
