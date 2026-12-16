"""Exercise the publication check with synthetic, disposable Git histories."""

from pathlib import Path
import subprocess
import sys

import pytest

from scripts.check_privacy import content_issue, private_path


CHECK = Path(__file__).resolve().parents[1] / "scripts" / "check_privacy.py"


@pytest.mark.parametrize("path", [
    "data/cache", "data-backups/export", ".flowinone_local/rules.py",
    ".codex/config.toml", ".env.local", "config.json", "providers.json",
    "archive/catalog.sqlite3-wal", "media/.flowinone.json", "backup.db.bak",
    "docs/references/demo/source-snapshot.zip", "docs/demo-live-validation.md",
    "docs/demo-progress.md", "backup.bundle", "Profile/AccountBookmarks",
])
def test_private_files_are_blocked_even_when_force_added(path):
    assert private_path(path)


@pytest.mark.parametrize("home", [
    "/Us" + "ers/sample/Documents",
    "/ho" + "me/sample/Projects/demo",
    "C:" + r"\Users\sample\Pictures",
    "C:" + r"\\Users\\sample\\Documents",
])
def test_private_home_paths(home):
    assert content_issue(home.encode()) == "absolute user path"


@pytest.mark.parametrize("mode", ["H", "non-H", "NSFW", "General"])
def test_library_description_stays_private(mode):
    subject = "使用者"
    assert content_issue(f"{subject}已確認目前示範主要庫歸 {mode}".encode()) == "personal library description"


def test_check_sees_deleted_objects_and_redacts_logs(tmp_path):
    def git(*args):
        subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=sample@example.test",
                        "-c", "commit.gpgsign=false", *args], cwd=tmp_path, check=True)

    def scan():
        return subprocess.run([sys.executable, str(CHECK)], cwd=tmp_path,
                              text=True, capture_output=True)

    git("init", "-q")
    (tmp_path / ".env.example").write_text("MODE=test\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("Eagle 設定依資源庫分開儲存。", encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "Public defaults")
    assert scan().returncode == 0

    # Reuse an existing blob under a private filename to test rename detection.
    git("mv", ".env.example", ".env")
    (tmp_path / "confidential.bin").write_bytes(b"SQLite format 3\0" + bytes(32))
    subject = "使用者"
    description = f"{subject}已確認目前示範主要庫歸 NSFW"
    (tmp_path / "README.md").write_text(description, encoding="utf-8")
    git("add", "-f", ".")
    git("commit", "-qm", "Import /Us" + "ers/confidential/Documents/demo")
    git("revert", "--no-edit", "HEAD")
    result = scan()
    assert result.returncode == 1
    for issue in ("private file path", "SQLite database", "absolute user path",
                  "personal library description"):
        assert issue in result.stderr
    assert "confidential" not in result.stdout + result.stderr
    assert description not in result.stdout + result.stderr
