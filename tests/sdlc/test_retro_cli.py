from __future__ import annotations

from whyline.sdlc import docset, retro

from .test_cli import docs, env, make  # noqa: F401


def test_rules_add_list_remove_and_duplicate(env, capsys):
    assert docs("rules", "list") == 0
    assert "No plan rules yet." in capsys.readouterr().out
    assert docs("rules", "add", "Run the tests first") == 0
    assert docs("rules", "add", "run the tests first") == 1
    assert "already there" in capsys.readouterr().out
    assert docs("rules", "list") == 0
    assert capsys.readouterr().out.startswith("1. Run the tests first (from cli, ")
    assert docs("rules", "remove", "1") == 0
    assert docs("rules", "remove", "1") == 1
    assert "no plan rule 1" in capsys.readouterr().err.lower()


def test_retro_writes_and_prints(env, capsys, monkeypatch):
    made = make(env)

    def fake(root, docs_path, found, *, agent, run_fn=None):
        path = retro.path_for(docs_path, found.slug)
        docset._write(path, "# Retrospective\n\n## Proposed rules\n\n- Be small\n")
        return retro.Retro(rules=["Be small"], path=path)

    monkeypatch.setattr(retro, "write", fake)
    assert docs("retro", made.slug) == 0
    out = capsys.readouterr().out
    assert "- Be small" in out and "Saved:" in out
