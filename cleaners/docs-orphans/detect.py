"""Print each tracked Markdown file that no chain of links reaches from AGENTS.md, CLAUDE.md or a SKILL.md.

A link or a name in backticks counts wherever it stands, inside a code example too: the detector may miss a page that
only an example links, rather than print one that a [text](target) link reaches. Refuses when it cannot know: there is
no such file to start from, or this copy lacks a page, which may link the others.
"""
import re
import sys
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


def pattern(name):
    """A pattern for name, where a NUL after white space is one more space or tab that may be there."""
    runs = re.split("([ \t\0]+)", name)  # text, white space, text and so on
    return "".join(re.escape(run) if at % 2 == 0 else "[ \t]{%d,%d}" % (len(run) - run.count("\0"), len(run))
                   for at, run in enumerate(runs))


docs = {path for path in sys.stdin.read().splitlines() if path.endswith(".md")}
if missing := sum(not Path(doc).is_file() for doc in docs):
    sys.exit(f"{missing} listed Markdown file(s) are not in this copy, so the pages they link to cannot be told")
reached = [doc for doc in docs if doc in ("AGENTS.md", "CLAUDE.md") or basename(doc) == "SKILL.md"]
if docs and not reached:
    sys.exit("the repo has no AGENTS.md, CLAUDE.md or SKILL.md to start from, so every page would be printed")
longest = max(map(len, docs), default=0)
for page in reached:  # the list grows as the walk goes
    text = QUOTE.sub("", Path(page).read_text(encoding="utf-8", errors="replace"))
    links = {linked(page, angled or plain) for angled, plain in LINK.findall(text)}
    names, wrapped = set(), set()
    for between in re.split("`+", text)[1:-1]:  # what stands between two runs of backticks, in a code span or not
        # As GitHub shows a span: one space leaves each end only when both ends have one, and a line break is one
        # space. What it keeps of the next line's indent hangs on blocks that nothing here reads: none of it, all of it
        # on a lazy line, a part of it under another list item or quote. So any part counts, a tab as four spaces: each
        # NUL below is a space that may be there, and the name is a pattern for the listed paths, not one more name.
        if "\n" in between and ".md" in between:
            mark = re.sub("\n([ \t]*)", lambda gap: " " + "\0" * (len(gap[1]) + 3 * gap[1].count("\t")), between)
            mark = re.sub("^ (.*) $", r"\1", mark.rstrip("\0"))  # a line break that ends the span is one space
            for name in (normpath(mark), normpath(join(dirname(page), mark))):
                if name.endswith(".md") and len(name.replace("\0", "")) <= longest:  # else no listed path is that long
                    wrapped.add(pattern(name))
        shown = re.sub("^ (.*) $", r"\1", between)  # a span on one line
        between = between.strip(" \t\n")
        for name in (between, re.sub("[ \t\n]+", " ", between), shown):  # as it is, for a file with two spaces in its name
            # shortcut: read from both places, a name can reach a page that only shares it; see check_docs.py.
            names |= {normpath(name), normpath(join(dirname(page), name))}
    wrapped = wrapped and re.compile("|".join(wrapped))  # one pattern for all of them, when the page has any
    # A link to a folder reaches the pages directly in it; a name of a folder reaches nothing.
    reached += [doc for doc in docs - set(reached)
                if {doc, dirname(doc) or "."} & links or doc in names or wrapped and wrapped.fullmatch(doc)]
for doc in sorted(docs - set(reached)):
    print(f"{doc}: no page reached from AGENTS.md, CLAUDE.md or a SKILL.md links to it")
