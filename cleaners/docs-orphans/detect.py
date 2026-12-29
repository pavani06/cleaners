"""Print each tracked Markdown file that no chain of links reaches from AGENTS.md, CLAUDE.md or a SKILL.md.

Refuses, instead of printing, when it cannot know: the repo has none of those files to start from, or a Markdown file
is missing from this copy, since that file may be the one that links to the others.
"""
import re
import sys
from pathlib import Path
from posixpath import basename, dirname, join, normpath
from urllib.parse import unquote

LINK = re.compile(r"\]\(([^)]*)\)")  # shortcut: a path with a parenthesis is cut there; count them if a repo has one
SCHEME = re.compile(r"[a-z][a-z0-9+.-]*:", re.I)
CODE = re.compile(r"(`+)([^`]*)\1")
FENCE = re.compile(r"(?:[\s>]|[-*+]\s|\d+[.)]\s)*(`{3,}|~{3,})(.*)")  # it may sit in a quote or a list item


def prose(text):
    """Yield the lines outside fenced code blocks."""
    fence = ""
    for line in text.splitlines():
        mark = FENCE.match(line)
        if fence:
            # Only a bare fence of the same character, at least as long, closes a block.
            if mark and mark[1].startswith(fence) and not mark[2].strip():
                fence = ""
        elif mark and not (mark[1][0] == "`" and "`" in mark[2]):  # ```x``` on one line is a code span
            fence = mark[1]
        else:
            yield line


def linked(doc, target):
    """The repo path a link target in doc names, or None for a web address or an anchor of the same page."""
    # [a](<my file.md>), [a](b.md "Title"), [a](my%20file.md), [a](b.md?x=1) and [a](/from/the/root.md) are all links.
    link = target.strip()
    link = link[1:].split(">")[0] if link.startswith("<") else link.split(" ")[0]
    path = unquote(link.split("#")[0].split("?")[0])
    if SCHEME.match(link) or not path:
        return None
    return normpath(path.lstrip("/") or "." if path.startswith("/") else join(dirname(doc), path))


def edges(doc):
    """(paths the links of doc name, paths its code spans name)."""
    links, spans = set(), set()
    for line in prose(Path(doc).read_text(encoding="utf-8", errors="replace")):
        links |= {linked(doc, target) for target in LINK.findall(CODE.sub("", line))}
        # shortcut: read from both places, a span can reach a page that only shares its name; see check_docs.py.
        spans |= {normpath(path) for _, span in CODE.findall(line) for path in (span, join(dirname(doc), span))}
    return links, spans


docs = {path for path in sys.stdin.read().splitlines() if path.endswith(".md")}
if missing := sum(not Path(doc).is_file() for doc in docs):
    sys.exit(f"{missing} listed Markdown file(s) are not in this copy, so the pages they link to cannot be told")
reached = {doc for doc in docs if doc in ("AGENTS.md", "CLAUDE.md") or basename(doc) == "SKILL.md"}
if docs and not reached:
    sys.exit("the repo has no AGENTS.md, CLAUDE.md or SKILL.md to start from, so every page would be printed")
todo = list(reached)
while todo:
    links, spans = edges(todo.pop())
    # A link to a folder reaches the pages directly in it; a span that names a folder reaches nothing.
    new = {doc for doc in docs - reached if doc in links or (dirname(doc) or ".") in links or doc in spans}
    reached |= new
    todo += new
for doc in sorted(docs - reached):
    print(f"{doc}: no page reached from AGENTS.md, CLAUDE.md or a SKILL.md links to it")
