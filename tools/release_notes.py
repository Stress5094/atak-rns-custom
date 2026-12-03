#!/usr/bin/env python3
"""Print the CHANGELOG.md section for one release tag.

The release workflow uses this to make the written notes the GitHub release
body. A tag with no matching section fails rather than publishing a release
with GitHub's generated commit list.

    python3 tools/release_notes.py v1.0.1 [CHANGELOG.md]

Sections look like:

    ## [1.0.1] - 2026-12-03

and run until the next `## ` heading. The heading itself is not printed; the
release title is already the tag.
"""

import re
import sys
from pathlib import Path


def section(text, version):
    """The body under `## [version]`, or None. A version never matches a
    longer one: 1.0.1 does not pick up a 1.0.10 section."""
    version = version.lstrip("v")
    heading = re.compile(
        r"^##\s+\[?%s\]?(?:\s*[-\u2013\u2014]\s*.*)?\s*$" % re.escape(version),
        re.MULTILINE)
    m = heading.search(text)
    if not m:
        return None
    rest = text[m.end():]
    nxt = re.search(r"^##\s+", rest, re.MULTILINE)
    body = rest[:nxt.start()] if nxt else rest
    return body.strip() or None


def main(argv):
    if not 2 <= len(argv) <= 3:
        print("usage: release_notes.py VERSION [CHANGELOG]", file=sys.stderr)
        return 2
    version = argv[1]
    path = Path(argv[2] if len(argv) == 3 else "CHANGELOG.md")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        print("cannot read %s: %s" % (path, e), file=sys.stderr)
        return 1
    body = section(text, version)
    if body is None:
        print("no section for %s in %s" % (version, path), file=sys.stderr)
        return 1
    print(body)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
