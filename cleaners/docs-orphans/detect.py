"""Print each tracked Markdown file that no chain of links reaches from AGENTS.md, CLAUDE.md or a SKILL.md.

A link or a name in backticks counts wherever it stands, inside a code example too: the detector may miss a page that
only an example links, rather than print one that a [text](target) link reaches. Refuses when it cannot know: there is
no such file to start from, or this copy lacks a page, which may link the others.
"""
import re
import sys
from html.entities import html5
from pathlib import Path
from posixpath import basename, dirname, join, normpath
from urllib.parse import unquote

# White space is spelled out because \s also takes a no-break space, which belongs to the target or name that holds it.
# A target is <...>, or runs to a space or an unmatched ")". It is only looked at, so it never takes in the next link.
# shortcut: one level of parentheses in a path; count deeper ones if a repo has them.
LINK = re.compile(r"\]\((?=[ \t\n]*(?:<([^<>\n]*)>|((?:[^ \t\n()]|\([^ \t\n()]*\))*)))")
SCHEME = re.compile(r"[a-z][a-z0-9+.-]*:", re.I)
# A web address without its scheme is what GitHub marks as another site: two slashes and, before the path, any user
# parts ending in "@" and a host that does not start with ":" and is not github.com or under it. Looked for before
# decoding, as "%2F%2F" starts a path, and not past a backslash escape or a character reference, which GitHub reads as
# another character. shortcut: any other target with two slashes still means the root; read it once that is shown.
PART = r"(?:\\(?![!-/:-@\[-`{-~]|$)|&(?!#[0-9]{1,8};|#[xX][0-9a-fA-F]{1,8};)|[^/?#@\\&])"  # one character, as written
HOST = re.compile(rf"(?ia)//(?:{PART}*@)*(?!(?:[^/?#]*\.)?github\.com(?::[0-9]*)?(?:[/?#]|$))(?!:){PART}+(?=[/?#]|$)")
# An image is no link, and GitHub returns one with such an address empty. So what may be an image's target keeps one
# slash and its old reading: right after "![" and plain text, or anywhere later in the paragraph when the text after
# a "![" holds a bracket, a backtick, a backslash or "<", which can hide where it ends.
IMAGE = re.compile(r"!\[(?:[^\]\[`\\<]*\]\([ \t\n]*<?//+|(?![^\]\[`\\<]*\])(?:.|\n(?!\n))*)")
QUOTE = re.compile(r"^(?:[ \t]*>)+", re.M)  # the marks of a quote, which can split a target or a name


def linked(doc, target):
    """The repo path a link target in doc names, or None for a web address or an anchor of the same page."""
    path, host = unquote(target.split("#")[0].split("?")[0]), HOST.match(target)
    if SCHEME.match(target) or not path or host and not any(n + ";" in html5 for n in re.findall(r"&(\w+);", host[0])):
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
    text = IMAGE.sub(lambda found: re.sub(r"(\]\([ \t\n]*<?/)/+", r"\1", found[0]), text)
    links = {linked(page, angled or plain) for angled, plain in LINK.findall(text)}
    names = set()
    for between in re.split("`+", text)[1:-1]:  # what stands between two runs of backticks, in a code span or not
        between = between.strip(" \t\n")
        for name in (between, re.sub("[ \t\n]+", " ", between)):  # as it is, for a file with two spaces in its name
            # shortcut: read from both places, a name can reach a page that only shares it; see check_docs.py.
            names |= {normpath(name), normpath(join(dirname(page), name))}
    # A link to a folder reaches the pages directly in it; a name of a folder reaches nothing.
    reached += [doc for doc in docs - set(reached) if {doc, dirname(doc) or "."} & links or doc in names]
for doc in sorted(docs - set(reached)):
    print(f"{doc}: no page reached from AGENTS.md, CLAUDE.md or a SKILL.md links to it")
