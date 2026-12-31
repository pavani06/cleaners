"""Print each tracked Markdown file that no chain of links reaches from AGENTS.md, CLAUDE.md or a SKILL.md.

A link or a name in backticks counts wherever it stands, inside a code example too: the detector may miss a page that
only an example links, rather than print one that a [text](target) link reaches. Refuses when it cannot know: there is
no such file to start from, or this copy lacks a page, which may link the others.
"""
import re
import sys
from itertools import product
from pathlib import Path
from posixpath import basename, dirname, join, normpath
from urllib.parse import unquote

# White space is spelled out because \s also takes a no-break space, which belongs to the target or name that holds it.
# A target is <...>, or runs to a space or an unmatched ")". It is only looked at, so it never takes in the next link.
# shortcut: one level of parentheses in a path; count deeper ones if a repo has them.
LINK = re.compile(r"\]\((?=[ \t\n]*(?:<([^<>\n]*)>|((?:[^ \t\n()]|\([^ \t\n()]*\))*)))")
SCHEME = re.compile(r"[a-z][a-z0-9+.-]*:", re.I)
QUOTE = re.compile(r"^(?:[ \t]*>)+", re.M)  # the marks of a quote, which can split a target or a name


def linked(doc, target):
    """The repo path a link target in doc names, or None for a web address or an anchor of the same page."""
    path = unquote(target.split("#")[0].split("?")[0])
    if SCHEME.match(target) or not path:
        return None
    return normpath(path.lstrip("/") or "." if path.startswith("/") else join(dirname(doc), path))


docs = {path for path in sys.stdin.read().splitlines() if path.endswith(".md")}
if missing := sum(not Path(doc).is_file() for doc in docs):
    sys.exit(f"{missing} listed Markdown file(s) are not in this copy, so the pages they link to cannot be told")
reached = [doc for doc in docs if doc in ("AGENTS.md", "CLAUDE.md") or basename(doc) == "SKILL.md"]
if docs and not reached:
    sys.exit("the repo has no AGENTS.md, CLAUDE.md or SKILL.md to start from, so every page would be printed")
for page in reached:  # the list grows as the walk goes
    text = QUOTE.sub("", Path(page).read_text(encoding="utf-8", errors="replace"))
    links = {linked(page, angled or plain) for angled, plain in LINK.findall(text)}
    names = set()
    for between in re.split("`+", text)[1:-1]:  # what stands between two runs of backticks, in a code span or not
        # As GitHub shows a span: a line break is one space, and one space leaves each end only when both ends have
        # one. It drops the next line's indent, but keeps it on a lazy line, one with less indent than its list item's
        # text or without its quote mark. Nothing here tells which line is lazy, so both readings count, at each line
        # break by itself. shortcut: under another list item or quote, a lazy line keeps only part of its indent; read
        # that too if a repo has one.
        line, *more = re.split("\n([ \t]*)", between)  # the first line, then each next line's indent and its text
        each = [{"", indent} for indent in more[::2]]  # at each line break, the indent dropped or kept
        # shortcut: the readings double at each line break, so past three there are two, every indent dropped and every
        # indent kept; raise the three if a repo's name runs over more than four lines.
        ways = product(*each) if len(each) <= 3 else ([""] * len(each), more[::2])
        shown = [re.sub("^ (.*) $", r"\1", line + "".join(" " + kept + text for kept, text in zip(way, more[1::2])))
                 for way in ways]
        between = between.strip(" \t\n")
        for name in (between, re.sub("[ \t\n]+", " ", between), *shown):  # as it is, for a file with two spaces in its name
            # shortcut: read from both places, a name can reach a page that only shares it; see check_docs.py.
            names |= {normpath(name), normpath(join(dirname(page), name))}
    # A link to a folder reaches the pages directly in it; a name of a folder reaches nothing.
    reached += [doc for doc in docs - set(reached) if {doc, dirname(doc) or "."} & links or doc in names]
for doc in sorted(docs - set(reached)):
    print(f"{doc}: no page reached from AGENTS.md, CLAUDE.md or a SKILL.md links to it")
