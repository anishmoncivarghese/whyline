"""`whyline docs`: write, review and approve a document set from the command line.

Exit codes: 0 on success, 1 when an action is refused or fails, 2 on bad usage.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2

_DOC_KINDS = ("brainstorm", "prd", "spec", "design", "plan", "build-record")
_START_KINDS = ("brainstorm", "prd", "spec")
_NAME_CHARS = 60


def add_parser(subparsers: "argparse._SubParsersAction") -> None:
    parser = subparsers.add_parser("docs", help="Document sets: brainstorm, PRD, spec, plan")
    sub = parser.add_subparsers(dest="docs_command", required=True)

    sub.add_parser("list", help="Every document set, newest first")

    show = sub.add_parser("show", help="A set's summary, or one of its documents")
    show.add_argument("slug")
    show.add_argument("doc", nargs="?", default=None, choices=_DOC_KINDS)

    start = sub.add_parser("start", help="Start a document set and run its first stages")
    source = start.add_mutually_exclusive_group(required=True)
    source.add_argument("--from-description", metavar="TEXT", help="What to build")
    source.add_argument("--from-file", metavar="PATH", help="A .md, .txt, .pdf or .docx file")
    start.add_argument("--as", dest="as_kind", choices=_START_KINDS, default=None,
                       help="Import the file as this document instead of using it as the description")
    start.add_argument("--size", choices=("small", "feature", "large"), default="feature")
    start.add_argument("--prd", choices=("new", "update", "none"), default=None,
                       help="What the set does to the product PRD (default: from the repository)")
    start.add_argument("--major", action="store_true", help="Publish the PRD update as a major version")
    start.add_argument("--auto", action="store_true", help="Approve each document automatically")
    start.add_argument("--name", default=None, help="Name of the set (default: from the description)")

    prd = sub.add_parser("prd", help="The product PRD's version and approval")
    prd.add_argument("--history", action="store_true", help="Also print the changelog")

    resume = sub.add_parser("resume", help="Run the set's next stages")
    resume.add_argument("slug")

    for name, text in (("approve", "Approve a document"), ("redo", "Redo a document to match what comes before it")):
        item = sub.add_parser(name, help=text)
        item.add_argument("slug")
        item.add_argument("doc", choices=_DOC_KINDS)

    change = sub.add_parser("change", help="Ask for changes to a document")
    change.add_argument("slug")
    change.add_argument("doc", choices=_DOC_KINDS)
    change.add_argument("comments")
    change.add_argument("--section", default="", help="Change only this section")

    answer = sub.add_parser("answer", help="Answer the questions a stage asked")
    answer.add_argument("slug")
    answer.add_argument("doc", choices=_DOC_KINDS)
    answer.add_argument("answers")

    mode = sub.add_parser("mode", help="Human in the loop, or automatic")
    mode.add_argument("slug")
    mode.add_argument("mode", choices=("human", "auto"))

    for name, text in (
        ("review", "Run a fresh-eyes review of a document"),
        ("findings", "The latest fresh-eyes review of a document"),
    ):
        item = sub.add_parser(name, help=text)
        item.add_argument("slug")
        item.add_argument("doc", choices=_DOC_KINDS)

    names = sub.add_parser("names", help="Suggest names for the project")
    names.add_argument("slug")

    home = sub.add_parser("home", help="Choose where the project lives")
    place = home.add_mutually_exclusive_group(required=True)
    place.add_argument("--here", action="store_true", help="Use this repository")
    place.add_argument("--new", action="store_true", help="Create a new project folder")
    home.add_argument("slug")
    home.add_argument("--name", default=None, help="Project name (default: the first suggestion)")
    home.add_argument("--folder", default=None, help="Folder name (default: from the name)")
    home.add_argument("--parent", default=None, metavar="DIR", help="Where to create it (default: the last one used)")

    github = sub.add_parser("github", help="Create a GitHub repository for the project")
    github.add_argument("slug")
    github.add_argument("--public", action="store_true", help="Make it public (default: private)")
    github.add_argument("--owner", default=None, help="Account or organisation (default: your login)")
    github.add_argument("--name", default=None, help="Repository name (default: the folder name)")
    github.add_argument("--yes", action="store_true", help="Do not ask for confirmation")

    close = sub.add_parser("close", help="Close a built feature: archive its plans, mark it released or built")
    close.add_argument("slug")
    close.add_argument("--unaccepted", action="store_true", help="Close even though the set has not been accepted")

    accept = sub.add_parser("accept", help="Review acceptance criteria evidence and record an acceptance decision")
    accept.add_argument("slug")
    accept.add_argument("--accept", dest="do_accept", action="store_true", help="Mark the set accepted")
    accept.add_argument("--follow-up", dest="follow_ups", action="append", default=[], help="Accept with a follow-up item (repeatable)")
    accept.add_argument("--send-back", dest="send_back", action="append", default=[], help="Send back a criterion (repeatable)")
    accept.add_argument("--reason", default="", help="Reason for sending back or accepting")
    accept.add_argument("--agent", default=None, help="Product owner agent for reading evidence")

    check = sub.add_parser("check", help="Run acceptance checks and print the results table")
    check.add_argument("slug")

    demo_cmd = sub.add_parser("demo", help="Approve and run the feature's declared demo")
    demo_cmd.add_argument("slug")
    demo_cmd.add_argument("--yes", action="store_true", help="Approve this demo command without asking")

    pr = sub.add_parser("pr", help="Push the relay branch and open its pull request")
    pr.add_argument("slug")
    pr.add_argument("--yes", action="store_true", help="Do not ask for confirmation")

    trace = sub.add_parser("trace", help="Which requirements are built and tested")
    trace.add_argument("slug")

    done = sub.add_parser("done", help="Is the feature done? The checklist")
    done.add_argument("slug")

    retro = sub.add_parser("retro", help="Write the set's retrospective and print it")
    retro.add_argument("slug")
    retro.add_argument("--agent", default=None, help="Read-only agent (default: the build-record reviewer)")

    rules = sub.add_parser("rules", help="The plan rules every new plan and spec is written with")
    rules_sub = rules.add_subparsers(dest="rules_command")
    rules_sub.add_parser("list", help="The rules, numbered")
    rules_add = rules_sub.add_parser("add", help="Add a rule")
    rules_add.add_argument("text")
    rules_remove = rules_sub.add_parser("remove", help="Remove a rule by its number")
    rules_remove.add_argument("number", type=int)

    export = sub.add_parser("export", help="Write the set as a Word file and a PDF")
    export.add_argument("slug")
    export.add_argument("--out", default=None, metavar="DIR", help="Folder (default: ~/Downloads)")

    owner_cmd = sub.add_parser("owner", help="Show or choose this repository's product owner agent")
    owner_cmd.add_argument("agent", nargs="?", default=None)
    owner_cmd.add_argument("--clear", action="store_true", help="Go back to the writer")

    backlog = sub.add_parser("backlog", help="The product backlog")
    backlog_sub = backlog.add_subparsers(dest="backlog_command")
    backlog_sub.add_parser("list", help="List backlog items")
    backlog_add = backlog_sub.add_parser("add", help="Add a backlog item")
    backlog_add.add_argument("title")
    backlog_add.add_argument("--outcome", required=True, help="One-line outcome")
    backlog_add.add_argument("--priority", default="Later", help="Now, Next or Later")
    backlog_add.add_argument("--size", default="Feature", help="Small, Feature or Large")
    backlog_set = backlog_sub.add_parser("set", help="Update a field on a backlog item")
    backlog_set.add_argument("id")
    backlog_set.add_argument("field")
    backlog_set.add_argument("value")
    backlog_move = backlog_sub.add_parser("move", help="Move a backlog item")
    backlog_move.add_argument("id")
    backlog_move.add_argument("--before", default=None, metavar="ID", help="Place before this item")
    backlog_drop = backlog_sub.add_parser("drop", help="Drop a backlog item")
    backlog_drop.add_argument("id")
    backlog_drop.add_argument("--reason", required=True, help="Why the item was dropped")
    backlog_groom = backlog_sub.add_parser("groom", help="Propose a new order for open Now and Next items")
    backlog_groom.add_argument("--yes", action="store_true", help="Apply the proposed order without asking")
    backlog_groom.add_argument("--agent", default=None, help="Product owner agent (default: repository product owner or writer)")


def _root() -> Path | None:
    from whyline import paths

    return paths.find_repo_root()


def _fail(message: str) -> int:
    print(f"whyline docs: {message}", file=sys.stderr)
    return EXIT_ERROR


def _progress(line) -> None:
    text = str(line).strip()
    if text:
        print(text)


def _docs(root: Path) -> Path:
    from whyline.sdlc import workspace

    return workspace.docs_root(root)


def _list(root: Path, args) -> int:
    from whyline.sdlc import library

    found = library.sets(_docs(root))
    if not found:
        print("No document sets yet.")
    for item in found:
        print(f"{item.slug}: {item.summary}")
    print(library.location_line(_docs(root), root))
    return EXIT_OK


def _show(root: Path, args) -> int:
    from whyline.sdlc import docset

    docs = _docs(root)
    found = docset.load(docs, args.slug)
    if args.doc is None:
        print(f"{found.name} ({found.slug})")
        print(f"Size: {docset.Size(found.size).label}")
        print(f"Mode: {docset.Mode(found.mode).label}")
        for doc in found.documents:
            print(f"{doc['kind']}: {docset.Status(doc['status']).label}, v{doc['version']}")
        for kind, questions in found.pending_questions.items():
            for question in questions:
                print(f"Question ({kind}): {question}")
        return EXIT_OK
    doc = found.document(args.doc)
    if doc is None:
        return _fail(f"The document set {args.slug!r} has no {args.doc!r} document.")
    print(docset._current_text(docs, found, doc))
    return EXIT_OK


def _unique_name(text: str) -> str:
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return first.lstrip("#").strip()[:_NAME_CHARS] or "Untitled"


def _start(root: Path, args) -> int:
    from whyline.console import relay_ops
    from whyline.sdlc import docset, importer, runner

    from whyline.sdlc import stages

    docs = _docs(root)
    if args.as_kind and not args.from_file:
        return _fail("--as needs --from-file.")
    description = args.from_description or ""
    if args.from_file and not args.as_kind:
        description = importer.read_source(args.from_file)
    size = docset.Size(args.size)
    if args.as_kind and size is docset.Size.SMALL and args.as_kind != "spec":
        return _fail(f"A small set has no {args.as_kind}; use --as spec or a bigger --size.")
    created = docset.create(
        docs,
        args.name or _unique_name(description or Path(args.from_file).stem),
        size,
        docset.Mode.AUTO if args.auto else docset.Mode.HUMAN,
        brainstorm_first=args.as_kind == "brainstorm",
        prd_mode=args.prd,
        prd_major=args.major,
        roles=relay_ops.current_roles(docs),
    )
    created.description = description
    docset.save(docs, created)
    print(f"Started {created.slug}")
    for warning in stages.role_conflicts(created.roles):
        print(f"Warning: {warning}")
    if args.as_kind:
        if created.document(args.as_kind) is None:
            return _fail(f"This set has no {args.as_kind} document to import into.")
        number = importer.import_as(docs, created, args.as_kind, args.from_file, actor="user")
        print(f"Imported {args.as_kind} v{number}")
    return _print_outcome(runner.run(root, created.slug, progress=_progress))


def _resume(root: Path, args) -> int:
    from whyline.sdlc import docset, runner

    docset.load(_docs(root), args.slug)
    return _print_outcome(runner.run(root, args.slug, progress=_progress))


def _print_outcome(outcome) -> int:
    stage = f" at {outcome.stage}" if outcome.stage else ""
    if outcome.state == "error":
        return _fail(outcome.message or f"Stopped{stage}.")
    print(f"State: {outcome.state}{stage}")
    for question in outcome.questions:
        print(f"Question: {question}")
    if outcome.message:
        print(outcome.message)
    if outcome.state == "paused":
        return EXIT_ERROR
    return EXIT_OK


def _prd(root: Path, args) -> int:
    from whyline.sdlc import library

    found = library.product(_docs(root))
    if found is None:
        print("No product PRD yet.")
        return EXIT_OK
    print(f"Product PRD v{found.version}")
    print(f"Approved by {found.approval}" if found.approval else "Not approved yet")
    if args.history:
        for line in found.changelog:
            print(line)
    return EXIT_OK


def _approve(root: Path, args) -> int:
    from whyline.sdlc import record, review

    approver = record._git_user(root)
    for warning in review.approve_warnings(root, args.slug, args.doc):
        print(f"Warning: {warning}")
    following = review.approve(root, args.slug, args.doc, approver=approver)
    print(f"Approved {args.doc} for {args.slug}")
    print(f"Next: {following.label}" if following is not None else "Next: nothing")
    return EXIT_OK


def _print_changed(changed) -> None:
    if changed:
        print("Also changed: " + ", ".join(changed))


def _change(root: Path, args) -> int:
    from whyline.sdlc import review

    changed = review.ask_for_changes(
        root, args.slug, args.doc, args.comments, section=args.section, progress=_progress
    )
    print(f"Revised {args.doc} for {args.slug}")
    _print_changed(changed)
    return EXIT_OK


def _redo(root: Path, args) -> int:
    from whyline.sdlc import review

    _print_changed(review.redo(root, args.slug, args.doc, progress=_progress))
    print(f"Redid {args.doc} for {args.slug}")
    return EXIT_OK


def _answer(root: Path, args) -> int:
    from whyline.sdlc import review

    changed = review.answer_questions(
        root, args.slug, args.doc, args.answers, progress=_progress
    )
    print(f"Answered the questions on {args.doc} for {args.slug}")
    _print_changed(changed)
    return EXIT_OK


def _mode(root: Path, args) -> int:
    from whyline.sdlc import docset, review

    found = review.set_mode(root, args.slug, args.mode)
    print(f"{found.slug}: {docset.Mode(found.mode).label}")
    return EXIT_OK


def _review(root: Path, args) -> int:
    from whyline.sdlc import review

    result = review.review_again(root, args.slug, args.doc, progress=_progress)
    try:
        first = result.path.read_text(encoding="utf-8").splitlines()[0]
    except (OSError, IndexError):
        first = ""
    print(first)
    print(result.path)
    return EXIT_OK


def _findings(root: Path, args) -> int:
    from whyline.sdlc import docset, goldfish

    found = docset.load(_docs(root), args.slug)
    if found.document(args.doc) is None:
        return _fail(f"The document set {args.slug!r} has no {args.doc!r} document.")
    latest = goldfish.latest_review(root, found, args.doc)
    if latest is None:
        print(f"No fresh-eyes review of the {args.doc} yet.")
        return EXIT_OK
    for item in latest.findings:
        print(f"{item.severity}: {item.section} — {item.problem} — {item.fix} (lenses: {item.lens})")
    if not latest.findings:
        print("No findings.")
    print("Not run: " + (", ".join(latest.not_run) if latest.not_run else "none"))
    return EXIT_OK


def _export(root: Path, args) -> int:
    from whyline.sdlc import export

    result = export.export_pack(_docs(root), args.slug, Path(args.out).expanduser() if args.out else None)
    for path in result.files:
        print(f"Wrote {path}")
    for note in result.notes:
        print(note)
    return EXIT_OK if result.files else EXIT_ERROR


def _close(root: Path, args) -> int:
    from whyline.sdlc import close

    unaccepted = bool(getattr(args, "unaccepted", False))
    result = close.close(root, args.slug, unaccepted=True) if unaccepted else close.close(root, args.slug)
    if result.error:
        return _fail(result.error)
    print(f"Closed {args.slug}: " + (f"released v{result.version}" if result.version else "built"))
    return EXIT_OK


def _accept(root: Path, args) -> int:
    from whyline.sdlc import accept, docset, owner, record

    docs = _docs(root)
    found = docset.load(docs, args.slug)
    do_accept = bool(getattr(args, "do_accept", False))
    follow_ups = list(getattr(args, "follow_ups", None) or [])
    send_back = list(getattr(args, "send_back", None) or [])
    chosen_modes = sum([do_accept, bool(follow_ups), bool(send_back)])
    if chosen_modes > 1:
        return _fail("Choose only one of --accept, --follow-up, or --send-back.")

    if chosen_modes == 0:
        results = accept.ensure_results(root, docs, found)
        lines = accept.table(root, docs, found, results=results)
        if not lines:
            print("No acceptance criteria.")
            return EXIT_OK
        agent = args.agent or owner.agent_for(docs, found)
        readings = owner.read(root, docs, found, agent=agent)
        print(accept.format_table(lines, readings=readings))
        return EXIT_OK

    by = record._git_user(root)
    if do_accept:
        outcome = accept.decide(root, docs, found, "accept", by=by, reason=args.reason)
        print(f"Accepted {args.slug} ({outcome.accepted_at} by {outcome.accepted_by})")
        return EXIT_OK
    if follow_ups:
        outcome = accept.decide(root, docs, found, "follow_ups", by=by, follow_ups=follow_ups, reason=args.reason)
        print(f"Accepted {args.slug} with {len(outcome.backlog_rows)} follow-up(s)")
        return EXIT_OK
    outcome = accept.decide(root, docs, found, "send_back", by=by, criteria=send_back, reason=args.reason)
    reopened = ", ".join(outcome.reopened_tasks) or "none"
    print(f"Sent back {args.slug}: reopened {reopened}")
    if not outcome.reopened_tasks:
        print("No ticked task in the plan covers these criteria. Add one, or the relay has nothing to redo.")
    return EXIT_OK


def _check(root: Path, args) -> int:
    from whyline.sdlc import accept, docset, evidence

    docs = _docs(root)
    found = docset.load(docs, args.slug)
    results = evidence.run_checks(root, docs, found)
    lines = accept.table(root, docs, found, results=results)
    print(accept.format_table(lines))
    return EXIT_OK


def _pr(root: Path, args) -> int:
    from whyline.sdlc import close, docset, workspace

    docs = _docs(root)
    docset.load(docs, args.slug)
    if not args.yes:
        branch = workspace._current_branch(root)
        try:
            answer = input(f"Push {branch} to origin and open a pull request? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("Nothing pushed.")
            return EXIT_ERROR
    try:
        url = close.open_pr(root, docs, args.slug)
    except close.CloseError as error:
        return _fail(str(error))
    print(url)
    return EXIT_OK


def _trace(root: Path, args) -> int:
    from whyline.sdlc import docset, record, trace

    docs = _docs(root)
    found = docset.load(docs, args.slug)
    print(trace.coverage(docs, found).line())
    print(record.trace_table(root, docs, found))
    return EXIT_OK


def _done(root: Path, args) -> int:
    from whyline.sdlc import docset, done

    docs = _docs(root)
    lines = done.checklist(root, docs, docset.load(docs, args.slug))
    print(done.summary(lines))
    marks = {done.DONE: "done", done.NOT_DONE: "NOT DONE", done.NOT_APPLICABLE: "n/a"}
    for line in lines:
        print(f"{line.label}: {marks[line.state]}" + (f" — {line.detail}" if line.detail else ""))
    return EXIT_ERROR if done.pending(lines) else EXIT_OK


def _retro(root: Path, args) -> int:
    from whyline.sdlc import docset, retro

    docs = _docs(root)
    found = docset.load(docs, args.slug)
    result = retro.write(root, docs, found, agent=args.agent or retro.agent_for(found))
    print(result.path.read_text(encoding="utf-8"), end="")
    print(f"Saved: {result.path}")
    return EXIT_OK


def _rules(root: Path, args) -> int:
    from whyline.sdlc import retro

    docs = _docs(root)
    command = getattr(args, "rules_command", None)
    if command == "list":
        found = retro.rules(docs)
        for number, rule in enumerate(found, 1):
            print(f"{number}. {rule}")
        if not found:
            print("No plan rules yet.")
        return EXIT_OK
    if command == "add":
        if retro.add_rule(docs, args.text, from_slug="cli"):
            print("Added.")
            return EXIT_OK
        print("Not added: that rule is already there, or it is empty.")
        return EXIT_ERROR
    if command == "remove":
        print(f"Removed: {retro.remove_rule(docs, args.number)}")
        return EXIT_OK
    print("usage: whyline docs rules list|add|remove", file=sys.stderr)
    return EXIT_USAGE


def _owner(root: Path, args) -> int:
    from whyline.relaychat import agent_choice
    from whyline.sdlc import docset, owner

    docs = _docs(root)
    if args.clear:
        docset.set_default_product_owner(docs, None)
    elif args.agent:
        usable = agent_choice.choices(docs)
        if args.agent not in usable:
            return _fail(f"{args.agent} can't be the product owner; choose one of: {', '.join(usable) or 'none'}")
        docset.set_default_product_owner(docs, args.agent)
    chosen = docset.default_product_owner(docs)
    print(f"Product owner: {chosen}" if chosen else f"Product owner: {owner.agent_for(docs)} (the writer)")
    return EXIT_OK


def _backlog(root: Path, args) -> int:
    from whyline.sdlc import backlog

    docs = _docs(root)
    command = getattr(args, "backlog_command", None)
    if command == "list":
        found = backlog.rows(docs)
        if not found:
            print("No backlog items yet.")
            return EXIT_OK
        for row in found:
            print(f"{row.id} [{row.priority}, {row.size}, {row.status}] {row.title} — {row.outcome} ({row.source})")
        return EXIT_OK
    if command == "add":
        row = backlog.add(
            docs,
            title=args.title,
            outcome=args.outcome,
            priority=args.priority,
            size=args.size,
        )
        print(f"Added {row.id}: {row.title}")
        return EXIT_OK
    if command == "set":
        row = backlog.update(docs, args.id, **{args.field: args.value})
        print(f"Updated {row.id}: {args.field}={getattr(row, args.field, args.value)}")
        return EXIT_OK
    if command == "move":
        row = backlog.move(docs, args.id, args.before)
        print(f"Moved {row.id} ({row.priority})")
        return EXIT_OK
    if command == "drop":
        row = backlog.drop(docs, args.id, args.reason)
        print(f"Dropped {row.id}")
        return EXIT_OK
    if command == "groom":
        from whyline.sdlc import owner

        agent = args.agent or owner.agent_for(docs)
        proposal = owner.groom(docs, agent=agent)
        if proposal is None:
            print("No grooming proposal.")
            return EXIT_OK
        by_id = {row.id: row for row in backlog.rows(docs)}
        for pos, row_id in enumerate(proposal.order, 1):
            row = by_id.get(row_id)
            title = row.title if row else row_id
            reason = proposal.reasons.get(row_id, "")
            suffix = f" — {reason}" if reason else ""
            print(f"{pos}. {row_id}: {title}{suffix}")
        if not args.yes:
            try:
                answer = input("Use this order? [y/N] ")
            except EOFError:
                answer = ""
            if answer.strip().lower() not in ("y", "yes"):
                print("Order unchanged.")
                return EXIT_OK
        owner.apply(docs, proposal)
        print("Applied proposed order.")
        return EXIT_OK
    print("usage: whyline docs backlog list|add|set|move|drop|groom", file=sys.stderr)
    return EXIT_USAGE


def _agents(found) -> list[str]:
    return sorted({str(a) for a in found.roles.values() if a}) or ["claude"]


def _names(root: Path, args) -> int:
    from whyline.sdlc import docset, home

    found = docset.load(_docs(root), args.slug)
    agent = found.roles.get("writer") or "claude"
    for idea in home.suggest_names(root, found, agent=agent):
        print(f"{idea.name} ({idea.folder}) — {idea.reason}")
    return EXIT_OK


def _home(root: Path, args) -> int:
    from whyline.sdlc import docset, home, runner

    found = docset.load(_docs(root), args.slug)
    name = folder = parent = None
    if args.new:
        name = args.name or home.suggest_names(
            root, found, agent=found.roles.get("writer") or "claude")[0].name
        folder = args.folder or home.folder_name(name)
        parent = Path(args.parent).expanduser() if args.parent else home.last_parent()
    try:
        target = runner.choose_home(
            root, args.slug, choice="new" if args.new else "here", parent=parent,
            folder=folder, name=name, agents=_agents(found), progress=_progress)
    except home.HomeError as error:
        return _fail(str(error))
    print(f"Project home: {target}")
    if Path(target).resolve() != Path(root).resolve():
        print(f"Next: cd {target} && whyline docs resume {args.slug}")
    else:
        print(f"Next: whyline docs resume {args.slug}")
    return EXIT_OK


def _github(root: Path, args) -> int:
    from whyline.sdlc import docset, github_repo, home

    found = docset.load(_docs(root), args.slug)
    owner = args.owner or github_repo.default_owner(root)
    if not owner:
        return _fail("Could not find your GitHub login; pass --owner.")
    name = args.name or home.folder_name(found.name)
    private = not args.public
    print(github_repo.describe(owner, name, private))
    if not args.yes:
        try:
            answer = input("Continue? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() not in ("y", "yes"):
            print("Nothing created.")
            return EXIT_ERROR
    try:
        url = github_repo.create_repo(root, owner=owner, name=name, private=private, slug=args.slug)
    except github_repo.GithubRepoError as error:
        return _fail(str(error))
    print(url)
    return EXIT_OK


def _demo(root: Path, args) -> int:
    from whyline.sdlc import demo as demo_mod

    docs = _docs(root)
    spec = demo_mod.declared_for_set(docs, args.slug)
    if spec is None:
        print(demo_mod.NO_DEMO_MESSAGE)
        return EXIT_OK
    if spec.command:
        print(f"Demo command: {spec.command}")
        if demo_mod.approved(docs, args.slug) != spec.command:
            if not args.yes:
                try:
                    answer = input("Approve and run this demo command? [y/N] ")
                except EOFError:
                    answer = ""
                if answer.strip().lower() not in ("y", "yes"):
                    print("Demo not run.")
                    return EXIT_ERROR
            demo_mod.approve(docs, args.slug, spec.command)
        path = demo_mod.capture_command(root, docs, args.slug, spec.command)
        print(path.read_text(encoding="utf-8"), end="")
    if spec.screen:
        result = demo_mod.capture_screen(root, docs, args.slug, spec.screen)
        if isinstance(result, Path):
            print(f"Screenshot saved: {result}")
        else:
            print(result)
    return EXIT_OK


_COMMANDS = {
    "names": _names, "home": _home, "github": _github,
    "list": _list, "show": _show, "start": _start, "prd": _prd, "resume": _resume,
    "approve": _approve, "change": _change, "redo": _redo, "answer": _answer,
    "close": _close, "accept": _accept, "check": _check, "demo": _demo, "pr": _pr, "trace": _trace, "done": _done, "retro": _retro, "rules": _rules,
    "backlog": _backlog, "owner": _owner,
    "mode": _mode, "review": _review, "findings": _findings, "export": _export,
}


def run(args: argparse.Namespace) -> int:
    from whyline.sdlc.docset import DocSetError

    handler = _COMMANDS.get(getattr(args, "docs_command", None) or "")
    if handler is None:
        print("usage: whyline docs " + "|".join(_COMMANDS), file=sys.stderr)
        return EXIT_USAGE
    root = _root()
    if root is None:
        return _fail("This is not a git repository.")
    try:
        return handler(root, args)
    except (DocSetError, ValueError, OSError) as error:
        return _fail(str(error))
