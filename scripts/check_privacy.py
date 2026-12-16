"""Check committed history, including files removed before the current tip."""

import re
import subprocess
import sys
from pathlib import PurePosixPath


def git(*args):
    return subprocess.check_output(["git", *args])


def private_path(path):
    path = PurePosixPath(path.casefold())
    if set(path.parts) & {"data", "data-backups", ".flowinone_local", ".codex"}:
        return True
    name = path.name
    if name in {"config.json", "providers.json", "bookmarks", "accountbookmarks",
                "source-snapshot.zip", "source-manifest.json"}:
        return True
    if name != ".env.example" and (name == ".env" or name.startswith(".env.")):
        return True
    return bool(re.search(
        r"\.(?:db|sqlite\d*)(?:[.-].*)?$|\.(?:flowinone\.json|bundle|pem|key|bak)$"
        r"|-(?:live-validation|progress)\.md$", name
    ))


HOME = re.compile(
    r"[/]Users[/][^/\s]+/|[a-z]:[\\/]+Users[\\/]+[^\\/\s]+[\\/]+"
    r"|/home/(?!(?:h|non-h|nsfw|general|music|collections)/)[a-z0-9_.-]+/[a-z0-9_.-]+",
    re.I,
)
PERSONAL_LIBRARY = re.compile(r"使用者.{0,12}確認.{0,18}(?:主要庫|資源庫).{0,12}歸\s*(?:h|non-h|nsfw|general)\b", re.I)


def content_issue(raw):
    if raw.startswith(b"SQLite format 3\0"):
        return "SQLite database"
    if b"\0" in raw:
        return None
    text = raw.decode("utf-8", errors="replace")
    if HOME.search(text.replace("\\/", "/")):
        return "absolute user path"
    if PERSONAL_LIBRARY.search(text):
        return "personal library description"
    return None


def main():
    if git("rev-parse", "--is-shallow-repository").strip() != b"false":
        sys.exit("Privacy check needs a full checkout (fetch-depth 0).")

    # Include every parent of merges and both sides of renames. Do not print
    # filenames, commit messages or matched text in public Actions logs.
    changes = git("log", "--root", "-m", "--no-renames", "--no-abbrev", "--raw",
                  "--format=", "--diff-filter=AMT", "-z", "HEAD")
    fields = iter(changes.rstrip(b"\0").split(b"\0") if changes else [])
    blobs = set()
    issues = set()
    for header in fields:
        _, mode, _, oid, _ = header.split()
        path = next(fields).decode("utf-8", errors="replace")
        if private_path(path):
            issues.add((oid, "private file path"))
        if mode != b"160000":
            blobs.add(oid)

    for record in git("log", "-z", "--format=%H %B", "HEAD").split(b"\0"):
        if record:
            commit, message = record.split(b" ", 1)
            if reason := content_issue(message):
                issues.add((commit, reason))

    with subprocess.Popen(["git", "cat-file", "--batch"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as reader:
        for oid in sorted(blobs):
            reader.stdin.write(oid + b"\n")
            reader.stdin.flush()
            actual, kind, size = reader.stdout.readline().split()
            if actual != oid or kind != b"blob":
                raise RuntimeError("Unexpected Git object")
            raw = reader.stdout.read(int(size))
            if len(raw) != int(size) or reader.stdout.read(1) != b"\n":
                raise RuntimeError("Incomplete Git object")
            if reason := content_issue(raw):
                issues.add((oid, reason))
    if reader.returncode:
        sys.exit("Git object scan failed.")
    for oid, reason in sorted(issues):
        print(f"{oid.decode()[:12]}: {reason}", file=sys.stderr)
    print(f"Privacy check: {len(blobs)} unique blobs, {len(issues)} findings.")
    return int(bool(issues))


if __name__ == "__main__":
    sys.exit(main())
