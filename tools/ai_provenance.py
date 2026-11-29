"""Print the AI-assistance table for AI_DISCLOSURE.md from the git history: which models and tools
are credited (by `Co-Authored-By` trailer) and in how many commits, first and last date.

    python3 tools/ai_provenance.py

The table between the markers in AI_DISCLOSURE.md is replaced with --write.
"""

import subprocess
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "AI_DISCLOSURE.md"
BEGIN, END = "<!-- provenance:begin -->", "<!-- provenance:end -->"


def table() -> str:
    log = subprocess.run(
        ["git", "log", "--format=%H%x1f%as%x1f%(trailers:key=Co-Authored-By,valueonly,separator=%x1e)"],
        cwd=ROOT, capture_output=True, text=True, check=True).stdout
    total, assisted, stats = 0, 0, defaultdict(lambda: [0, "9999", "0000"])
    for line in log.splitlines():
        if not line.strip():
            continue
        total += 1
        _sha, day, trailers = line.split("\x1f")
        names = [t.strip() for t in trailers.split("\x1e") if t.strip()]
        assisted += bool(names)
        for who in names:
            name = who.split("<")[0].strip()
            s = stats[name]
            s[0] += 1
            s[1], s[2] = min(s[1], day), max(s[2], day)
    head = subprocess.run(["git", "log", "-1", "--format=%h %as"], cwd=ROOT, capture_output=True, text=True,
                          check=True).stdout.split()
    rows = [f"As of commit {head[0]} ({head[1]}): {total} commits, {assisted} with an AI co-author trailer.", "",
            "| Model / tool (as credited) | Commits | First | Last |", "|---|---|---|---|"]
    rows += [f"| {n} | {c} | {a} | {b} |" for n, (c, a, b) in sorted(stats.items(), key=lambda kv: -kv[1][0])]
    return "\n".join(rows)


def main() -> int:
    t = table()
    if "--write" not in sys.argv:
        print(t)
        return 0
    doc = DOC.read_text()
    head, _, rest = doc.partition(BEGIN)
    _, _, tail = rest.partition(END)
    DOC.write_text(f"{head}{BEGIN}\n{t}\n{END}{tail}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
