import subprocess

from whyline.raaid import changes


def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def _repo(tmp_path):
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "a@b.c")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "a.txt").write_text("0\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-qm", "base")
    return subprocess.check_output(["git", "-C", str(tmp_path), "rev-parse", "HEAD"], text=True).strip()


def _head(root):
    return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD"], text=True).strip()


class Item:
    def __init__(self, id, title):
        self.id, self.title = id, title


def test_summary_names_commits_and_flags_unnamed_item(tmp_path):
    base = _repo(tmp_path)
    (tmp_path / "a.txt").write_text("1\n")
    _git(tmp_path, "commit", "-qam", "fix: handle empty list (ISS-7)")
    summary = changes.summary(tmp_path, base, _head(tmp_path),
                              [Item("ISS-7", "Empty list"), Item("ISS-9", "Other")])
    assert "ISS-7 · Empty list\n  fix: handle empty list (ISS-7)" in summary
    assert "a.txt" in summary
    assert summary.endswith("ISS-9: no commit names it")
    assert "ISS-7: no commit" not in summary


def test_id_prefix_is_not_a_match(tmp_path):
    base = _repo(tmp_path)
    (tmp_path / "a.txt").write_text("1\n")
    _git(tmp_path, "commit", "-qam", "fix ISS-12")
    summary = changes.summary(tmp_path, base, _head(tmp_path), [Item("ISS-1", "x")])
    assert "ISS-1: no commit names it" in summary
