"""Print each tracked Markdown file that no chain of links reaches from AGENTS.md, CLAUDE.md or a SKILL.md.

Refuses when it cannot know: there is no such file to start from, or this copy lacks a page, which may link the others.
"""
import re
import sys
from pathlib import Path
from posixpath import basename, dirname, join, normpath
from urllib.parse import unquote

PAIR = re.compile(r"\[(?:\\.|[^\[\]\\])*\](?:\(([^)]*)\))?")  # shortcut: a path is cut at a ")"; count them if needed
SCHEME = re.compile(r"[a-z][a-z0-9+.-]*:", re.I)
CODE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")  # a run of backticks closes at the next run of its length
FENCE = re.compile(r" {0,3}(`{3,}(?!.*`)|~{3,})")
CONTAINER = re.compile(r" {0,3}(?:(>) ?|(?:[-*+]|\d{1,9}[.)])(?: {1,4}(?=\S)| ))")  # a quote or a list item
INTERRUPTS = re.compile(r" {0,3}(?:>|(?:[-*+]|1[.)]) +\S)")  # what can start in the middle of a paragraph
ALONE = re.compile(r" {0,3}(?:#{1,6} |\||=+ *$|--+ *$|([-*_])(?: *\1){2,} *$)|\s*$")  # heading, table row, rule, blank


def paragraphs(text):
    """The text outside fenced code blocks, joined by paragraph: what a code span may cross (GFM 4.5, 5 and 6.3)."""
    found, inside, fence = [[]], [], ""  # inside: what a line starts with to stay in each open quote or list item
    for line in text.split("\n"):
        rest, depth = line.expandtabs(4) + " ", 0
        while depth < len(inside) and (mark := re.match(inside[depth], rest)):
            rest, depth = rest[mark.end():], depth + 1
        if fence and depth == len(inside):
            if re.match(rf" {{0,3}}{fence}{fence[0]}*\s*$", rest):
                fence = ""
            continue
        while (mark := CONTAINER.match(rest)) and not ALONE.match(rest):
            if found[-1] and depth == len(inside) and not INTERRUPTS.match(rest):
                break
            inside[depth:] = [" {0,3}> ?" if mark[1] else rf" {{{mark.end()}}}|\s*$"]
            rest, depth = rest[mark.end():], depth + 1
            found.append([])
        opening = FENCE.match(rest)
        fence = opening[1] if opening else ""  # an open block whose quote or list item ended has ended too
        alone = opening or ALONE.match(rest)
        if alone or not found[-1]:  # any other line continues its paragraph, even without the ">" or the indent
            del inside[depth:]
        if alone:
            found += [["" if opening else rest.strip()], []]
        else:
            found[-1].append(rest.strip())
    return [" ".join(lines) for lines in found]


def linked(doc, target):
    """The repo path a link target in doc names, or None for a web address or an anchor of the same page."""
    # [a](<my file.md>), [a](b.md "Title"), [a](my%20file.md), [a](b.md?x=1) and [a](/from/the/root.md) are all links.
    link = target.strip()
    link = link[1:].split(">")[0] if link.startswith("<") else link.split(" ")[0]
    path = unquote(link.split("#")[0].split("?")[0])
    if SCHEME.match(link) or not path:
        return None
    return normpath(path.lstrip("/") or "." if path.startswith("/") else join(dirname(doc), path))


docs = {path for path in sys.stdin.read().splitlines() if path.endswith(".md")}
if missing := sum(not Path(doc).is_file() for doc in docs):
    sys.exit(f"{missing} listed Markdown file(s) are not in this copy, so the pages they link to cannot be told")
reached = [doc for doc in docs if doc in ("AGENTS.md", "CLAUDE.md") or basename(doc) == "SKILL.md"]
if docs and not reached:
    sys.exit("the repo has no AGENTS.md, CLAUDE.md or SKILL.md to start from, so every page would be printed")
for page in reached:  # the list grows as the walk goes
    links, spans = set(), set()
    for text in paragraphs(Path(page).read_text(encoding="utf-8", errors="replace")):
        for _, span in CODE.findall(text):
            span = span[1:-1] if span[0] == span[-1] == " " else span
            # shortcut: read from both places, a span can reach a page that only shares its name; see check_docs.py.
            spans |= {normpath(span), normpath(join(dirname(page), span))}
        text = CODE.sub("\0", text)  # not "", which could join a "]" and a "(" into a link
        while targets := PAIR.findall(text):  # from the inside out, for [![image](a.png)](b.md)
            links |= {linked(page, target) for target in targets}
            text = PAIR.sub("\0", text)
    # A link to a folder reaches the pages directly in it; a span that names a folder reaches nothing.
    reached += [doc for doc in docs - set(reached) if {doc, dirname(doc) or "."} & links or doc in spans]
for doc in sorted(docs - set(reached)):
    print(f"{doc}: no page reached from AGENTS.md, CLAUDE.md or a SKILL.md links to it")
