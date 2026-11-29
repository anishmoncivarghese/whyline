from whyline.research.report import (
    Finding,
    Source,
    chat_text,
    parse_round,
    round_prompt,
    write_report,
)

TEXT = """## Findings
### What is X?
- X is a tool [1] "X is a tool for Y"
- X is fast [2] "it is very fast"
- X is old [3] "old since 1999"
- X is free [1]

## Sources
1. Site — https://example.com/x
2. Evil — ftp://evil.example/x
3. Pack — notes/a.md

## Open
- Who made X?
- How big is X?
"""


def test_bad_sources_are_dropped():
    r = parse_round(TEXT, n=1, allowed_files=set())
    assert [s.n for s in r.sources] == [1]
    by = {f.claim: f for f in r.findings}
    assert by["X is a tool"].mark == "unchecked"
    assert by["X is fast"].mark == "not_found"
    assert by["X is fast"].note == "no usable source"
    assert by["X is old"].mark == "not_found"


def test_allowed_file_is_kept():
    r = parse_round(TEXT, n=1, allowed_files={"notes/a.md"})
    assert [s.n for s in r.sources] == [1, 3]


def test_finding_with_no_quote_is_kept_as_not_found():
    r = parse_round(TEXT, n=1, allowed_files=set())
    f = [f for f in r.findings if f.claim == "X is free"][0]
    assert f.mark == "not_found" and f.note == "no usable source"
    assert f.question == "What is X?"


def test_quote_is_cut_to_25_words():
    quote = " ".join(f"w{i}" for i in range(40))
    text = f'## Findings\n- c [1] "{quote}"\n## Sources\n1. T — https://a.b\n'
    r = parse_round(text, n=1, allowed_files=set())
    assert len(r.findings[0].quote.split()) == 25


def test_empty_round():
    r = parse_round("nothing useful", n=3, allowed_files=set())
    assert r.n == 3 and r.findings == [] and r.sources == []


def test_open_questions():
    r = parse_round(TEXT, n=1, allowed_files=set())
    assert r.open_questions == ["Who made X?", "How big is X?"]


def test_round_prompt():
    p = round_prompt("Q?", ["a", "b"], ["a"], "known", ["f.md"])
    for needle in ("## Findings", "## Sources", "## Open", "25 words", "at most 8 new sources", "data"):
        assert needle in p


def _report(**meta):
    findings = [
        Finding("A", 1, "qa", "Sub 1", "checked"),
        Finding("B", 2, "qb", "Sub 1", "not_checked"),
        Finding("C", 1, "qc", "Sub 2", "not_found", "no usable source"),
    ]
    sources = [
        Source(1, "One", "https://one.example", "2026-11-29"),
        Source(2, "Two", "f.md", "2026-11-29"),
    ]
    base = {"depth": "quick", "rounds": 2, "agents": "claude", "minutes": 7, "web": True}
    base.update(meta)
    return write_report("Q?", ["Sub 1", "Sub 2"], findings, sources, ["Left?"], base)


def test_report_sections():
    md = _report()
    heads = [line for line in md.splitlines() if line.startswith("## ")]
    assert heads == [
        "## Answer",
        "## Findings",
        "## Couldn't confirm",
        "## Open questions",
        "## Sources",
        "## How this was made",
    ]
    assert "### Sub 1" in md
    assert "- C (no usable source)" in md
    assert "- Left?" in md
    assert "1. One — https://one.example — 2026-11-29 — checked 1 of 2 quotes" in md
    assert "Web searched: yes" in md and "Rounds: 2" in md
    assert "stopped at the limit" not in md
    assert "stopped at the limit" in _report(stopped=True)


def test_marks_in_answer():
    md = _report()
    answer = md.split("## Answer")[1].split("## Findings")[0]
    assert answer.index("A [1] ✓") < answer.index("B [2] not checked")
    assert "C [" not in answer


def test_own_reasoning_mark():
    md = _report(answer_lines=["Cited [1]", "Cited [2]", "Mine"])
    answer = md.split("## Answer")[1].split("## Findings")[0]
    assert "Cited [1] ✓" in answer
    assert "Cited [2] not checked" in answer
    assert "Mine (my own reasoning)" in answer


def _answer_count(md):
    answer = md.split("## Answer")[1].split("## Findings")[0]
    return len([ln for ln in answer.splitlines() if ln.startswith("- ")])


def test_answer_has_at_least_five_lines():
    one = [Finding("Only", 1, "q", "S", "checked")]
    md = write_report("Q?", ["S"], one, [Source(1, "T", "https://t.example", "d")], ["Left?"], {})
    assert _answer_count(md) == 5
    assert "Only [1] ✓" in md
    assert _answer_count(write_report("Q?", [], [], [], [], {})) == 5
    assert _answer_count(_report(answer_lines=["Mine"])) == 5


def test_answer_has_at_most_ten_lines():
    many = [Finding(f"c{i}", 1, "q", "S", "checked") for i in range(30)]
    md = write_report("Q?", ["S"], many, [Source(1, "T", "https://t.example", "d")], [], {})
    assert _answer_count(md) == 10


def test_chat_text_limit():
    findings = [Finding(f"claim {i} " + "x" * 50, 1, "q", "S", "checked") for i in range(200)]
    md = write_report("Q?", ["S"], findings, [Source(1, "T", "https://t.example", "d")], [], {})
    assert len(chat_text(md)) <= 3900
    short = chat_text(_report())
    assert "## Answer" in short and "## Sources" in short
    assert "Couldn't confirm" not in short
