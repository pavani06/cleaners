"""List broken relative links in tracked .md files, tracked .md files not reachable from AGENTS.md, and
pages whose frontmatter lacks a field that the other pages of their kind have.

A link or image target outside code spans and fenced blocks must name a tracked file or a folder
holding tracked files. A page is reachable when a chain of links, or of backticked paths that
name a tracked file, leads to it from AGENTS.md, CLAUDE.md or a SKILL.md, which an engine loads
itself. Only git-tracked files are read, so a link can never open .env* or ignored data.

Run from anywhere inside the repo, before a PR that adds, moves or renames a doc:
python3 scripts/check_docs.py
Prints each problem on its own line and exits 1 when there is one, else 0.
"""

import fnmatch
import posixpath
import re
import subprocess
import sys
from pathlib import Path

# A link or image target is the text in ](target). Targets with a URL scheme (https:,
# mailto:) or only an #anchor are not repo paths. Code is skipped: fenced blocks and
# `spans`, where a doc can show a link template.
LINK = re.compile(r"\]\(([^)]*)\)")
SCHEME = re.compile(r"[a-z][a-z0-9+.-]*:")
CODE = re.compile(r"`([^`]*)`")

# The frontmatter fields each kind of page has, by the pattern of its path; the first pattern that
# matches a page names its kind, and a page no pattern matches needs no field. Empty: a repo lists
# its own kinds here, such as "docs/adr/*.md": {"status", "date"}.
REQUIRED = {}
FIELD = re.compile(r"^([A-Za-z_]+):", re.M)


def prose(text):
    """Yield (line number, line) for the lines outside fenced code blocks."""
    fence = False
    for n, line in enumerate(text.splitlines(), 1):
        # A fence may sit in a list item or a callout. shortcut: a "> ```" line shown inside a fenced
        # example flips the fence too; match the opening fence's ">" count if a doc ever shows one.
        if re.match(r"[\s>]*```", line):
            fence = not fence
        elif not fence:
            yield n, line


def links(doc, text):
    """Yield (line number, target, repo path) for each relative link outside code in doc,
    the path resolved from doc's directory without its #anchor."""
    for n, line in prose(text):
        for target in LINK.findall(CODE.sub("", line)):
            path = target.split("#")[0]
            if path and not SCHEME.match(path):
                yield n, target, posixpath.normpath(posixpath.join(posixpath.dirname(doc), path))


def broken_links(tracked, read):
    """(doc, line number, target, repo path) for each link in a tracked .md file that names neither
    a tracked file nor a directory holding tracked files."""
    return [(doc, n, target, path)
            for doc in sorted(p for p in tracked if p.endswith(".md"))
            for n, target, path in links(doc, read(doc))
            if path != "." and path not in tracked and not any(t.startswith(path + "/") for t in tracked)]


def unreachable(tracked, read):
    """Tracked .md files, sorted, that no chain of edges reaches from AGENTS.md, CLAUDE.md or a SKILL.md.
    An edge is a relative link, or a `span` that names a tracked file from the repo root or from the
    doc's own folder, as a skill names its references. A link to a directory
    reaches the .md files directly in it, so an index can name a folder of pages. A span that names a
    directory reaches nothing, so a new page that no doc links is caught even when a doc names its
    folder in backticks."""
    docs = {p for p in tracked if p.endswith(".md")}
    seen = {p for p in docs if p in ("AGENTS.md", "CLAUDE.md") or posixpath.basename(p) == "SKILL.md"}
    todo = list(seen)
    while todo:
        doc = todo.pop()
        text = read(doc)
        linked = {path for _, _, path in links(doc, text)}
        spans = [s for _, line in prose(text) for s in CODE.findall(line)]
        # shortcut: a span read from both places can reach an orphan that only shares its name, such as
        # docs/README.md through `README.md`; tell the two apart if a repo ever hides an orphan that way.
        named = {posixpath.normpath(path) for s in spans for path in (s, posixpath.join(posixpath.dirname(doc), s))}
        new = {p for p in docs - seen if p in linked or posixpath.dirname(p) in linked or p in named}
        seen |= new
        todo += new
    return sorted(docs - seen)


def missing_fields(tracked, read):
    """(doc, sorted missing fields) for each tracked page whose frontmatter, the block between a first
    line --- and the next ---, lacks a field REQUIRED names for its kind."""
    result = []
    for doc in sorted(tracked):
        kind = next((fields for pattern, fields in REQUIRED.items() if fnmatch.fnmatch(doc, pattern)), None)
        if kind is None:
            continue
        head, sep, _ = read(doc).partition("\n---\n")
        missing = kind - set(FIELD.findall(head)) if head.startswith("---\n") and sep else kind
        if missing:
            result.append((doc, sorted(missing)))
    return result


def main():
    # The repo holding the working directory, so the same file runs from the skill or from a repo's copy.
    repo = Path(subprocess.run(["git", "rev-parse", "--show-toplevel"], check=True, capture_output=True, text=True).stdout.strip())
    tracked = set(subprocess.run(["git", "ls-files", "-z"], cwd=repo, check=True, capture_output=True, text=True).stdout.split("\0"))
    read = lambda path: (repo / path).read_text(encoding="utf-8")
    problems = [f"{doc}:{n}: link to '{target}' resolves to no tracked file" for doc, n, target, _ in broken_links(tracked, read)]
    problems += [f"{doc}: not reachable from AGENTS.md or a SKILL.md; link it from an index page" for doc in unreachable(tracked, read)]
    problems += [f"{doc}: frontmatter lacks {', '.join(fields)}; the other pages of its kind have them (REQUIRED in scripts/check_docs.py)"
                 for doc, fields in missing_fields(tracked, read)]
    for problem in problems:
        print(problem)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
