"""Guard: the wave board delivers a finding to a neighbouring stream and stays quiet everywhere else.

The board exists for exactly one reason: to let an addition to the plan catch up with an ALREADY
RUNNING session — the plan is read once, at start, from its own worktree, and a later edit to it
never catches up with a live neighbour at all. The mechanism itself stays silent throughout — both
hooks swallow any surprise and exit with zero. So its breakage looks exactly like "the neighbour has
nothing to say" and shows up as nothing else. Hence checking behaviour, not file existence: real
scripts are run against their own board and their own state folder.

The properties everything rests on are checked by name:
  • the board lives in the repository's SHARED directory — otherwise a neighbour won't see it;
  • a stranger's entry doesn't reach the tab, its own reaches it exactly once — otherwise that's
    noise in context;
  • an open entry comes back after context is compacted — otherwise it's lost on long work;
  • no more than five are shown per turn, and the rest arrive on later turns — otherwise the sixth
    and beyond never arrive at all;
  • the addressee is checked against real worktrees — otherwise a finding lands in the void with a
    cheerful report;
  • a broken line doesn't swallow the next record;
  • the reminder on a plan edit names the tabs that checked in first, and says "unknown" about the
    rest — but never calls them closed.

Silence here is ambiguous: "nothing to show" and "the hook died" look the same. So wherever silence
is checked, the next thing checked is that the hook speaks up in the same environment.

The state of THIS machine doesn't affect the check: the trees liveness is checked against are set up
by the test itself, in its own temporary repository. The old check looked at the project's real live
trees and used to skip itself in exactly the state that exposed the defect.
"""

from __future__ import annotations

import ast
import functools
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import zip_longest
from pathlib import Path
from typing import Any

import pytest

# The toolkit doesn't live only here: there are five more copies, and each has its own path prefix
# down to the coordination folder (in the public repository, for one —
# localization/ru/parallel-streams/coordination and skills/parallel-streams/coordination, with no
# .claude/skills/ of this project at all). The old count of levels up (parents[4]) was a hardcoded
# prefix of this one project: in another copy it landed in the wrong folder, the tool wasn't found,
# and the whole suite went red without even starting — nobody was guarding the declared source of
# truth. The tests folder lives INSIDE coordination always and everywhere, so the toolkit's own
# folder is taken from the check's file — one level up, with no prefixes counted.
COORDINATION_DIR = Path(__file__).resolve().parent.parent


def _find_repo_root(start: Path) -> Path:
    """The repository root is the first folder up the tree that has a `.git` in it.

    It is needed not for finding the toolkit itself (that comes off the check's file, see
    COORDINATION_DIR above), but as the working folder for running the tool and for the checks tied
    to the make-up of THIS PARTICULAR project (Claude Code's settings, the waves profile). Copies of
    the toolkit sit at different depths from the root, so counting levels here would again be a
    hardcoded prefix — we look for the `.git` marker instead of counting folders. Not found (an
    archive with no history, say) — the fallback is the old count of levels from the check's file.
    """
    for candidate in start.parents:
        if (candidate / ".git").exists():
            return candidate
    return start.parents[4]


REPO_ROOT = _find_repo_root(Path(__file__).resolve())
SETTINGS = REPO_ROOT / ".claude" / "settings.json"
HOOKS_DIR = COORDINATION_DIR / "hooks"
TOOL = COORDINATION_DIR / "wave-board.ps1"
DELIVER = HOOKS_DIR / "deliver-wave-board.ps1"
NUDGE = HOOKS_DIR / "nudge-wave-plan-edit.ps1"

pwsh = shutil.which("pwsh")
needs_pwsh = pytest.mark.skipif(not pwsh, reason="pwsh not found — nothing to run the scripts with")


@pytest.fixture(autouse=True)
def claude_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The host's config directory — each check gets its own, and any outside session id is removed.

    ‼️ The suite is also run from inside the host, and the host puts its session id into the
    environment of every command. Without this fixture, any announcement in any check would write the
    REAL session of whoever runs the suite into the claim, and the tab record would go reading a
    transcript in their real config directory. Checks that need a session set it themselves — and put
    the transcript here too.

    The host also names the project its session started in (`CLAUDE_PROJECT_DIR`), and the hooks
    take that project for their own. Left in place, it would make the project of whoever runs the
    suite count as "ours" in every check; checks that run a hook name the stand-in project themselves.
    """
    folder = tmp_path / "claude-config"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(folder))
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    return folder


def settings() -> dict:
    """Claude Code's settings for THIS PARTICULAR project — read by the checks of the guards wired here.

    In another copy of the toolkit there may be no such file at all (the installer hasn't wired the
    guards in there yet) — then there is nothing to check against, and that has to be said with a
    skip rather than by dropping the check on an uncaught filesystem exception.
    """
    if not SETTINGS.exists():
        pytest.skip(
            f"this copy has no {SETTINGS} — Claude Code's settings for this project aren't set up, "
            "there's nothing to check the guards' wiring against"
        )
    return json.loads(SETTINGS.read_text(encoding="utf-8"))


def hooks_for(event: str) -> list[dict]:
    return [
        hook
        for entry in settings().get("hooks", {}).get(event, [])
        for hook in entry.get("hooks", [])
    ]


# The stub project's plans folder — DELIBERATELY not the one used in this repository. The toolkit
# promises portability: match the checks to one project's folder, and they'd fail in the very first
# other repository, and that failure would read as "the toolkit is broken".
STUB_PLANS = "planning/waves/"

# The plans folder of ANOTHER project — the very one that used to be hardcoded into the code. The
# stub profile doesn't name it, so to the toolkit it's just an ordinary folder: the guard must not
# count it as plans, and a neighbour editing the same files there must still count as an overlap.
ALIEN_PLANS = "docs/superpowers/plans/"


def profile_text(plans: str | None = STUB_PLANS, header: str = "## Plans") -> str:
    """The stub project's profile: with a plans folder, or with no such section at all."""
    head = "# Stub project profile\n\n## Isolation\n\nA separate tree per stream.\n"
    if plans is None:
        return head
    return f"{head}\n{header}\n\nWhere the wave plans live: `{plans}`.\n"


def plans_folder() -> str:
    """This project's own wave-plans folder — from its profile, not hardcoded in the check."""
    profile = REPO_ROOT / ".parallel-streams.md"
    if not profile.exists():
        return ""
    section = re.search(
        r"(?msi)^##\s+Plans\s*$(.*?)(?=^##\s|\Z)", profile.read_text(encoding="utf-8")
    )
    if not section:
        return ""
    for found in re.findall(r"`([^`]+)`", section.group(1)):
        value = found.strip().replace("\\", "/")
        if " " in value or (not value.endswith("/") and re.search(r"\.[A-Za-z0-9]{1,5}$", value)):
            continue
        return value if value.endswith("/") else value + "/"
    return ""


def test_delivery_guard_is_wired_to_both_events() -> None:
    """There are two gaps, and each is closed by its own event.

    Session start carries everything open (including after context compaction), an ordinary turn —
    only what's new. Drop either one and the mechanism goes half-silent, indistinguishable from
    silence.
    """
    for event, stage in (("SessionStart", "-Stage Start"), ("UserPromptSubmit", "-Stage Prompt")):
        commands = [hook.get("command", "") for hook in hooks_for(event)]
        wired = [cmd for cmd in commands if "deliver-wave-board.ps1" in cmd]
        assert wired, (
            f"the delivery guard isn't wired on {event} — a neighbour's finding won't reach the tab, "
            'and it will look exactly like "the neighbour has nothing to say"'
        )
        assert any(stage in cmd for cmd in wired), (
            f"on {event} the delivery guard runs without {stage} — the event will be handled by the wrong branch"
        )


def test_plan_edit_guard_is_wired_for_both_tools() -> None:
    """Half the edits go through one tool, half through the other: missing either one means silence.

    The folder in the condition is checked against the one THIS project's profile names: hardcoded in
    the check, it would fail this test in any other repository even though the channel would work
    correctly there. And it is anchored at the root of the file system, the form the installer
    writes: a condition without a leading slash is matched against the tab's CURRENT folder, and
    from a subfolder it never matches at all.
    """
    plans = plans_folder()
    if not plans:
        pytest.skip(
            "the project's profile doesn't name a wave-plans folder — the nudge guard has nothing to listen for"
        )
    filters = " ".join(
        hook.get("if", "")
        for hook in hooks_for("PreToolUse")
        if "nudge-wave-plan-edit.ps1" in hook.get("command", "")
    )
    assert filters, "the plan-edit guard isn't wired at all"
    for tool_name in ("Edit", "Write"):
        assert f"{tool_name}(//**/{plans}**)" in filters, (
            f"the plan-edit guard doesn't listen to {tool_name} — a plan edit will go through without the "
            "reminder that it won't reach a neighbour's live tab on its own"
        )


@needs_pwsh
def test_board_lives_in_the_shared_git_directory() -> None:
    """The board must live in the repository's shared directory, not in a worktree.

    That's the whole point of the location: the directory is the same for every tree (a neighbour sees
    the entry right away, no merge needed), it sits outside branches (won't get stuck inside someone
    else's claim), and it survives a tree being deleted along with the closed tab. Let the board move
    into a tree, and the mechanism becomes invisible to the very people it exists for.
    """
    assert pwsh
    done = subprocess.run(
        [pwsh, "-NoProfile", "-File", str(TOOL), "-Mode", "Path"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    path = done.stdout.strip().replace("\\", "/")
    assert "/.git/wave-board/" in path, (
        f"the board doesn't live in the repository's shared directory: {path}"
    )
    assert "/.claude/worktrees/" not in path, (
        f"the board moved inside a worktree ({path}) — neighbouring tabs won't see it"
    )


def tool(
    board: Path, *args: str, cwd: Path = REPO_ROOT, known: bool = False
) -> subprocess.CompletedProcess[str]:
    """Runs the board tool against the test's own separate board.

    Addressees in the tests are made up, so checking them against reality is worked around with an
    explicit switch: otherwise the tests would have to be tied to this one machine's real worktrees.
    `known=True` — when it's the check itself being checked.
    """
    assert pwsh
    argv = [pwsh, "-NoProfile", "-File", str(TOOL), *args, "-BoardPath", str(board)]
    if "Add" in args and not known:
        argv.append("-AllowUnknownStream")
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(cwd),
        timeout=60,
    )


def run_tool(board: Path, *args: str, cwd: Path = REPO_ROOT, known: bool = False) -> str:
    done = tool(board, *args, cwd=cwd, known=known)
    assert done.returncode == 0, done.stderr
    return done.stdout


def add(board: Path, to: str, title: str, cwd: Path = REPO_ROOT) -> str:
    """Places a finding and returns its id."""
    out = run_tool(board, "-Mode", "Add", "-To", to, "-Title", title, cwd=cwd)
    return out.split("id ")[1].split(")")[0].strip()


def deliver(board: Path, cwd: Path, stage: str, session: str) -> subprocess.CompletedProcess[str]:
    assert pwsh
    return subprocess.run(
        [pwsh, "-NoProfile", "-File", str(DELIVER), "-Stage", stage, "-BoardPath", str(board)],
        input=json.dumps({"session_id": session}),
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(cwd),
        timeout=60,
    )


def run_deliver(board: Path, cwd: Path, stage: str, session: str) -> str:
    done = deliver(board, cwd, stage, session)
    assert done.returncode == 0, done.stderr
    return done.stdout


def context_text(stdout: str) -> str:
    """The text the hook puts into the tab's context: it leaves as a single line of JSON."""
    stripped = stdout.strip()
    if not stripped.startswith("{"):
        return stdout
    return json.loads(stripped)["hookSpecificOutput"]["additionalContext"]


def bullets(text: str) -> list[str]:
    """Bullet lines in the hook's context (one per record or per tree)."""
    return [line for line in context_text(text).splitlines() if line.strip().startswith("•")]


@needs_pwsh
def test_record_travels_to_its_stream_and_only_there(tmp_path: Path) -> None:
    board = tmp_path / "board.jsonl"
    add(board, "feat/wave9-clock", "count the clock both directions")
    add(board, "feat/wave9-truth", "the flag defaults to cleared")

    # A tab knows itself by the name of its working folder — that's why the folder is named after
    # the stream.
    mine = tmp_path / "wave9-clock"
    mine.mkdir()
    first = run_deliver(board, mine, "Start", "s1")
    assert "count the clock both directions" in first, "the tab's own finding didn't reach it"
    assert "the flag defaults to cleared" not in first, (
        "a finding for ANOTHER stream reached the tab — that's noise in context, paid for on every "
        "turn until the work ends"
    )

    # Second turn: nothing new, so the guard must stay silent.
    assert run_deliver(board, mine, "Prompt", "s1").strip() == "", (
        "the finding was shown a second time — a repeat piles up in context and gets resent on every turn"
    )

    # The silence of "nothing to show" and the silence of "the hook died" look the same: both exit
    # with zero and empty output. The only thing that tells them apart is a live guard speaking up
    # for a new record.
    add(board, "wave9-clock", "late finding")
    assert "late finding" in run_deliver(board, mine, "Prompt", "s1"), (
        "after the silence the guard didn't speak up for a new record — so the silence was a "
        "breakage, not an absence of findings"
    )


@needs_pwsh
def test_closed_record_stops_travelling(tmp_path: Path) -> None:
    board = tmp_path / "board.jsonl"
    mark = add(board, "wave9-clock", "handled finding")

    # Only the ADDRESSEE closes it: a finding with a named address can only be closed by it —
    # closing such an entry is shared, and a stranger's hand would clear it at the real recipient's.
    mine = tmp_path / "wave9-clock"
    mine.mkdir()
    run_tool(board, "-Mode", "Done", "-Id", mark, cwd=mine)
    # Look up by ID, not by title: closing spawns an "acknowledged: ..." notice to the author, and
    # its title repeats the original one. Checking by title would confuse the two.
    assert f"[{mark}]" not in run_tool(board, "-Mode", "Show"), (
        "the closed finding stayed in the board listing"
    )
    assert run_deliver(board, mine, "Start", "s2").strip() == "", (
        "the closed finding keeps arriving in the tab — closing it would then be pointless"
    )


@needs_pwsh
def test_open_record_returns_after_context_is_compacted(tmp_path: Path) -> None:
    """Context compaction raises session start again — an open finding must come back.

    Otherwise it's lost exactly where the mechanism matters most: on long work, where compactions
    are frequent.
    """
    board = tmp_path / "board.jsonl"
    add(board, "wave9-clock", "still unhandled finding")
    mine = tmp_path / "wave9-clock"
    mine.mkdir()

    assert "still unhandled finding" in run_deliver(board, mine, "Start", "s3")
    assert run_deliver(board, mine, "Prompt", "s3").strip() == ""
    assert "still unhandled finding" in run_deliver(board, mine, "Start", "s3"), (
        "after context compaction the open finding didn't come back — and the old context already "
        "scrolled away"
    )


def crowd_the_board(board: Path, count: int) -> None:
    for number in range(count):
        add(board, "wave9-clock", f"finding {number}")


@needs_pwsh
def test_one_turn_shows_no_more_than_five_records(tmp_path: Path) -> None:
    """The display cap is five records per turn: more than that is a wall of text nobody keeps reading."""
    board = tmp_path / "board.jsonl"
    crowd_the_board(board, 7)
    mine = tmp_path / "wave9-clock"
    mine.mkdir()

    assert len(bullets(run_deliver(board, mine, "Start", "s-batch"))) == 5, (
        "one turn didn't show exactly five records — the cap isn't honored, and the tab's context "
        "gets resent on every turn"
    )


@needs_pwsh
def test_records_over_the_limit_arrive_on_the_next_turns(tmp_path: Path) -> None:
    """The sixth record and beyond must arrive on later turns, not vanish.

    The shown-log marks records as shown — mark ALL matching ones while showing only the first five,
    and the rest never arrives: not on the next turn, not after context compaction either.
    """
    board = tmp_path / "board.jsonl"
    crowd_the_board(board, 7)
    mine = tmp_path / "wave9-clock"
    mine.mkdir()

    first = run_deliver(board, mine, "Start", "s-rest")
    second = run_deliver(board, mine, "Prompt", "s-rest")
    seen = {number for number in range(7) if f"finding {number}" in first + second}
    assert seen == set(range(7)), (
        f"not all findings arrived, only {sorted(seen)} — records over the cap vanished for good"
    )
    assert len(bullets(second)) == 2, "the remainder didn't arrive on the next turn"


@needs_pwsh
def test_broadcast_reaches_everyone_but_its_author(tmp_path: Path) -> None:
    """`*` — every live tab except the one that posted: the author already knows their own finding.

    The author is learned from the record's field, and it's filled in from git. Git doesn't answer
    (the tab isn't launched from a repository) — the field must fall back to the working folder's
    name, or the finding would boomerang back to the author.
    """
    board = tmp_path / "board.jsonl"
    author = tmp_path / "wave9-clock"
    author.mkdir()
    other = tmp_path / "wave9-truth"
    other.mkdir()

    add(board, "*", "wave-wide finding", cwd=author)
    assert "wave-wide finding" in run_deliver(board, other, "Start", "s-all"), (
        'the "everyone" finding didn\'t reach the neighbouring tab'
    )
    assert run_deliver(board, author, "Start", "s-mine").strip() == "", (
        "the \"everyone\" finding came back to whoever posted it — that's noise in the author's context"
    )


@needs_pwsh
@pytest.mark.parametrize(
    ("addressed", "folder"),
    [
        ("feat/wave9-clock", "wave9-clock"),
        ("feat/wave9-clock", "feat+wave9-clock"),
        ("worktree-wave9-clock", "wave9-clock"),
    ],
)
def test_naming_forms_resolve_to_one_stream(tmp_path: Path, addressed: str, folder: str) -> None:
    """One stream gets called three ways, and all three must fold to the same key.

    Let the forms drift apart, and a finding addressed by branch wouldn't find a tab that knows
    itself by folder name — and it would look exactly like "the neighbour has nothing to say".
    """
    board = tmp_path / "board.jsonl"
    add(board, addressed, "finding under a different name form")
    mine = tmp_path / folder
    mine.mkdir()
    assert "finding under a different name form" in run_deliver(board, mine, "Start", "s-name"), (
        f'addressee "{addressed}" didn\'t resolve to working folder "{folder}"'
    )


def git(repo: Path, *args: str) -> None:
    done = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert done.returncode == 0, done.stderr


BEACON = Path(".claude") / ".cache" / "wave-board-alive.txt"

# Wave 7's trees: the first three have a fresh beacon, the rest have none or a stale one.
ALIVE = ("wave7-alpha", "wave7-beta", "wave7-gamma")
UNKNOWN = ("wave7-eta", "wave7-iota", "wave7-kappa", "wave7-lambda", "wave7-mu", "wave7-theta")


def set_beacon(tree: Path, hours_ago: float) -> None:
    """Sets a live tab's beacon to the needed freshness — the same way the delivery guard does."""
    mark = tree / BEACON
    mark.parent.mkdir(parents=True, exist_ok=True)
    mark.write_text("2026-08-21T10:00:00 probe-session\n", encoding="utf-8")
    when = time.time() - hours_ago * 3600
    os.utime(mark, (when, when))


@pytest.fixture(scope="module")
def wave_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A repository of its own with worktrees — the check doesn't depend on this machine's state.

    The reminder used to be checked against the project's live trees, and the test would skip itself
    in exactly the machine state that exposes the defect: when no "live" trees are visible at all.
    Here we set up the trees and the freshness of their beacons ourselves, so all three cases get
    checked — a tab that checked in, a tree with no mark, and a wave with no trees at all.

    The stub project's profile names ITS OWN plans folder and goes into the first commit: a worktree
    only sees what's committed, and the guard looks for the profile without stepping outside its own
    tree.
    """
    root = tmp_path_factory.mktemp("wave-repo")
    git(root, "init", "-b", "main")
    git(root, "config", "user.email", "test@example.com")
    git(root, "config", "user.name", "probe")
    (root / "readme.md").write_text("probe\n", encoding="utf-8")
    (root / ".parallel-streams.md").write_text(profile_text(), encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-m", "first")
    trees = ("wave7-here", *ALIVE, *UNKNOWN, "wave8-other", "wave6-lonely")
    for name in trees:
        git(root, "worktree", "add", "-b", f"feat/{name}", f".claude/worktrees/{name}")
    # A tree whose folder name and branch name diverge: their keys are different, and a stream that
    # knows itself by branch must be recognized by folder — and the other way around. The name
    # deliberately carries no wave number: it must not show up in the wave-scoped reminder lists.
    git(root, "worktree", "add", "-b", "feat/oddbranch-tab", ".claude/worktrees/oddfolder-tab")
    for name in ("wave7-here", *ALIVE, "wave8-other"):
        set_beacon(root / ".claude" / "worktrees" / name, 0.1)
    # A stale beacon means "unknown", not "alive": the tab was closed a day ago.
    set_beacon(root / ".claude" / "worktrees" / "wave7-theta", 13)
    return root


def here_of(repo: Path) -> Path:
    """The tree the check runs from: the reminder doesn't name itself in the list."""
    return repo / ".claude" / "worktrees" / "wave7-here"


def named_streams(text: str) -> list[str]:
    return re.findall(r"feat/wave\d+-[a-z]+", text)


@needs_pwsh
def test_tool_refuses_an_addressee_without_a_worktree(tmp_path: Path, wave_repo: Path) -> None:
    """The addressee is checked against real worktrees: otherwise a finding lands in the void with a
    cheerful report.

    It's easy to miss in three ways at once — name the stream in words, typo the branch, leave a
    stray trailing slash. All three look like success, because the entry really does get written.
    """
    board = tmp_path / "board.jsonl"
    here = here_of(wave_repo)
    for wrong in ("stream 3", "feat/wave7-alfa"):
        done = tool(
            board,
            "-Mode",
            "Add",
            "-To",
            wrong,
            "-Title",
            "misdirected finding",
            cwd=here,
            known=True,
        )
        assert done.returncode != 0, (
            f'the tool accepted a nonexistent addressee "{wrong}" and reported success'
        )
        assert "Wave Loose Ends" in done.stderr, (
            "the refusal doesn't say where to put a finding for a closed stream"
        )
    # In the hint, names come in their canonical short form — the very one -To accepts.
    assert (
        "wave7-alpha"
        in tool(
            board,
            "-Mode",
            "Add",
            "-To",
            "feat/wave7-alfa",
            "-Title",
            "off-target",
            cwd=here,
            known=True,
        ).stderr
    ), "the typo refusal didn't suggest the similar name, even though it's right there"
    assert not board.exists(), "an off-target entry still landed on the board"

    # A tree that's actually set up passes the check — otherwise the check would just forbid everything.
    add(board, "feat/wave7-alpha", "finding for a real tree", cwd=here)


@needs_pwsh
def test_tool_tells_whether_the_neighbour_tab_answered_recently(
    tmp_path: Path, wave_repo: Path
) -> None:
    """The report never promises delivery it can't know, and doesn't round in either direction.

    A fresh mark means "the tab worked recently", not "it's working right now": nothing clears the
    beacon on close, and a tab closed an hour ago still looks checked-in for half a day more. A firm
    "will get there on its own" is dangerous here — the finding's author would relax on it and never
    set up a task in the loose ends. A tree with no fresh mark is even more "unknown": the tab could
    have been closed, or never opened at all.
    """
    board = tmp_path / "board.jsonl"
    here = here_of(wave_repo)
    alive = run_tool(
        board,
        "-Mode",
        "Add",
        "-To",
        "feat/wave7-alpha",
        "-Title",
        "for the live one",
        cwd=here,
        known=True,
    )
    assert "checked in recently" in alive, (
        "about a tab with a fresh mark the report doesn't say the main thing — that it worked recently"
    )
    assert "most likely" in alive, (
        'the report promises delivery as a firm fact — but a beacon only means "worked in the last '
        'few hours": the tab could have been closed an hour ago, nothing clears the mark on close'
    )
    unknown = run_tool(
        board,
        "-Mode",
        "Add",
        "-To",
        "feat/wave7-eta",
        "-Title",
        "for the silent one",
        cwd=here,
        known=True,
    )
    assert "checked in recently" not in unknown, (
        "the report passes off a long-silent tab as one that just checked in"
    )
    assert "unknown" in unknown, (
        "the report doesn't admit it knows nothing about the neighbouring tab"
    )


@needs_pwsh
def test_tool_refuses_an_empty_addressee_even_with_the_bypass(tmp_path: Path) -> None:
    """An empty key (`feat/wave3-plan-clock/`) — always refused: such an entry would reach no one."""
    board = tmp_path / "board.jsonl"
    done = tool(
        board, "-Mode", "Add", "-To", "feat/wave3-plan-clock/", "-Title", "finding into the void"
    )
    assert done.returncode != 0, "the tool accepted an addressee whose key collapsed to empty"
    assert not board.exists(), "an entry with an empty addressee landed on the board"


@needs_pwsh
def test_a_broken_line_does_not_swallow_the_next_record(tmp_path: Path) -> None:
    """A broken record must not carry the next one down with it.

    Appending without a newline glues the new record onto the fragment: neither parses, and the tool
    still reports success — the finding is lost silently.
    """
    board = tmp_path / "board.jsonl"
    whole = json.dumps(
        {
            "id": "aaaa1111",
            "at": "2026-08-20T10:00:00",
            "to": "wave9-clock",
            "title": "first finding",
        },
        ensure_ascii=False,
    )
    board.write_text(whole + '\n{"id":"bbbb2222","at":"2026-08-2', encoding="utf-8")

    add(board, "wave9-clock", "second finding")
    show = run_tool(board, "-Mode", "Show")
    assert "first finding" in show, (
        "the broken record carried the previous one off the board with it"
    )
    assert "second finding" in show, (
        "the new record glued onto the fragment and didn't parse — yet the tool reported success"
    )


@needs_pwsh
def test_delivery_guard_stays_silent_on_a_wrong_stage(tmp_path: Path) -> None:
    """The hook's header promises "exits silently with zero on any surprise" — including its own launch.

    Parameter binding runs before the script body, so an invalid value used to return a nonzero code
    and dump the input JSON straight out.
    """
    assert pwsh
    board = tmp_path / "board.jsonl"
    add(board, "wave9-clock", "finding for this stream")
    # The working folder is the ADDRESSEE's folder: otherwise the hook would stay silent on any
    # stage, and the check would come back green even if stage parsing were gutted entirely.
    mine = tmp_path / "wave9-clock"
    mine.mkdir()
    call = json.dumps({"session_id": "s-stage", "tool_input": {"file_path": "secret"}})
    done = subprocess.run(
        [pwsh, "-NoProfile", "-File", str(DELIVER), "-Stage", "Nonsense", "-BoardPath", str(board)],
        input=call,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(mine),
        timeout=60,
    )
    assert done.returncode == 0, (
        "the hook returned a nonzero code — the harness will treat it as broken"
    )
    assert done.stdout.strip() == "", f"the hook dumped extra output: {done.stdout!r}"

    # In the SAME environment the correct stage must speak up — only then does the silence above mean
    # "wrong stage", not "nothing to show" or "the hook died".
    assert "finding for this stream" in run_deliver(board, mine, "Start", "s-stage"), (
        "the hook stayed silent on the correct stage too — so the silence on the wrong one proves nothing"
    )


@needs_pwsh
def test_cleanup_spares_the_live_session_and_runs_without_records(tmp_path: Path) -> None:
    """Log cleanup must not touch a live session's log — and must always run.

    A log's write time used to change only from new findings, and a long session may go without one
    for days: its log fell under cleanup, and everything already shown arrived all over again. The
    other half: cleanup sat AFTER the early exit and didn't run at all when the board was empty.
    """
    board = tmp_path / "board.jsonl"
    mark = add(board, "wave9-clock", "finding")
    mine = tmp_path / "wave9-clock"
    mine.mkdir()
    run_deliver(board, mine, "Start", "s-live")

    cache = mine / ".claude" / ".cache"
    journal = cache / "wave-board-shown-s-live.txt"
    assert journal.exists(), "the shown-log wasn't created — nothing now holds back repeats"
    ancient = cache / "wave-board-shown-ancient.txt"
    ancient.write_text("deadbeef\n", encoding="utf-8")
    stale = time.time() - 3 * 24 * 3600
    os.utime(journal, (stale, stale))
    os.utime(ancient, (stale, stale))

    # The finding got closed: nothing to show, and the hook used to exit BEFORE cleanup. Only the
    # addressee closes it — a stranger's hand would clear a named finding at the real recipient's.
    run_tool(board, "-Mode", "Done", "-Id", mark, cwd=mine)
    assert run_deliver(board, mine, "Prompt", "s-live").strip() == ""

    assert journal.exists(), (
        "cleanup carried off the live session's log — everything already shown will arrive again"
    )
    assert journal.stat().st_mtime > stale + 3600, (
        "the live session's mark isn't refreshed on the fly — in a day its log would fall under "
        "cleanup again"
    )
    assert not ancient.exists(), (
        "a long-closed session's log wasn't removed — cleanup doesn't run when there's nothing to show"
    )


@needs_pwsh
def test_board_can_be_compacted_and_warns_when_it_grows(tmp_path: Path) -> None:
    """The board is parsed whole on every turn of every tab — it must be possible to compact it.

    A closed record stays a line in the file forever: parsing gets more expensive, with nothing to
    show for it. So the display warns about a crowded board, and compaction keeps only what's open.
    """
    board = tmp_path / "board.jsonl"
    lines: list[str] = []
    for number in range(150):
        mark = f"old{number:05d}"
        lines.append(
            json.dumps(
                {
                    "id": mark,
                    "at": "2026-08-01T10:00:00",
                    "to": "wave9-clock",
                    "title": f"trivia {number}",
                },
                ensure_ascii=False,
            )
        )
        lines.append(json.dumps({"id": mark, "at": "2026-08-01T11:00:00", "done": True}))
    # The open record is appended as TEXT, not through the tool: adding a record compacts a crowded
    # board on its own (a separate test below), and there'd be nothing left to check here.
    lines.append(
        json.dumps(
            {
                "id": "openone",
                "at": "2026-08-01T12:00:00",
                "to": "wave9-clock",
                "title": "open finding",
            },
            ensure_ascii=False,
        )
    )
    board.write_text("\n".join(lines) + "\n", encoding="utf-8")

    assert "-Mode Compact" in run_tool(board, "-Mode", "Show"), (
        "the display doesn't warn about a crowded board — it gets parsed whole on every turn"
    )

    run_tool(board, "-Mode", "Compact")
    left = [line for line in board.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(left) == 1, f"after compaction the board has {len(left)} lines left instead of one"

    after = run_tool(board, "-Mode", "Show")
    assert "open finding" in after, "compaction carried off the open record"
    assert "-Mode Compact" not in after, "the warning stayed on the compacted board"


@needs_pwsh
def test_adding_a_record_compacts_a_crowded_board(tmp_path: Path) -> None:
    """A crowded board gets compacted by the act of adding a finding itself.

    A "please compact by hand" request is aimed at whoever came here for something else: they drop a
    finding for a neighbour and leave. The work is safe (it refuses on any doubt), so there's no
    reason to do it by hand — and every tab pays for a bloated board, parsing it whole on every turn.
    """
    board = tmp_path / "board.jsonl"
    lines: list[str] = []
    for number in range(150):
        mark = f"old{number:05d}"
        lines.append(
            json.dumps(
                {
                    "id": mark,
                    "at": "2026-08-01T10:00:00",
                    "to": "wave9-clock",
                    "title": f"trivia {number}",
                },
                ensure_ascii=False,
            )
        )
        lines.append(json.dumps({"id": mark, "at": "2026-08-01T11:00:00", "done": True}))
    board.write_text("\n".join(lines) + "\n", encoding="utf-8")

    out = run_tool(board, "-Mode", "Add", "-To", "wave9-clock", "-Title", "fresh finding")
    assert "compacted" in out, (
        "adding stayed silent about compaction — something erased silently is indistinguishable "
        "from something that was never there"
    )
    left = [line for line in board.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(left) == 1, f"after adding, the board has {len(left)} lines left instead of one"
    assert "fresh finding" in run_tool(board, "-Mode", "Show"), (
        "compaction carried off the very record the whole thing was for"
    )


def run_nudge(cwd: Path, file_path: str, session: str) -> subprocess.CompletedProcess[str]:
    """The nudge from the tab's folder, in a session started in that same folder.

    The kit this suite runs lies OUTSIDE every stand-in project — exactly a kit installed outside
    the project, whose settings carry a full path. Such a hook knows its project from the folder the
    session started in, and the host names that folder in `CLAUDE_PROJECT_DIR`.
    """
    assert pwsh
    env = dict(os.environ)
    env["CLAUDE_PROJECT_DIR"] = str(cwd)
    return subprocess.run(
        [pwsh, "-NoProfile", "-File", str(NUDGE)],
        input=json.dumps({"session_id": session, "tool_input": {"file_path": file_path}}),
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(cwd),
        env=env,
        timeout=60,
    )


@needs_pwsh
def test_plan_edit_guard_names_the_answering_tabs_first(wave_repo: Path) -> None:
    """The reminder narrows the choice down to those who checked in, but doesn't bury the rest.

    The delivery guard sets the mark in its own tree on every turn. A fresh mark — the tab is
    definitely alive; no mark — unknown (an old tab, the hook never reached it, work going on
    quietly), and passing that off as "the stream is closed" is not allowed: the finding would go
    into "Wave Loose Ends" past a live neighbour. Along the way this also checks a relative path — the
    hook used to exit silently on one.
    """
    done = run_nudge(here_of(wave_repo), f"{STUB_PLANS}2026-01-01-wave7-probe.md", "s-nudge-alive")
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip(), (
        "the reminder stays silent on a relative path — and plan edits arrive in that form too"
    )
    context = context_text(done.stdout)
    names = named_streams(context)
    assert names[:3] == [f"feat/{name}" for name in ALIVE], (
        f"the tabs that checked in aren't named first: {names}"
    )
    assert "feat/wave7-here" not in names, "the reminder suggests addressing a finding to itself"
    assert "feat/wave8-other" not in names, "the list has a neighbour from ANOTHER wave"
    assert "feat/wave6-lonely" not in names, "the list has a neighbour from ANOTHER wave"
    assert len(names) == 8, f"the cap of eight names isn't honored: {len(names)}"
    assert "and 1 more" in context, "the truncated list doesn't admit it left names out"
    assert "unknown" in context, (
        "a tree with no fresh mark is passed off as a live tab — the report promises what it doesn't know"
    )
    # Separately, about the freshness threshold: wave7-theta's mark is half a day old, and it no
    # longer counts as a live tab. Stop the threshold from working, and theta would land in the
    # fourth line's first spot.
    answered = [line for line in context.splitlines() if "marked themselves" in line]
    assert len(answered) == 1, "the line about tabs that checked in was lost or duplicated"
    assert named_streams(answered[0]) == [f"feat/{name}" for name in ALIVE], (
        f"the wrong tabs ended up counted as alive: {named_streams(answered[0])} — looks like the "
        "mark freshness threshold isn't working"
    )
    assert "Wave Loose Ends" in context, (
        "the reminder doesn't say where to put a finding for a closed stream — that's the rule's "
        "other half"
    )

    second = run_nudge(
        here_of(wave_repo), f"{STUB_PLANS}2026-01-01-wave7-probe.md", "s-nudge-alive"
    )
    assert second.stdout.strip() == "", (
        "the reminder repeats within the same session — a stream sees many plan edits, and the "
        "reminder is shown once"
    )


@needs_pwsh
def test_plan_edit_guard_does_not_bury_a_wave_without_beacons(wave_repo: Path) -> None:
    """A wave where not a single tab has checked in yet is "unknown", not "all closed".

    The old liveness signal (a worktree lock) made exactly this mistake: the mechanism silently
    declared every stream closed and steered the finding into "Wave Loose Ends" past the board.
    """
    done = run_nudge(here_of(wave_repo), f"{STUB_PLANS}2026-01-01-wave6-probe.md", "s-nudge-quiet")
    assert done.returncode == 0, done.stderr
    context = context_text(done.stdout)
    assert "feat/wave6-lonely" in context, (
        "a wave tree with no mark isn't named at all — the finding will go past a live neighbour"
    )
    assert "unknown" in context, (
        "nothing is said about a silent tree — that nothing is known about it"
    )
    assert "must be closed" not in context, (
        "a silent tree is declared a closed stream — that's exactly the claim the mechanism doesn't "
        "know to be true"
    )


@needs_pwsh
def test_plan_edit_guard_says_when_the_wave_has_no_worktrees(wave_repo: Path) -> None:
    """No trees for the wave at all — that IS "streams closed", and the finding's place is the loose ends."""
    done = run_nudge(here_of(wave_repo), f"{STUB_PLANS}2026-01-01-wave5-probe.md", "s-nudge-empty")
    assert done.returncode == 0, done.stderr
    context = context_text(done.stdout)
    assert named_streams(context) == [], (
        "for a wave with no trees the reminder still named someone's names"
    )
    assert "Wave Loose Ends" in context, (
        "doesn't say where to put a finding when there's no one to address"
    )


def stub_project(root: Path, name: str, profile: str) -> Path:
    """A stub project with its own profile: the plans folder is ITS OWN there, unlike this repository."""
    project = root / name
    project.mkdir(parents=True, exist_ok=True)
    git(project, "init", "-b", "main")
    (project / ".parallel-streams.md").write_text(profile, encoding="utf-8")
    return project


def stream_worktree(project: Path, name: str = "wave9-tree") -> Path:
    """A linked worktree of a stand-in project, where the kit puts one: inside the main folder.

    Everything in the project so far is committed first: a worktree sees only what is committed, and
    the commit guard reads the profile without stepping outside its own tree. The commit guard steps
    aside in the repository's main folder — it is not a stream — so a check of what the guard
    refuses in a stand-in repository is made here, in a worktree, where streams run.
    """
    git(project, "add", "-A")
    git(
        project,
        "-c",
        "user.email=test@example.com",
        "-c",
        "user.name=probe",
        "commit",
        "--allow-empty",
        "-m",
        "first",
    )
    git(project, "worktree", "add", "-b", f"feat/{name}", f".claude/worktrees/{name}")
    return project / ".claude" / "worktrees" / name


@needs_pwsh
def test_plan_edit_guard_takes_the_plans_folder_from_the_profile(wave_repo: Path) -> None:
    """The project's profile names the plans folder, not the guard's code.

    A folder hardcoded for one project is a silent breakage: in another project the condition never
    matches, the guard exits silently with zero, and it looks like "nothing to remind about".
    """
    here = here_of(wave_repo)
    mine = run_nudge(here, f"{STUB_PLANS}2026-01-01-wave7-probe.md", "s-profile-plans")
    assert mine.returncode == 0, mine.stderr
    assert mine.stdout.strip(), (
        "the guard stayed silent about a plan edit in the folder the project's profile named"
    )
    alien = run_nudge(here, f"{ALIEN_PLANS}2026-01-01-wave7-probe.md", "s-profile-alien")
    assert alien.stdout.strip() == "", (
        "the guard mistook a file in ANOTHER project's folder for a wave plan — the folder must be hardcoded"
    )


@needs_pwsh
def test_the_plans_section_is_found_whatever_the_case(tmp_path: Path) -> None:
    """The section heading is matched case-insensitively — a human writes the profile by hand.

    The section has two readers, the installer and the guard, and they must read it identically: let
    them diverge in case, and the installer would wire the guard to a folder the guard itself doesn't
    consider the plans folder — and the guard would stay silent forever.
    """
    project = stub_project(tmp_path, "lowercase-project", profile_text(header="## plans"))
    done = run_nudge(project, f"{STUB_PLANS}2026-01-01-wave7-probe.md", "s-lower-case")
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip(), (
        'the lowercase "## plans" heading wasn\'t found — the guard thinks the project has no plans'
    )


@needs_pwsh
def test_without_a_plans_section_the_guard_has_no_folder_at_all(tmp_path: Path) -> None:
    """No folder named means there is none — and no default falls back to another project's path.

    Otherwise the guard would treat files in a folder this project doesn't even know about as wave plans.
    """
    project = stub_project(tmp_path, "no-plans-project", profile_text(plans=None))
    quiet = run_nudge(project, f"{ALIEN_PLANS}2026-01-01-wave7-probe.md", "s-no-section")
    assert quiet.returncode == 0, quiet.stderr
    assert quiet.stdout.strip() == "", (
        "the guard spoke up about a plans folder the profile never named — the path was taken by default"
    )

    # Silence is ambiguous: "no folder" and "the guard died" look the same. Name the folder — and in
    # the same project the guard must speak up.
    (project / ".parallel-streams.md").write_text(profile_text(), encoding="utf-8")
    named = run_nudge(project, f"{STUB_PLANS}2026-01-01-wave7-probe.md", "s-no-section-then")
    assert named.stdout.strip(), (
        "the guard stays silent even after the folder was named — so the silence above was a breakage"
    )


@needs_pwsh
def test_delivery_guard_marks_its_worktree_alive(tmp_path: Path) -> None:
    """The live-tab beacon gets set on every turn — even when there's nothing to show.

    A neighbour tells a working tab apart from an abandoned tree by it. Set it only alongside showing
    a finding, and only the tab that already got something delivered would count as alive.
    """
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "wave9-clock"
    mine.mkdir()
    assert run_deliver(board, mine, "Prompt", "s-beacon").strip() == ""

    mark = mine / BEACON
    assert mark.exists(), (
        "the beacon wasn't set when there's no board at all — yet there was a turn"
    )
    assert "s-beacon" in mark.read_text(encoding="utf-8"), "the beacon doesn't show whose tab it is"

    stale = time.time() - 5 * 3600
    os.utime(mark, (stale, stale))
    run_deliver(board, mine, "Start", "s-beacon")
    assert mark.stat().st_mtime > stale + 3600, (
        "the beacon isn't refreshed on the fly — in half a day a live tab would count as silent"
    )


@needs_pwsh
def test_tool_refuses_a_blank_title(tmp_path: Path) -> None:
    """A title made of nothing but spaces would be seen by no one: display hides it, delivery skips it."""
    board = tmp_path / "board.jsonl"
    done = tool(board, "-Mode", "Add", "-To", "wave9-clock", "-Title", "   ")
    assert done.returncode != 0, "the blank title was accepted with a cheerful report"
    assert not board.exists(), "an invisible entry still landed on the board"


@needs_pwsh
@pytest.mark.parametrize(
    "args",
    [
        ("-Mode", "Add", "-Title", "finding with no addressee"),
        ("-Mode", "Add", "-To", "wave9-clock"),
        (
            "-Mode",
            "Done",
        ),
    ],
)
def test_tool_refuses_plainly(tmp_path: Path, args: tuple[str, ...]) -> None:
    """A human reads the refusal: PowerShell's exception frame tears up the text with line breaks and color."""
    board = tmp_path / "board.jsonl"
    done = tool(board, *args)
    assert done.returncode != 0, f"the tool accepted an incomplete call: {args}"
    assert "Exception" not in done.stderr, (
        f"the refusal came out wrapped in an exception frame instead of plain text: {done.stderr!r}"
    )
    assert "wave-board.ps1:" not in done.stderr, (
        "the refusal shows the script's innards — a human has to read it"
    )


def hold_the_board(board: Path, seconds: int = 30) -> subprocess.Popen[bytes]:
    """Holds the board with exclusive access — the way antivirus and a backup tool hold it for an instant.

    Returns the holder: it must be killed in a `finally`, or the file stays locked.
    """
    assert pwsh
    ready = board.parent / "holder-ready.txt"
    ready.unlink(missing_ok=True)
    script = (
        f"$s = [System.IO.File]::Open('{board}', 'Open', 'ReadWrite', 'None'); "
        f"Set-Content -LiteralPath '{ready}' -Value 'holding' -Encoding utf8; "
        f"Start-Sleep -Seconds {seconds}; $s.Dispose()"
    )
    holder = subprocess.Popen([pwsh, "-NoProfile", "-Command", script])
    deadline = time.time() + 30
    while time.time() < deadline:
        if ready.exists():
            return holder
        time.sleep(0.1)
    holder.kill()
    raise AssertionError("the board's holder never took the file — nothing to check")


@needs_pwsh
def test_compaction_refuses_when_the_board_cannot_be_read(tmp_path: Path) -> None:
    """A failed read must not look like an empty board — or compaction would wipe out every finding.

    Reading used to return an empty list both when the file is missing and when five attempts in a
    row failed to open it. Compaction only checked that the size hadn't changed — and it hadn't,
    nobody was appending — and replaced the board with an empty file, reporting "was 0 lines, now 0".
    """
    board = tmp_path / "board.jsonl"
    add(board, "wave9-clock", "a finding that must not be lost")
    before = board.read_text(encoding="utf-8")

    holder = hold_the_board(board)
    try:
        done = tool(board, "-Mode", "Compact")
        assert done.returncode != 0, "compaction ran blind, unable to read the board"
        assert "was 0 lines" not in done.stdout, "compaction reported an empty board"
        assert "couldn't read" in done.stderr, (
            f"the refusal didn't name the reason: {done.stderr!r}"
        )
    finally:
        holder.kill()
        holder.wait(timeout=30)

    assert board.read_text(encoding="utf-8") == before, (
        "the board changed even though it couldn't be read"
    )
    assert "a finding that must not be lost" in run_tool(board, "-Mode", "Show"), (
        "the finding vanished from the board"
    )


@needs_pwsh
def test_commands_report_a_locked_board_instead_of_calling_it_empty(tmp_path: Path) -> None:
    """A locked board is not an empty board, and not "already closed": the reason has to be named.

    A failed read used to turn into an empty list, and the tool would say "no open entries" or
    "maybe it's already closed" — exactly the opposite of the truth. Appending, after ten attempts,
    always said "board is busy", even when the disk had actually run out of space.
    """
    board = tmp_path / "board.jsonl"
    mark = add(board, "wave9-clock", "finding under lock")

    holder = hold_the_board(board)
    try:
        shown = tool(board, "-Mode", "Show")
        assert shown.returncode != 0, "the display passed off a locked board as one it had read"
        assert "No open entries on the wave board" not in shown.stdout, (
            "a locked board is shown as an empty one — that pushes toward filing a duplicate finding"
        )
        assert "couldn't read" in shown.stderr, (
            f"the display didn't name the reason: {shown.stderr!r}"
        )

        closing = tool(board, "-Mode", "Done", "-Id", mark)
        assert "already closed" not in closing.stdout, (
            'closing lied about "already closed" when the board simply couldn\'t be read'
        )
        assert closing.returncode != 0

        adding = tool(board, "-Mode", "Add", "-To", "wave9-clock", "-Title", "one more")
        assert adding.returncode != 0
        assert "Last reason:" in adding.stderr, (
            f"the append refusal didn't keep the real reason: {adding.stderr!r}"
        )
        # A human reads the reason, but system messages come in English.
        assert "the file is locked by another process" in adding.stderr, (
            f"the refusal reason stayed a raw system message: {adding.stderr!r}"
        )
        assert "being used by another process" not in adding.stderr
    finally:
        holder.kill()
        holder.wait(timeout=30)


@needs_pwsh
def test_compaction_refuses_a_board_that_parses_into_nothing(tmp_path: Path) -> None:
    """A non-empty file that parses into not a single record is a reason to stop, not to erase.

    That's what a garbled write, a foreign encoding, or a fragment all look like. Rewriting such a
    board means losing whatever might still be sitting in it.
    """
    board = tmp_path / "board.jsonl"
    board.write_text("something we don't understand\nand another line\n", encoding="utf-8")
    before = board.read_text(encoding="utf-8")

    done = tool(board, "-Mode", "Compact")
    assert done.returncode != 0, "compaction erased a board it parsed nothing out of"
    assert board.read_text(encoding="utf-8") == before, "the board was rewritten blind"


@needs_pwsh
def test_broadcast_closes_only_for_the_stream_that_closed_it(tmp_path: Path) -> None:
    """An "everyone" finding is handled by each addressee for themselves.

    A global close by id used to hide it from everyone at once: whoever handled it first, and the
    rest never saw it — especially the one with no turn or restart since it was added.
    """
    board = tmp_path / "board.jsonl"
    author = tmp_path / "wave9-author"
    author.mkdir()
    first = tmp_path / "wave9-clock"
    first.mkdir()
    second = tmp_path / "wave9-truth"
    second.mkdir()

    mark = add(board, "*", "wave-wide finding", cwd=author)
    assert "wave-wide finding" in run_deliver(board, first, "Start", "s-first")
    closing = run_tool(board, "-Mode", "Done", "-Id", mark, cwd=first)
    assert "for stream" in closing, "closing the broadcast entry didn't say that it's personal"

    assert run_deliver(board, first, "Start", "s-first-again").strip() == "", (
        "the stream that closed it keeps getting the handled finding"
    )
    assert "wave-wide finding" in run_deliver(board, second, "Start", "s-second"), (
        'the neighbour didn\'t see the "everyone" finding after another stream closed it — and it '
        "had had no turn at all since it was added"
    )

    board_view = run_tool(board, "-Mode", "Show")
    assert "wave-wide finding" in board_view, (
        "the display hid a finding not everyone has handled yet"
    )
    assert "wave9-clock" in board_view, "the display doesn't say who's already handled it"


@needs_pwsh
def test_show_for_a_stream_includes_what_is_addressed_to_everyone(tmp_path: Path) -> None:
    """A display scoped to a stream must include what's addressed to everyone: delivery will bring it.

    A false "no entries" pushes toward compacting the board or filing a duplicate finding.
    """
    board = tmp_path / "board.jsonl"
    author = tmp_path / "wave9-author"
    author.mkdir()
    add(board, "*", "wave-wide finding", cwd=author)
    add(board, "wave9-truth", "someone else's finding")

    view = run_tool(board, "-Mode", "Show", "-To", "wave9-clock")
    assert "wave-wide finding" in view, (
        'the stream-scoped display hid the "everyone" entry, though delivery will bring it to that tab'
    )
    assert "someone else's finding" not in view, (
        "the stream-scoped display dragged in an unrelated record"
    )


@needs_pwsh
def test_compaction_keeps_personal_closings_of_surviving_records(tmp_path: Path) -> None:
    """Compaction must not hand a stream back something it already handled.

    An "everyone" entry survives compaction while it hasn't been handled by everyone — and its named
    closings must survive right along with it, or the stream that handled it gets the finding again.
    """
    board = tmp_path / "board.jsonl"
    author = tmp_path / "wave9-author"
    author.mkdir()
    first = tmp_path / "wave9-clock"
    first.mkdir()
    second = tmp_path / "wave9-truth"
    second.mkdir()

    mark = add(board, "*", "wave-wide finding", cwd=author)
    run_tool(board, "-Mode", "Done", "-Id", mark, cwd=first)
    run_tool(board, "-Mode", "Compact")

    assert run_deliver(board, first, "Start", "s-after-compact").strip() == "", (
        "after compaction the handled finding came back to whoever closed it"
    )
    assert "wave-wide finding" in run_deliver(board, second, "Start", "s-other-after-compact"), (
        'compaction carried off an "everyone" entry that not everyone had handled yet'
    )


def now_minus(days: float) -> str:
    return (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")


def board_line(**fields: object) -> str:
    """A board line assembled by hand: the only way to fake an age that can't be set any other way."""
    record: dict[str, object] = {
        "id": "aaaa0001",
        "at": now_minus(0),
        "wave": "",
        "to": "*",
        "title": "finding",
        "where": "",
        "from": "wave9-author",
    }
    record.update(fields)
    return json.dumps(record, ensure_ascii=False)


def closing_line(mark: str, by: str = "", days_ago: float = 0) -> str:
    record: dict[str, object] = {"id": mark, "at": now_minus(days_ago), "done": True}
    if by:
        record["by"] = by
    return json.dumps(record, ensure_ascii=False)


@needs_pwsh
def test_broadcast_can_be_closed_for_everyone(tmp_path: Path) -> None:
    """An "everyone" finding must have a shared way out too: topic's closed — clear it for everyone at once.

    Without it the entry can't be removed from the board at all: a personal close only silences it
    for the one who closed it, compaction keeps it along with its named closings, and every NEW
    worktree gets it at start — even one with nothing to do with that wave.
    """
    board = tmp_path / "board.jsonl"
    author = tmp_path / "wave9-author"
    author.mkdir()
    first = tmp_path / "wave9-clock"
    first.mkdir()
    second = tmp_path / "wave9-truth"
    second.mkdir()

    mark = add(board, "*", "exhausted finding", cwd=author)
    closing = run_tool(board, "-Mode", "Done", "-Id", mark, "-ForAll", cwd=first)
    assert "for every addressee" in closing, (
        "the shared close didn't say it cleared the entry for everyone"
    )

    assert run_deliver(board, second, "Start", "s-after-forall").strip() == "", (
        "an entry cleared for everyone keeps arriving for neighbours"
    )
    assert "exhausted finding" not in run_tool(board, "-Mode", "Show"), (
        "an entry cleared for everyone stayed in the board listing"
    )
    run_tool(board, "-Mode", "Compact")
    assert "exhausted finding" not in board.read_text(encoding="utf-8"), (
        "compaction kept an entry that was cleared for everyone"
    )


@needs_pwsh
def test_stale_broadcast_stops_travelling(tmp_path: Path) -> None:
    """The shelf life is a fallback for when the global close was forgotten.

    A wave lives for weeks; a finding not handled in two weeks is as stale as the wave itself, and
    every tab in the project pays for it in context — including ones set up later with nothing to do
    with that wave.
    """
    board = tmp_path / "board.jsonl"
    board.write_text(
        board_line(id="stale001", at=now_minus(20), title="long-past finding")
        + "\n"
        + closing_line("stale001", by="wave9-clock", days_ago=19)
        + "\n",
        encoding="utf-8",
    )
    mine = tmp_path / "wave9-truth"
    mine.mkdir()

    assert run_deliver(board, mine, "Start", "s-stale").strip() == "", (
        'an expired "everyone" finding still reaches tabs'
    )
    assert "long-past finding" not in run_tool(board, "-Mode", "Show"), (
        "an expired finding is shown as open"
    )

    run_tool(board, "-Mode", "Compact")
    left = [line for line in board.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert left == [], f"compaction kept the expired record or its named closings: {left}"


@needs_pwsh
def test_addressed_record_never_goes_stale(tmp_path: Path) -> None:
    """The shelf life only touches "everyone" entries: an addressed one closes globally, and has a way out."""
    board = tmp_path / "board.jsonl"
    board.write_text(
        board_line(
            id="old00001",
            at=now_minus(40),
            to="wave9-clock",
            title="long-standing addressed finding",
        )
        + "\n",
        encoding="utf-8",
    )
    mine = tmp_path / "wave9-clock"
    mine.mkdir()
    assert "long-standing addressed finding" in run_deliver(
        board, mine, "Start", "s-old-addressed"
    ), "the shelf life silenced an addressed finding — and nobody had closed it"


@needs_pwsh
def test_show_tells_apart_open_closed_and_stale(tmp_path: Path) -> None:
    """The display tells three states apart: open, closed for you, expired.

    Otherwise it's unclear why a record sits in the file yet shows up nowhere, and why compaction
    sometimes removes it and sometimes doesn't.
    """
    board = tmp_path / "board.jsonl"
    board.write_text(
        "\n".join(
            [
                board_line(id="fresh001", title="fresh everyone finding"),
                board_line(id="mine0001", title="finding I handled"),
                closing_line("mine0001", by="wave9-clock"),
                board_line(id="stale002", at=now_minus(20), title="long-past finding"),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    view = run_tool(board, "-Mode", "Show", "-To", "wave9-clock")
    assert "fresh everyone finding" in view, "the open record vanished from the display"
    assert "finding I handled" not in view, "a handled record is shown as open"
    assert "closed for you" in view.lower(), (
        "the display doesn't say the record is closed specifically for this stream"
    )
    assert "expired" in view.lower(), "the display stays silent about expired records"


@needs_pwsh
def test_show_does_not_advise_compaction_that_would_remove_nothing(tmp_path: Path) -> None:
    """Advising a compaction that would remove nothing is wasted work and false hope."""
    board = tmp_path / "board.jsonl"
    lines = [
        board_line(id=f"open{number:04d}", to="wave9-clock", title=f"finding {number}")
        for number in range(220)
    ]
    board.write_text("\n".join(lines) + "\n", encoding="utf-8")

    view = run_tool(board, "-Mode", "Show")
    assert "-Mode Compact" not in view, (
        "the display recommends compaction even though there's nothing to remove — it would change nothing"
    )


@needs_pwsh
def test_compaction_reports_lines_it_could_not_parse(tmp_path: Path) -> None:
    """A dropped unreadable line must be named: something erased silently is indistinguishable from
    something that was never there."""
    board = tmp_path / "board.jsonl"
    board.write_text(
        board_line(id="good0001", to="wave9-clock", title="live finding")
        + "\na record fragment that doesn't parse\n",
        encoding="utf-8",
    )
    out = run_tool(board, "-Mode", "Compact")
    assert "lines not parsed and dropped: 1" in out.lower(), (
        f"compaction silently dropped the unreadable line: {out!r}"
    )
    assert "live finding" in board.read_text(encoding="utf-8"), (
        "compaction carried off the healthy record"
    )


@needs_pwsh
def test_show_for_a_stream_knows_both_of_its_names(tmp_path: Path, wave_repo: Path) -> None:
    """A stream is called by both branch and folder, and they fold to DIFFERENT keys when the names diverge.

    Closing writes the key by branch, while display was asked by folder name — and it didn't
    recognize the stream's own closing, showing a handled finding as open.
    """
    board = tmp_path / "board.jsonl"
    author = tmp_path / "wave9-author"
    author.mkdir()
    odd = wave_repo / ".claude" / "worktrees" / "oddfolder-tab"

    mark = add(board, "*", "finding for the two-named stream", cwd=author)
    run_tool(board, "-Mode", "Done", "-Id", mark, cwd=odd)

    # The display runs FROM the repository that has these trees: git only names both forms of the
    # stream's name there.
    view = run_tool(board, "-Mode", "Show", "-To", "oddfolder-tab", cwd=odd)
    assert "finding for the two-named stream" not in view, (
        "the display by folder name didn't recognize the closing recorded by that same tree's branch name"
    )
    assert "closed for you" in view.lower(), (
        "the display didn't count the record as closed for this stream"
    )


@needs_pwsh
def test_the_stream_that_closed_it_personally_can_still_close_it_for_everyone(
    tmp_path: Path,
) -> None:
    """Realizing the topic is exhausted is easiest for whoever just handled it.

    And that's exactly who used to get locked out: their own personal close hides the record from
    themselves, and the shared close already answered "nothing open" — the only way off the board
    was closed right in front of the one who needed it most.
    """
    board = tmp_path / "board.jsonl"
    author = tmp_path / "wave9-author"
    author.mkdir()
    first = tmp_path / "wave9-clock"
    first.mkdir()
    second = tmp_path / "wave9-truth"
    second.mkdir()

    mark = add(board, "*", "exhausted topic", cwd=author)
    run_tool(board, "-Mode", "Done", "-Id", mark, cwd=first)
    closing = run_tool(board, "-Mode", "Done", "-Id", mark, "-ForAll", cwd=first)
    assert "for every addressee" in closing, (
        "the stream that already handled the finding couldn't clear it for everyone — and it's the "
        "first to know the topic is exhausted"
    )
    assert run_deliver(board, second, "Start", "s-forall-after-personal").strip() == "", (
        "after clearing it for everyone the finding keeps arriving for neighbours"
    )


@needs_pwsh
def test_broadcast_with_a_broken_date_is_not_immortal(tmp_path: Path) -> None:
    """A corrupted date must not give an "everyone" entry immortality.

    A board line gets hand-edited, brought in by a different version of the tool — and the date ends
    up empty, numeric, or unparsable. The shelf life used to do nothing at all for such an entry: it
    was delivered to every NEW tree and survived compaction — that is, in a narrow case, it reopened
    exactly the hole the shelf life was built to close. The safe side is to treat it as expired: a
    finding with a corrupted date isn't fit to be acted on anyway.
    """
    board = tmp_path / "board.jsonl"
    board.write_text(
        "\n".join(
            [
                board_line(id="broke001", at="", title="finding with no date"),
                board_line(
                    id="broke002", at=1234567890, title="finding with a number instead of a date"
                ),
                board_line(
                    id="broke003",
                    at="the day before yesterday",
                    title="finding with a garbled date",
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    mine = tmp_path / "wave9-truth"
    mine.mkdir()

    assert run_deliver(board, mine, "Start", "s-broken").strip() == "", (
        "an entry with a corrupted date still gets delivered — and there's no way to clear it off the board"
    )
    view = run_tool(board, "-Mode", "Show")
    assert "finding with no date" not in view, "an entry with a corrupted date is shown as open"
    assert "corrupted" in view.lower(), (
        "the display stays silent about entries with a corrupted date — a human won't understand "
        "where the finding went"
    )

    run_tool(board, "-Mode", "Compact")
    left = [line for line in board.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert left == [], f"compaction kept entries with a corrupted date: {left}"


@needs_pwsh
def test_a_ten_day_old_broadcast_is_still_alive(tmp_path: Path) -> None:
    """The live edge of the shelf life: the two weeks the rules promise must be real.

    Quietly shortening it (14 → 1) is easy, and no test caught it: only the expired side was checked.
    Then an "everyone" finding would vanish before anyone got a chance to handle it, while the wave
    rules kept promising two weeks.
    """
    board = tmp_path / "board.jsonl"
    board.write_text(
        board_line(id="fresh010", at=now_minus(10), title="still-live everyone finding") + "\n",
        encoding="utf-8",
    )
    mine = tmp_path / "wave9-truth"
    mine.mkdir()

    assert "still-live everyone finding" in run_deliver(board, mine, "Start", "s-ten-days"), (
        "a ten-day-old finding wasn't delivered — the shelf life was shortened"
    )
    assert "still-live everyone finding" in run_tool(board, "-Mode", "Show"), (
        "a ten-day-old finding vanished from the display"
    )
    run_tool(board, "-Mode", "Compact")
    assert "still-live everyone finding" in board.read_text(encoding="utf-8"), (
        "compaction carried off a finding that's only ten days old"
    )


@needs_pwsh
def test_closing_the_same_record_twice_tells_the_truth(tmp_path: Path) -> None:
    """Closing your own record a second time must not lie about "cleared for everyone".

    A stream already silenced the "everyone" finding for itself; it closes again — and used to hear
    that it was cleared for everyone, or that it's expired, when neither happened. The answer must
    name the real state and point to the way out that actually exists.
    """
    board = tmp_path / "board.jsonl"
    author = tmp_path / "wave9-author"
    author.mkdir()
    first = tmp_path / "wave9-clock"
    first.mkdir()

    mark = add(board, "*", "finding for the double close", cwd=author)
    run_tool(board, "-Mode", "Done", "-Id", mark, cwd=first)
    again = run_tool(board, "-Mode", "Done", "-Id", mark, cwd=first)

    assert "for yourself" in again, f"closing again didn't name the real state: {again!r}"
    assert "-ForAll" in again, "closing again didn't suggest how to clear the record for everyone"
    assert "expired" not in again, "closing again lied about the record being expired"


@needs_pwsh
def test_show_counts_stale_records_of_the_asked_wave_only(tmp_path: Path) -> None:
    """The wave filter is the same one for the list and for the state counts — or the "expired" line lies."""
    board = tmp_path / "board.jsonl"
    board.write_text(
        "\n".join(
            [
                board_line(id="w9stale1", at=now_minus(20), wave="9", title="expired, wave 9"),
                board_line(id="w8stale1", at=now_minus(20), wave="8", title="expired, wave 8"),
                board_line(id="w9open01", wave="9", title="live, wave 9"),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    view = run_tool(board, "-Mode", "Show", "-Wave", "9")
    assert "live, wave 9" in view, "the open record of the wanted wave vanished"
    assert "expired (older than 14 days) — 1" in view, (
        f"the expired count counts another wave's records even though the list is filtered by wave: {view!r}"
    )


# ─────────────────────────────────────────────────────────────────────────────────────────────
# Claim registry: who is running a stream right now.
#
# The board answers "what was handed over", the registry answers "to whom, and is it alive". Without
# a registry, the address is inferred from a branch name, and names lie: in wave 6's plan two streams
# were assigned the same branch, while the tabs worked on different ones, and one tab had already
# repurposed a folder for other work.
# ─────────────────────────────────────────────────────────────────────────────────────────────


# ─────────────────────────────────────────────────────────────────────────────────────────────
# The registry AS A WHOLE: one read of every claim and four assertions over them.
#
# The suite's helpers used to walk the directory and take the FIRST record that matched by worktree
# folder, silently assuming there was only one match. While every folder had exactly one claim in
# the registry, that added up. Once superseded records appeared — the ones whose address another
# folder took — the first one to turn up stopped being the one being asked about: the suite would
# start pinning down the behaviour of a silenced record and miss the live one, silently and
# differently from run to run (nobody ever promised an order for a directory listing). Hence the
# rule: a helper takes the record that is NOT closed, and on an ambiguity it fails out loud — a
# silent choice here is the very defect the suite is there to catch.
#
# Beyond that, the whole-registry invariants live here. Before them not a single check in the suite
# looked at the registry as a whole: an edit to a tab's key could leave a ghost in it and fail no
# test at all. They are taken in the TAIL of every check (the `registry_invariants` fixture below),
# not as a separate test: a separate test would pin down one artificial scene, while what's needed
# is a watch over every announcing and releasing scenario — including ones nobody has written yet.
# ─────────────────────────────────────────────────────────────────────────────────────────────

# The succession field: the address's new owner names, in ITS OWN claim, the worktree folder that
# address was taken from. The mechanism writes it — but only where a takeover really happened:
# previous-version claims don't carry it at all, and a missing field reads as "there was no
# takeover", not as corruption.
#
# Next to the field the mechanism writes the MOMENT of the takeover (`taken_at`): it, and it alone,
# decides whether a takeover edge applies. A claim that began LATER than that moment isn't silenced
# by the edge — otherwise the previous folder could never announce again on the freed address, and
# returning an address by the same key would silence both sides at once.
#
# ‼️ The field name here and in the mechanism must match. Let them drift and the invariants stop
# seeing takeovers and go quiet in the very place they were built for: two records of one address
# start counting as lawful, and a silenced record as live.
TAKEN_FROM_FIELD = "taken_from"

# The moment of the takeover — the second half of the same point of agreement: without it a takeover
# edge can't be told from an eternal one, and the suite would drift from the mechanism in exactly the
# place where the mechanism stopped silencing fresh claims.
TAKEN_AT_FIELD = "taken_at"

# The list of this claim's PAST takeovers — the third half of the same point of agreement. The memory
# of a takeover lives in the taking folder's claim, and a folder has ONE claim: the moment that same
# folder took on the next stream, its file was rewritten, the edge vanished — and the abandoned record
# of the previous folder became the leader again, silently at that. The list carries the folder's
# previous claim's takeovers over into the new one, and each of its entries carries ITS OWN address:
# a past takeover's is not the one the claim has now.
#
# Inside a list entry live the same two names as the current takeover has (folder, moment), plus the
# wave and number of the address it was taken at.
PAST_TAKEOVERS_FIELD = "past_takeovers"

# The "who released it" trace in a record closed BY ADDRESS. Releasing your own doesn't write it —
# there the releaser and the owner are one and the same tab; here an outsider closed the record, and
# without the trace releasing an orphan would be indistinguishable from an honest release by the tab.
RELEASED_FROM_FIELD = "released_from"


def registry_dir(board: Path) -> Path:
    """This board's claim directory — the same place the tool itself looks for it."""
    return board.parent / "streams"


def folder_key(path: object) -> str:
    """The worktree folder in one shape: forward slashes, no trailing one, letter case ignored."""
    return str(path or "").replace("\\", "/").rstrip("/").lower()


def moment_of(raw: object) -> datetime | None:
    """A time out of a claim field; nothing honestly means "we don't know", not "the dawn of time".

    The difference matters: the decision whether a takeover edge applies rests on it. Let the suite
    invent a value and it would answer differently from the mechanism, pinning down the wrong thing.
    """
    try:
        return datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None


def read_claim_json(path: Path) -> dict[str, object] | None:
    """Parses a claim file; unreadable and unparseable give "no record", not a crash.

    The encodings tried are the ones the tool tolerates: a claim arrives in UTF-16 too, and with a
    byte order mark. Corruption (an empty file, one cut off halfway, a claim of another version) and
    a file held by a neighbour are lawful states of the suite — it sets them up deliberately; helpers
    must not fall over on them, and corruption has its own checks in the suite.
    """
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    for encoding in ("utf-8-sig", "utf-16"):
        try:
            parsed = json.loads(raw.decode(encoding))
        except (UnicodeDecodeError, ValueError):
            continue
        return parsed if isinstance(parsed, dict) else None
    return None


@dataclass(frozen=True)
class Takeover:
    """One takeover of an address: at WHICH address, from whose folder and when it was taken.

    ‼️ The address is kept in the takeover itself, not read off the claim as it stands now: the claim
    may have moved to another number since, or taken on the next stream, while the edge is still
    about the address it was taken at.
    """

    wave: str
    stream: str
    taken_from: str
    taken_at: datetime | None

    @property
    def address(self) -> str:
        return f"{self.wave}/{self.stream}".lower()


@dataclass
class ClaimRecord:
    """One parsed claim of the registry: its file and its fields."""

    file: Path
    fields: dict[str, object]

    @property
    def worktree(self) -> str:
        return folder_key(self.fields.get("worktree"))

    @property
    def address(self) -> str:
        """The stream address — the way neighbours will call it."""
        return f"{self.fields.get('wave', '')}/{self.fields.get('stream', '')}".lower()

    @property
    def addressed(self) -> bool:
        """Whether the record has an address at all: another version's claim may have neither."""
        return bool(self.fields.get("wave")) and bool(self.fields.get("stream"))

    @property
    def released(self) -> bool:
        return str(self.fields.get("state", "")) == "released"

    @property
    def taken_from(self) -> str:
        """The folder this claim took the address from; empty — there was no takeover."""
        return folder_key(self.fields.get(TAKEN_FROM_FIELD))

    @property
    def taken_at(self) -> datetime | None:
        """The moment of the takeover; empty — a previous-version claim, it carries no moment."""
        return moment_of(self.fields.get(TAKEN_AT_FIELD))

    @property
    def claimed_at(self) -> datetime | None:
        """The moment of announcing; empty — the claim was written by hand or its time won't parse."""
        return moment_of(self.fields.get("claimed_at"))

    @property
    def takeovers(self) -> list[Takeover]:
        """EVERY takeover of this record: the current one and each past one from the list.

        ‼️ The parsing must match the mechanism word for word. Duplicates of ONE takeover (the same
        address from the same folder) collapse, keeping the later one by time: an earlier moment
        silences less than it should — a victim's claim filed between two takeovers would slip out
        from under the edge. An unknown moment counts as the latest: an edge without a moment applies
        unconditionally. But takeovers of one address from DIFFERENT folders never collapse: those
        are different edges, and losing any of them resurrects its own victim.
        """
        moves: list[Takeover] = []
        if self.taken_from:
            moves.append(
                Takeover(
                    wave=str(self.fields.get("wave", "")),
                    stream=str(self.fields.get("stream", "")),
                    taken_from=self.taken_from,
                    taken_at=self.taken_at,
                )
            )
        listed = self.fields.get(PAST_TAKEOVERS_FIELD)
        for past in listed if isinstance(listed, list) else []:
            if not isinstance(past, dict):
                continue
            moves.append(
                Takeover(
                    wave=str(past.get("wave", "")),
                    stream=str(past.get("stream", "")),
                    taken_from=folder_key(past.get(TAKEN_FROM_FIELD)),
                    taken_at=moment_of(past.get(TAKEN_AT_FIELD)),
                )
            )
        found: dict[tuple[str, str], Takeover] = {}
        for move in moves:
            # A takeover with no address is not a takeover: there's nothing to silence by it, and
            # two addressless neighbours would meet on an "address" made of two blanks.
            if not move.wave or not move.stream or not move.taken_from:
                continue
            key = (move.address, move.taken_from)
            known = found.get(key)
            if known is not None and (known.taken_at or datetime.max) >= (
                move.taken_at or datetime.max
            ):
                continue
            found[key] = move
        return list(found.values())


def read_registry(folder: Path) -> list[ClaimRecord]:
    """The whole registry at once, in a stable order of file names."""
    records: list[ClaimRecord] = []
    try:
        files = sorted(folder.glob("*.json"))
    except OSError:
        return records
    for path in files:
        fields = read_claim_json(path)
        if fields is not None:
            records.append(ClaimRecord(file=path, fields=fields))
    return records


def names_of(records: list[ClaimRecord]) -> str:
    """Records on one line: by file name and folder the owner will find them in the registry."""
    return ", ".join(sorted(f"{record.file.name} (folder {record.worktree})" for record in records))


def supersessions(records: list[ClaimRecord]) -> tuple[set[int], list[str]]:
    """Who in the registry is silenced by a takeover — and everything that doesn't add up in them.

    ‼️ The parsing must match the mechanism word for word: let it drift and the suite starts pinning
    down behaviour the mechanism doesn't have, and staying quiet where the mechanism raises alarm.

    An edge runs from the claim that took the address to the claim it was taken from: the claim names
    another folder, and both share one address. The edge applies BY TIME: it fails to apply exactly
    when it is PROVEN that the victim's claim began LATER than the moment of the takeover. The
    takeover itself has no moment (a claim of an unreleased interim version doesn't carry one) — then
    the moment the taking record was ANNOUNCED is used, exactly as the mechanism does. If there's no
    such moment either, or the victim's announcing time is unknown, the edge applies: not knowing must
    not resurrect a ghost.

    Mutual edges (a return ring that fitted inside one second) are separated by the full ordering key
    — announcing time, and on a tie the tree's path: the edge of the SENIOR record survives. The same
    rule settles a dispute over a stream number, and it is the same for every tab.

    ‼️ Records with NO address take no part in takeovers at all — just as the mechanism skips them.
    Otherwise two addressless neighbours meet on an "address" made of two blanks, and the suite sees
    an edge that isn't there.

    ‼️ A RELEASED claim holds a takeover just as an open one does. The suite used to skip it ("the tab
    is gone, so there's nobody to take it from"), and that was its own mistake: the stream moved,
    honestly finished the work and released — while the abandoned record in the previous folder became
    the leader again and kept the address alive. The suite would then call such a scene a number
    issued twice, even though the records are linked by a takeover. A takeover is an event in an
    ADDRESS'S history, and releasing doesn't undo it.
    """
    order = [(record.claimed_at or datetime.max, record.worktree) for record in records]
    # ‼️ The moment is taken from THE TAKEOVER ITSELF, not from the claim's current fields: the same
    # record's past takeover happened at another time and was about another address.
    drawn = {
        (i, j): at
        for i, j, at in succession_edges(records)
        if not (at and records[j].claimed_at) or records[j].claimed_at <= at
    }

    taken_by: dict[int, tuple[int, datetime | None]] = {}
    for (i, j), at in sorted(drawn.items(), key=lambda edge: edge[0]):
        if (j, i) in drawn and order[i] > order[j]:
            continue
        known = taken_by.get(j)
        if known is not None:
            # Several takers — we call the last one the leader: the address is with them now. An
            # unknown moment counts as the latest, just as the mechanism has it.
            rival = (known[1] or datetime.max, records[known[0]].worktree)
            if rival >= (at or datetime.max, records[i].worktree):
                continue
        taken_by[j] = (i, at)
    superseded = set(taken_by)

    faults: list[str] = []
    for address, group in sorted(by_address(records).items()):
        here = {index for index, _ in group}
        if not here or not here <= superseded:
            continue
        # ‼️ A CIRCLE is when an address's records silence EACH OTHER: every one of them was silenced
        # by a record of that same address, itself silenced. The condition used to be just "every
        # record of the address is silenced", and back then that did mean a circle: only a neighbour
        # on the same address could silence an address's last record. With the memory of takeovers
        # that stopped being true — a record of ANOTHER address silences too (the folder took the
        # address, then took on the next stream) — and the assertion started shouting "circle" at the
        # most common lawful scene, the very one the change was made for. The scene "the address has
        # no leader left" has its own, fifth assertion, and it calls it by its proper name.
        if any(taken_by[index][0] not in here for index in here):
            continue
        faults.append(
            f"the takeover of address {address} runs in a circle — the records silence each other, "
            f"and not one leader is left: {names_of([record for _, record in group])}"
        )
    for j in sorted(superseded):
        alive = [records[i] for i, loser in drawn if loser == j and i not in superseded]
        if len(alive) > 1:
            faults.append(
                f"address {records[j].address} was taken from folder {records[j].worktree} twice "
                f"over ({names_of(alive)}) — which of these records leads, the registry doesn't say"
            )
    return superseded, faults


def by_address(records: list[ClaimRecord]) -> dict[str, list[tuple[int, ClaimRecord]]]:
    """Records by address — only those that have an address at all."""
    grouped: dict[str, list[tuple[int, ClaimRecord]]] = {}
    for index, record in enumerate(records):
        if record.addressed:
            grouped.setdefault(record.address, []).append((index, record))
    return grouped


def succession_edges(records: list[ClaimRecord]) -> list[tuple[int, int, datetime | None]]:
    """Takeover edges: who took an address from whom and WHEN — one per takeover per record.

    ‼️ An edge is built for every takeover — the current one and each past one — and the address is
    taken from THE TAKEOVER ITSELF. Otherwise the memory of a takeover lives exactly until the day
    that same folder is taken for the next stream: a folder has one claim file, it gets rewritten,
    and the abandoned record of the previous folder becomes the leader again.

    ‼️ A takeover with no moment — we take the moment the taking record was ANNOUNCED, exactly as the
    mechanism does. An unconditional edge locked the address behind the victim forever: however many
    times it announced again, the edge silenced each of its fresh claims, and the way out printed for
    it didn't work. Only an unreleased interim version could write a succession field with no moment,
    and it wrote both fields at the very same instant of announcing — so nothing is lost by the
    substitution.
    """
    found: list[tuple[int, int, datetime | None]] = []
    for i, taker in enumerate(records):
        for move in taker.takeovers:
            at = move.taken_at if move.taken_at is not None else taker.claimed_at
            for j, loser in enumerate(records):
                if i == j or loser.worktree != move.taken_from or loser.address != move.address:
                    continue
                found.append((i, j, at))
    return found


def held_addresses(record: ClaimRecord) -> set[str]:
    """Addresses this record ever held: the current one and each one it took before.

    They're needed for an address's HISTORY, not for silencing. A folder gets reused: a record that
    once took an address may be running a different stream today — but it hasn't gone anywhere from
    that address's history, and without it a chain of takeovers snaps right in the middle.
    """
    found = {record.address} if record.addressed else set()
    return found | {move.address for move in record.takeovers}


def succession_links(records: list[ClaimRecord]) -> set[tuple[int, int]]:
    """Pairs "taker — victim": a claim names another worktree folder, and both share one address.

    ‼️ Time isn't asked about here at all, and that's no oversight. Whether an edge applies is a
    separate question (`supersessions` settles it), while the LINK between the records stays forever:
    it is what tells one stream's history apart from one number issued to two different streams.

    ‼️ And for the same reason the victim is recognized here BY ITS WHOLE HISTORY of addresses, not by
    its current one: the middle folder of an A→B→C chain may have taken on another stream since, and
    C's link to A would otherwise snap — the suite would call one number issued twice where this is
    one history.
    """
    links: set[tuple[int, int]] = set()
    for i, taker in enumerate(records):
        for move in taker.takeovers:
            for j, loser in enumerate(records):
                if i == j or loser.worktree != move.taken_from:
                    continue
                if move.address not in held_addresses(loser):
                    continue
                links.add((i, j))
    return links


def succession_roots(records: list[ClaimRecord], links: set[tuple[int, int]]) -> dict[int, int]:
    """Each record's succession group root. Groups are counted over the WHOLE registry.

    ‼️ Over the whole one, not over the records of a single address: two records of an address may be
    linked THROUGH a third that is running a different stream today (the middle folder of a chain of
    takeovers, having taken on the next job). Were we to count groups within an address, such a chain
    would fall into two — and the suite would call one number issued twice where this is one history
    of one stream.
    """
    parent = {index: index for index in range(len(records))}

    def root(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    for taker, loser in sorted(links):
        parent[root(taker)] = root(loser)
    return {index: root(index) for index in parent}


def registry_faults(folder: Path) -> list[str]:
    """Five assertions about the registry as a whole — one line per violation.

    1. No more than one LEADING record per address (a leader is one that is neither closed nor
       superseded). Two leaders mean who gets a finding is decided by the directory listing's order.
    2. No more than one unclosed claim per worktree folder: the second one either erased the first or
       doubles that folder's stream as seen from outside.
    3. Every superseded record has exactly one superseding record, and the takeover doesn't run in a
       circle: a circle is when every record of the address is silenced and each was silenced by a
       record of THAT SAME address.
       ‼️ The superseding record may itself be superseded: an A→B→C chain of takeovers is lawful, both
       A and B are silenced in it, and one C leads. And ‼️ "every record of the address is silenced" is
       NOT in itself a circle: a record of another address silences too — the folder took the address,
       then took on the next stream. The fifth assertion speaks about that scene, and by its own name.
    4. No number ever taken in a wave gets issued a second time — neither after a release nor after a
       takeover: every record of one address must be ONE stream, linked by takeovers.
    5. An address that has claims open in their own files has at least one LEADING record. Zero
       leaders with live files is a tab that doesn't exist from the outside: it believes it is running
       the stream, while accepting a finding for that address will refuse.

    Records with neither an address nor a worktree folder don't count: that's what a claim of another
    version looks like, and it isn't treated as corruption — that is settled separately in a decision.
    """
    records = read_registry(folder)
    superseded, faults = supersessions(records)

    leading: dict[str, list[ClaimRecord]] = {}
    per_folder: dict[str, list[ClaimRecord]] = {}
    for i, record in enumerate(records):
        if record.worktree and not record.released:
            per_folder.setdefault(record.worktree, []).append(record)
        if record.addressed and i not in superseded and not record.released:
            leading.setdefault(record.address, []).append(record)

    doubled: set[str] = set()
    for address, found in sorted(leading.items()):
        if len(found) > 1:
            doubled.add(address)
            faults.append(
                f"address {address} is led by {len(found)} records at once ({names_of(found)}) — "
                "which of them a finding reaches is decided by the directory listing's order"
            )
    # ‼️ The mirror trouble of the same kind: an address has records open in their own files, and not
    # one leader. That's what a tab that doesn't exist from the outside looks like: its file is open,
    # it believes it is running the stream, while accepting a finding for that address will refuse and
    # the delivery hook will bring nothing. Nobody guarded this with a watch of its own: a takeover
    # circle is only caught when ALL the address's records are silenced, and the moment one of them is
    # released the scene went through in silence.
    for address, group in sorted(by_address(records).items()):
        if address in leading:
            continue
        orphans = [record for _, record in group if not record.released]
        if orphans:
            faults.append(
                f"address {address} has no leading record left, and there are unclosed claims "
                f"({names_of(orphans)}) — those tabs don't exist from the outside"
            )
    for here, found in sorted(per_folder.items()):
        if len(found) > 1:
            faults.append(
                f"folder {here} has {len(found)} unclosed claims at once ({names_of(found)}) — "
                "that folder's stream is doubled as seen from outside"
            )
    # ‼️ A number taken in a wave doesn't get issued a second time. Records of one address linked by
    # succession are ONE stream's history: a move, a chain of moves, an address returned by the same
    # key, and the previous folder announcing on an honestly released address. The link is looked at
    # here WITHOUT time: whether the edge still applies is a separate question, while the link stays
    # forever. Two unlinked groups on one address are exactly two different streams with one name.
    roots = succession_roots(records, succession_links(records))
    for address, group in sorted(by_address(records).items()):
        if address in doubled:
            continue
        if len({roots[index] for index, _ in group}) > 1:
            faults.append(
                f"number {address} was issued twice ({names_of([record for _, record in group])}): "
                "the records aren't linked by a takeover, so these are two streams with one address"
            )
    return faults


def assert_registry_invariants(board: Path) -> None:
    """Takes this board's registry invariants. Lists ALL violations, not the first one it meets."""
    folder = registry_dir(board)
    faults = registry_faults(folder)
    assert not faults, "the claim registry contradicts itself ({}):\n  • {}".format(
        folder, "\n  • ".join(faults)
    )


class RegistryWatch:
    """The registry watch in a check's tail — and an explicit refusal of it, named by its reason."""

    def __init__(self) -> None:
        self.waived = ""

    def waive(self, reason: str) -> None:
        """Waives the watch for THIS check. The reason is spelled out: no silent skipping."""
        self.waived = reason


@pytest.fixture(autouse=True)
def registry_invariants(tmp_path: Path) -> Iterator[RegistryWatch]:
    """The registry invariants are taken in the tail of EVERY check, not as a separate test.

    A separate test would pin down one artificial scene. What's needed instead is a watch over every
    announcing and releasing scenario — including the ones that get written after this change — or a
    future change will leave a ghost in the registry and fail no test at all. So the check runs by
    itself, over every registry set up inside the test's temporary folder, and there's no need to add
    it to a new scenario.

    There is exactly one way to opt out: ask for this fixture and say the reason out loud —
    `registry_invariants.waive("why")`. There is no silent skip: a broken invariant must be either
    fixed or named.
    """
    watch = RegistryWatch()
    yield watch
    if watch.waived:
        return
    for folder in sorted(tmp_path.rglob("streams")):
        if folder.is_dir():
            assert_registry_invariants(folder.parent / "board.jsonl")


# ‼️ The ONE ledger of waivers of the registry watch: check name → why the guard is off.
#
# It exists because the previous ledger lived as a comment on one of the checks and was WRONG: the
# comment insisted this was "the only place in the suite where the invariant is deliberately off",
# and there were six such places. The whole discipline of waivers rests on that bookkeeping — wrong
# bookkeeping is worse than none: the reader believes the comment and doesn't go looking at the rest.
#
# There are three kinds of place, and they must not be confused.
#   • Checks of SCENARIOS where the registry is deliberately contradictory and the mechanism is what's
#     under test. All of them assemble a doubled address BY HAND (`put_claim`) — that's what the
#     legacy of defect 1 looks like in a registry the change is being rolled out onto. The mechanism
#     itself can no longer double an address: the folder rule refuses BEFORE writing. Nor does the
#     mechanism take the legacy apart silently — display shouts about it in a loud line, and it is the
#     take-over key that clears it, by a human's decision.
#   • Checks of THE GUARD ITSELF: they assemble registries by hand and ask whether it catches them.
#     Waiving the watch there is needed for good — otherwise the guard would fall over on its own
#     laboratory scenes.
#   • Scenes where an address ENDED with no leading record, and that is the right outcome: the stream
#     moved and in the new folder released or moved on further, while the abandoned record of the
#     previous folder stayed open. The invariant "an address has a leading record" is deliberately
#     waived there — it exists precisely so that such scenes can't be set up SILENTLY; what's checked
#     is exactly that they are spoken about out loud: display shouts, accepting a finding refuses,
#     announcing doesn't report plain success.
#
# The list is checked by machine (a check below), so it can no longer go stale in silence.
WAIVED_SCENES: dict[str, str] = {
    # Scenarios: the registry is contradictory on purpose, the mechanism is what's under test.
    "test_show_keeps_one_order_on_the_same_registry": (
        'the invariant "one leading record per address": two records of one address are assembled '
        "by hand as the legacy of a defect — the completeness of display's order is checked on them"
    ),
    "test_show_shouts_about_a_doubled_address": (
        'the invariant "one leading record per address": the doubling is assembled by hand — what\'s '
        "checked is that display shouts about it instead of staying quiet"
    ),
    "test_adding_a_finding_to_a_doubled_address_says_it_may_reach_the_wrong_tab": (
        'the invariant "one leading record per address": the doubling is assembled by hand as the '
        "legacy of a defect — what's checked is that accepting a finding shouts too, not just display"
    ),
    "test_a_reclaim_that_names_only_the_wave_keeps_its_seniority": (
        'the invariant "one leading record per address": the rival for the same number is assembled '
        "by hand, and what's checked is exactly that the tab does NOT give the address up. The folder "
        "rule deliberately doesn't separate this pair: the number here is INHERITED from the tab's own "
        "previous record, that is, it stays issued, and the folder rule doesn't extend to an issued "
        "number — there a number may move, and the yield ring settles the dispute"
    ),
    # Checks of the guard itself: the registries are assembled by hand, the guard is the subject.
    "test_registry_invariants_catch_a_doubled_address": (
        "the watch is off entirely: the registry is contradictory on purpose, the guard is the subject"
    ),
    "test_registry_invariants_catch_every_broken_shape": (
        "the watch is off entirely: the registries are contradictory on purpose, the guard is the subject"
    ),
    "test_registry_invariants_pass_the_registries_the_tool_really_makes": (
        "the watch is off entirely: the registries are assembled by hand, what's checked is the "
        "guard's silence on lawful ones"
    ),
    "test_registry_invariants_catch_an_address_without_a_leader": (
        "the watch is off entirely: the registry is contradictory on purpose, the guard is the subject"
    ),
    "test_show_shouts_about_an_address_left_without_a_leader": (
        "the watch is off entirely: the registry is assembled by hand as exactly that scene — what's "
        "checked is that display shouts about it"
    ),
    # Scenes of an address's lawful end: no leading record is left, and that is the outcome checked.
    "test_a_finding_for_a_released_stream_is_refused_even_after_the_address_moved": (
        'the invariant "an address has a leading record": the stream moved and honestly released in '
        "the new folder, while the abandoned record of the previous folder stayed open — what's "
        "checked is that a finding for such an address is refused"
    ),
    "test_a_move_outlives_the_folder_taken_by_the_next_stream": (
        'the invariant "an address has a leading record": the stream moved, released, and the folder '
        "was taken for the next one — what's checked is that the previous folder's ghost doesn't "
        "become the leader"
    ),
    "test_the_answer_names_the_folder_where_the_address_really_went": (
        'the invariant "an address has a leading record": the stream moved along a chain and ended '
        "in the last folder — what's checked is which folder gets named to the victim"
    ),
    "test_a_dead_end_is_never_printed_as_the_way_out": (
        'the invariant "an address has a leading record": the stream moved and ended there — what\'s '
        "checked is that the way out printed to the victim works, instead of advising a key with "
        "nothing left to take"
    ),
    "test_the_invariant_never_calls_a_lawful_move_a_circle": (
        "the watch is off entirely: the registry is assembled by hand as exactly that scene — the "
        "guard is the subject, and what's checked is by what NAME it calls the scene"
    ),
    "test_the_older_copy_keeps_the_memory_of_past_moves_it_does_not_understand": (
        'the invariant "an address has a leading record": the same scene of an address\'s lawful end '
        "— what's checked is that a move by an older copy of the toolkit doesn't erase the memory"
    ),
}


def test_every_waiver_of_the_registry_watch_is_listed_in_the_ledger() -> None:
    """The ledger of waivers is checked by machine: the list above must match the suite's code.

    It used to be a comment, and the comment lied: it named one place, and there were six. A comment
    goes stale in silence — the reader believes it and doesn't go recounting — and the whole
    discipline rests on that bookkeeping: waiving an invariant is allowed as long as it is named and
    explained.

    So the list became the only one, and the reconciliation became mechanical: add a waiver and fail
    to write it down (or write one down and then drop the waiver) — the check fails and names the
    discrepancy by name.
    """
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8"))
    waived: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or not node.name.startswith("test_"):
            continue
        for inner in ast.walk(node):
            if (
                isinstance(inner, ast.Call)
                and isinstance(inner.func, ast.Attribute)
                and inner.func.attr == "waive"
                and isinstance(inner.func.value, ast.Name)
                and inner.func.value.id == "registry_invariants"
            ):
                waived.add(node.name)

    listed = set(WAIVED_SCENES)
    assert waived == listed, (
        "the ledger of waivers has drifted from the suite's code — bookkeeping you can't trust is "
        "worse than none.\n  waived but not listed: {}\n  listed but never waived: {}"
    ).format(sorted(waived - listed) or "none", sorted(listed - waived) or "none")


def put_claim(folder: Path, file_name: str, **fields: object) -> Path:
    """Puts a claim of the given shape into the registry — that's how a scene the tool won't make gets
    assembled.

    The FILE's name is given first and positionally: the claim itself also has a "stream name" field,
    and were they called the same, the second would become impossible to express.
    """
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{file_name}.json"
    path.write_text(json.dumps(fields, ensure_ascii=False), encoding="utf-8")
    return path


def open_claim(
    worktree: str, wave: str = "wave9", stream: str = "3", **extra: object
) -> dict[str, object]:
    """The fields of an unclosed claim — a blank for artificial registry scenes."""
    return {"wave": wave, "stream": stream, "worktree": worktree, "state": "open", **extra}


def test_registry_invariants_catch_a_doubled_address(
    tmp_path: Path, registry_invariants: RegistryWatch
) -> None:
    """Two leading records of one address — the guard must FAIL and name the address.

    This is the proof of the guard itself: without it, it could go green in silence on any registry,
    and the whole idea of invariants would come down to lines of code that guard nothing.
    """
    registry_invariants.waive("the registry is contradictory on purpose — the guard is under test")
    board = tmp_path / "board.jsonl"
    folder = registry_dir(board)
    put_claim(folder, "first", **open_claim(str(tmp_path / "first")))
    put_claim(folder, "second", **open_claim(str(tmp_path / "second")))

    with pytest.raises(AssertionError) as fault:
        assert_registry_invariants(board)
    assert "wave9/3" in str(fault.value), (
        f"the guard failed but didn't name the doubled address — nowhere to look for it: {fault.value}"
    )


def test_registry_invariants_catch_every_broken_shape(
    tmp_path: Path, registry_invariants: RegistryWatch
) -> None:
    """The other three assertions guard too, instead of just being listed.

    The scenes are assembled by hand: the tool doesn't make registries like these today — that's the
    point, the guard is set up against a change that starts making them.
    """
    registry_invariants.waive(
        "the registries are contradictory on purpose — the guard is under test"
    )
    scenes: dict[str, dict[str, dict[str, object]]] = {
        "two unclosed claims of one folder": {
            "first": open_claim("d:/tree", stream="3"),
            "second": open_claim("d:/tree", stream="4"),
        },
        "the number was issued a second time after a release": {
            "released": open_claim("d:/first", state="released"),
            "new": open_claim("d:/second"),
        },
        "the address was taken from one folder twice": {
            "previous": open_claim("d:/first"),
            "one": open_claim("d:/second", taken_from="d:/first"),
            "another": open_claim("d:/third", taken_from="d:/first"),
        },
        # ‼️ A circle of THREE records, not of two: a mutual pair is separated by the time rule itself
        # (the senior record's edge survives), and it is lawful — that's the ring of an address being
        # returned. But a circle where each one took from the next leaves the address with no leading
        # record at all: findings for it reach nobody, and staying quiet about that is not allowed.
        "the takeover runs in a circle of three": {
            "one": open_claim("d:/first", taken_from="d:/third"),
            "another": open_claim("d:/second", taken_from="d:/first"),
            "third": open_claim("d:/third", taken_from="d:/second"),
        },
    }
    for number, (scene, claims) in enumerate(scenes.items(), start=1):
        # A scene's name won't do as a path: it has a colon in it, and Windows won't make that folder.
        board = tmp_path / f"scene-{number}" / "board.jsonl"
        for name, fields in claims.items():
            put_claim(registry_dir(board), name, **fields)
        assert registry_faults(registry_dir(board)), (
            f'the guard stayed quiet on the scene "{scene}" — the registry contradicts itself while '
            "the check goes green"
        )


def test_registry_invariants_pass_the_registries_the_tool_really_makes(
    tmp_path: Path, registry_invariants: RegistryWatch
) -> None:
    """And the other side: on lawful registries the guard stays quiet instead of failing the work.

    A false alarm here costs more than a miss: it would fire in the tail of somebody else's check, and
    whoever wrote that check — and has nothing to do with the registry — would have to sort it out.
    """
    registry_invariants.waive(
        "the registries are assembled by hand — the guard is under test, not the mechanism"
    )
    scenes: dict[str, dict[str, dict[str, object]]] = {
        "claims of the current shape, no succession field at all": {
            "one": open_claim("d:/first"),
            "another": open_claim("d:/second", stream="4"),
        },
        "the stream was released, the number stayed with it": {
            "released": open_claim("d:/first", state="released"),
        },
        "a move: the address was taken, the previous record silenced": {
            "previous": open_claim("d:/first"),
            "new": open_claim("d:/second", taken_from="d:/first"),
        },
        "the folder was taken for another stream after the move": {
            "previous": open_claim("d:/first", stream="7"),
            "new": open_claim("d:/second", taken_from="d:/first"),
        },
        # The ring of return: both records took the address from each other. Seniority separates them
        # — one leader is left, and this is a lawful scenario, printed by the mechanism itself.
        "the address was returned by the same key": {
            "one": open_claim("d:/first", taken_from="d:/second"),
            "another": open_claim("d:/second", taken_from="d:/first"),
        },
        # A chain of moves: both the first and the second are silenced, the third leads.
        "moved twice in a row": {
            "first": open_claim("d:/first"),
            "second": open_claim("d:/second", taken_from="d:/first"),
            "third": open_claim("d:/third", taken_from="d:/second"),
        },
        # The address was honestly released, and the PREVIOUS folder announced on it again: its claim
        # began later than the takeover, so the old edge doesn't apply to it and nothing silences it.
        "the previous folder announced on the freed address": {
            "moved": open_claim(
                "d:/second",
                state="released",
                taken_from="d:/first",
                taken_at=hours_ago(2),
            ),
            "new": open_claim("d:/first", claimed_at=hours_ago(1)),
        },
        "a claim of another version, with no folder and no address": {
            "stranger": {"state": "open"},
            "ours": open_claim("d:/first"),
        },
    }
    for number, (scene, claims) in enumerate(scenes.items(), start=1):
        board = tmp_path / f"scene-{number}" / "board.jsonl"
        for name, fields in claims.items():
            put_claim(registry_dir(board), name, **fields)
        faults = registry_faults(registry_dir(board))
        assert not faults, f'a false alarm on the lawful scene "{scene}": {faults}'


def claim_of(board: Path, worktree: Path, *, only_open: bool) -> ClaimRecord:
    """The named tab's claim — exactly the one the check is asking about.

    ‼️ We don't take the first record that happens to match by folder. There may be several matches,
    and a silent choice would pin down the behaviour of a silenced record without noticing the live
    one. An ambiguity is a failure out loud: it means the mechanism left a ghost in the registry, and
    that's a finding, not an obstacle to the check.

    `only_open` — for when the live record is exactly what's wanted: editing a claim's fields,
    stripping a field, reading the address. A closed one must not be handed over there: the check is
    asking about the stream being run right now. Without it (asking for the claim file) an unclosed
    one still wins, but failing that the single closed one is handed over — the suite deliberately
    goes to a RELEASED stream's file too.
    """
    records = read_registry(registry_dir(board))
    superseded, _ = supersessions(records)
    here = folder_key(worktree)
    mine = [(i, record) for i, record in enumerate(records) if record.worktree == here]
    live = [record for i, record in mine if not record.released and i not in superseded]
    if len(live) > 1:
        raise AssertionError(
            f"folder {here} has {len(live)} unclosed claims at once ({names_of(live)}) — "
            "which of them the check means is not for the suite to decide"
        )
    if live:
        return live[0]
    closed = [record for _, record in mine]
    if only_open:
        found = f"; there are closed records: {names_of(closed)}" if closed else ""
        raise AssertionError(f"no unclosed claim for {here} in the registry{found}")
    if not closed:
        raise AssertionError(f"no claim for {here} in the registry")
    if len(closed) > 1:
        raise AssertionError(
            f"folder {here} has {len(closed)} closed claims at once ({names_of(closed)}) — "
            "which of them the check means is not for the suite to decide"
        )
    return closed[0]


def write_claim(record: ClaimRecord) -> None:
    """Puts an edited claim back into the very file it was read from."""
    record.file.write_text(json.dumps(record.fields, ensure_ascii=False), encoding="utf-8")


def claim(board: Path, cwd: Path, wave: str, stream: str, *extra: str) -> str:
    """Announces a stream for the tab working in folder `cwd`.

    ‼️ The stream's name goes through `-StreamName`, not `-Name`, and must not be renamed back.
    On 2026-08-22, under the short name, the value arrived on the build box SWAPPED OUT: instead of
    the name that was passed, the claim ended up holding `GIT_ALTERNATE_OBJECT_DIRECTORIES` — an
    environment variable's name — and the same happened for both Cyrillic and Latin names alike.
    Neighboring parameters of the same call (`-Wave`, `-Stream`, `-Tasks`) arrived intact, and on the
    development machine everything worked correctly. So the cause was the short parameter name
    itself, not the encoding and not the value.
    """
    cwd.mkdir(parents=True, exist_ok=True)
    return run_tool(board, "-Mode", "Claim", "-Wave", wave, "-Stream", stream, *extra, cwd=cwd)


def release(board: Path, cwd: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    assert pwsh
    return subprocess.run(
        [
            pwsh,
            "-NoProfile",
            "-File",
            str(TOOL),
            "-Mode",
            "Release",
            *extra,
            "-BoardPath",
            str(board),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(cwd),
        timeout=60,
    )


@needs_pwsh
def test_claim_makes_the_stream_addressable_by_its_number_in_the_plan(tmp_path: Path) -> None:
    """A finding's address is the stream's number in the plan, not its branch name.

    The branch name is already different by the middle of the wave: what the plan named becomes the
    FOLDER's name, the branch is set up differently, and the folder gets repurposed for other work.
    The stream's number in the plan never changes — it's the only stable name there is.
    """
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "wave9-dispatch"
    claim(board, mine, "wave9", "3", "-StreamName", "Dispatcher")

    added = run_tool(board, "-Mode", "Add", "-To", "wave9/3", "-Title", "the contract changed")
    assert "is live" in added, f"the report didn't see the stream's live claim: {added!r}"

    shown = run_deliver(board, mine, "Start", "s-claim")
    assert "the contract changed" in context_text(shown), (
        "a finding addressed by the stream's number didn't reach the tab that announced it"
    )


@needs_pwsh
def test_record_for_a_stream_that_has_not_started_waits_for_its_claim(tmp_path: Path) -> None:
    """A finding can be left for a stream that hasn't been opened yet.

    Without this, such a case wouldn't exist at all: an addressee with no worktree gets refused, and
    the finding's only option left would be the "Wave Loose Ends" section. But that's ordinary wave
    business — a neighbour opens tomorrow.
    """
    board = tmp_path / "board.jsonl"
    added = run_tool(board, "-Mode", "Add", "-To", "wave9/7", "-Title", "open it and take a look")
    assert "hasn't announced itself yet" in added, (
        f"the report didn't say the stream hasn't been opened yet: {added!r}"
    )

    later = tmp_path / "wave9-late"
    claim(board, later, "9", "7")
    shown = run_deliver(board, later, "Start", "s-late")
    assert "open it and take a look" in context_text(shown), (
        "an entry left for a stream in advance didn't arrive once it announced itself — that's its only chance"
    )


@needs_pwsh
def test_tool_refuses_a_record_for_a_released_stream(tmp_path: Path) -> None:
    """A finding can't be placed for a released stream: there's no one left to receive it.

    Such an entry used to be accepted (the tree was still there, after all) and stayed on the board
    forever — exactly the defect the board was built to fix, just one floor down.

    The wave is named — so it has a plan, and the "Wave Loose Ends" advice is appropriate. The claim
    deliberately doesn't name a plan file here: the announce command doesn't always name one, and the
    rule about having a plan doesn't rest on the file. A project with no waves is checked separately —
    there the advice reads differently.
    """
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "wave9-done"
    claim(board, mine, "wave9", "5")
    assert release(board, mine).returncode == 0, "releasing an empty stream didn't go through"

    done = tool(board, "-Mode", "Add", "-To", "wave9/5", "-Title", "late finding")
    assert done.returncode != 0, "the tool accepted a finding for a released stream"
    assert "RELEASED" in done.stderr, f"the refusal didn't name the reason: {done.stderr!r}"
    assert "Wave Loose Ends" in done.stderr, "the refusal didn't say where to put the finding"


@needs_pwsh
def test_release_refuses_while_the_inbox_is_not_empty(tmp_path: Path) -> None:
    """Release is the one place that asks "is everything that arrived actually handled".

    Otherwise an entry placed ten minutes before the tab closes reaches no one, ever: the liveness
    mark holds for half a day more, and the sender has already been told it succeeded.
    """
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "wave9-busy"
    claim(board, mine, "wave9", "2")
    mark = add(board, "wave9/2", "unread")

    refused = release(board, mine)
    assert refused.returncode != 0, "the stream released with a non-empty inbox"
    assert "unread" in refused.stderr, "the refusal didn't name what's left"

    run_tool(board, "-Mode", "Done", "-Id", mark, cwd=mine)
    assert release(board, mine).returncode == 0, (
        "release still didn't go through after the inbox was cleared"
    )


@needs_pwsh
def test_release_is_not_blocked_by_a_self_closing_acknowledgement(tmp_path: Path) -> None:
    """An "acknowledged" notice is no obstacle to release: it self-closes and carries no work.

    Otherwise a neighbour who closed your finding a minute before release locks up your release — and
    suggests moving into "Wave Loose Ends" a confirmation nobody needs there.
    """
    board = tmp_path / "board.jsonl"
    author = tmp_path / "wave9-leaving"
    taker = tmp_path / "wave9-taker"
    claim(board, author, "wave9", "1")
    claim(board, taker, "wave9", "2")
    mark = add(board, "wave9/2", "fix the contract", cwd=author)
    run_tool(board, "-Mode", "Done", "-Id", mark, cwd=taker)

    done = release(board, author)
    assert done.returncode == 0, (
        f'release was blocked by a self-closing "acknowledged" notice: {done.stderr!r}'
    )


@needs_pwsh
def test_project_wide_broadcast_crosses_waves_and_closes_personally(tmp_path: Path) -> None:
    """The "every tab in the project" address is the second broadcast form, and its rules are the same.

    Forget it where only the single asterisk is checked, and a record would be silenced for everyone
    at once by the first stream to handle it, and the author would get a confirmation that a
    many-addressee record must never produce.
    """
    board = tmp_path / "board.jsonl"
    author = tmp_path / "wave9-author"
    same = tmp_path / "wave9-mate"
    other = tmp_path / "wave8-stranger"
    claim(board, author, "wave9", "1")
    claim(board, same, "wave9", "2")
    claim(board, other, "wave8", "1")

    out = run_tool(
        board, "-Mode", "Add", "-To", "**", "-Title", "project-wide announcement", cwd=author
    )
    mark = out.split("id ")[1].split(")")[0].strip()
    assert "every session in the project" in out, (
        f"the report didn't say where the record will go: {out!r}"
    )

    assert "project-wide announcement" in run_deliver(board, other, "Start", "s-cross"), (
        "the \"every tab in the project\" record didn't reach a tab of another wave — that's the whole point of it"
    )

    run_tool(board, "-Mode", "Done", "-Id", mark, cwd=same)
    lines = board.read_text(encoding="utf-8").splitlines()
    closings = [json.loads(line) for line in lines if line.strip() and json.loads(line).get("done")]
    assert closings and closings[-1].get("by"), (
        "closing a many-addressee record turned out global — the first to handle it silenced it for everyone"
    )
    assert not any("acknowledged" in line for line in lines), (
        "the author got a confirmation for a many-addressee record — there would be as many as there "
        "are addressees"
    )


@needs_pwsh
def test_project_wide_broadcast_goes_stale_like_the_wave_one(tmp_path: Path) -> None:
    """The "every tab in the project" address has a shelf life too — otherwise the record lives forever.

    It arrives at EVERY new worktree, survives compaction, and is paid for in context by tabs that
    have nothing to do with its work. That's exactly the hole the shelf life was built to close.
    """
    board = tmp_path / "board.jsonl"
    board.write_text(
        board_line(id="wide0001", at=now_minus(40), to="**", title="ancient announcement") + "\n",
        encoding="utf-8",
    )
    view = run_tool(board, "-Mode", "Show")
    assert "ancient announcement" not in view, "an expired record is still shown as open"
    assert "expired" in view, f"the display stayed silent about the expired record: {view!r}"

    tab = tmp_path / "wave9-fresh"
    tab.mkdir()
    assert "ancient announcement" not in run_deliver(board, tab, "Start", "s-wide"), (
        'an expired "every tab in the project" record still travels to tabs'
    )

    forced = tmp_path / "wave9-forced"
    claim(board, forced, "wave9", "8")
    add(board, "wave9/8", "will stay unread")
    done = release(board, forced, "-Force")
    assert done.returncode == 0, "a deliberate forced release didn't go through"
    assert "no one will get them" in done.stdout, (
        "a forced release stayed silent about what's left behind — something abandoned silently is "
        "indistinguishable from something handled"
    )


@needs_pwsh
def test_broadcast_stays_inside_its_own_wave(tmp_path: Path) -> None:
    """`*` — every stream of ITS OWN wave, not all two dozen trees in the project.

    Trees of neighbouring waves pay for someone else's finding in context on every turn and have to
    close it personally — even though it has nothing to do with their work at all.
    """
    board = tmp_path / "board.jsonl"
    author = tmp_path / "wave9-author"
    same = tmp_path / "wave9-mate"
    other = tmp_path / "wave8-stranger"
    claim(board, author, "wave9", "1")
    claim(board, same, "wave9", "2")
    claim(board, other, "wave8", "1")

    run_tool(board, "-Mode", "Add", "-To", "*", "-Title", "wave-wide announcement", cwd=author)

    assert "wave-wide announcement" in context_text(run_deliver(board, same, "Start", "s-same")), (
        'the "everyone" record didn\'t reach a neighbouring stream of its own wave'
    )
    assert "wave-wide announcement" not in run_deliver(board, other, "Start", "s-other"), (
        'the "everyone" record reached a tab of another wave — it pays for it in context for nothing'
    )


@needs_pwsh
def test_streams_answers_whose_task_it_is(tmp_path: Path) -> None:
    """ "Whose piece of work is this" is a question that today has no answer anywhere.

    A tab is tempted to take a neighbouring task, offers it to the owner, and the owner has no way of
    knowing it was planned for another stream, so they confirm it. The registry answers this mechanically.
    """
    board = tmp_path / "board.jsonl"
    claim(
        board,
        tmp_path / "wave9-dispatch",
        "wave9",
        "3",
        "-StreamName",
        "Dispatcher",
        "-Tasks",
        "10-13",
    )

    mine = run_tool(board, "-Mode", "Streams", "-Task", "12")
    assert "wave9/3" in mine and "Dispatcher" in mine, (
        f"the registry didn't name the stream running task 12: {mine!r}"
    )

    nobody = run_tool(board, "-Mode", "Streams", "-Task", "20")
    assert "isn't claimed by any stream" in nobody, (
        "about a task nobody owns, the registry stayed just as silent as about one it does own — the "
        "answer doesn't tell them apart"
    )


@needs_pwsh
def test_stream_address_is_not_confused_with_a_branch_name(tmp_path: Path) -> None:
    """`feat/wave6-compute` is a branch, `wave6/3` is a stream. They must not be confused.

    Address parsing settles it by shape: the right side of the slash must hold a stream NUMBER, not
    a word. Otherwise a branch `feat/...` would parse as stream `feat`, and the finding would go into
    the void. On the left, the wave name is matched WHOLE: `wave6-compute` is a folder name, not wave
    `wave6`, and it must not be usable as an address even when wave `wave6` exists in the registry.
    """
    board = tmp_path / "board.jsonl"
    accepted = run_tool(board, "-Mode", "Add", "-To", "wave6/3", "-Title", "for the stream")
    assert "hasn't announced itself yet" in accepted, (
        'the "wave/stream" address wasn\'t parsed as a stream'
    )

    branchy = tool(
        board, "-Mode", "Add", "-To", "feat/never-existed", "-Title", "for the branch", known=True
    )
    assert branchy.returncode != 0, (
        "a branch name that's in neither the registry nor the worktrees was accepted as a stream address"
    )

    claim(board, tmp_path / "wave6-compute", "wave6", "3")
    foldery = tool(
        board, "-Mode", "Add", "-To", "wave6-compute/3", "-Title", "for the folder", known=True
    )
    assert foldery.returncode != 0, (
        'the folder name "wave6-compute/3" was accepted as an address for stream wave6/3 — the '
        "finding would have gone to a stranger"
    )


def patch_claim(board: Path, worktree: Path, **fields: object) -> None:
    """Patches a tab's UNCLOSED claim — sets what the test can't compute on its own.

    The list of touched files comes from git in the real tool, and test folders aren't repositories:
    substitute the list by hand and set a fresh timestamp so the guard doesn't recompute it.

    ‼️ The record is picked by `claim_of`, not by the first match on the folder: patching a silenced
    record would pin down a ghost's behaviour, and the check would go green on a broken mechanism.
    """
    record = claim_of(board, worktree, only_open=True)
    record.fields.update(fields)
    write_claim(record)


@needs_pwsh
def test_tab_is_told_that_a_neighbour_edits_the_same_files(tmp_path: Path) -> None:
    """An overlap in edits is visible BEFORE the merge conflict — and before a neighbour's task gets taken.

    A tab is tempted to grab a neighbouring piece: it offers it to the owner, the owner has no way of
    knowing the piece was planned for another stream, and confirms it. Shared files are the only sign
    of this a machine can see on its own, without relying on discipline.
    """
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "wave9-mine"
    neighbour = tmp_path / "wave9-neighbour"
    claim(board, mine, "wave9", "1", "-StreamName", "Pipeline")
    claim(board, neighbour, "wave9", "5", "-StreamName", "Storefronts")
    now = datetime.now().isoformat(timespec="seconds")
    patch_claim(board, mine, files=["packages/core/pipe.py", "docs/readme.md"], files_at=now)
    patch_claim(board, neighbour, files=["packages/core/pipe.py"], files_at=now)

    first = context_text(run_deliver(board, mine, "Prompt", "s-overlap"))
    assert "editing the same files" in first, (
        f"the tab didn't learn about a neighbour editing the same files: {first!r}"
    )
    assert "wave9/5" in first and "Storefronts" in first, (
        "the warning didn't name whose stream it is"
    )
    assert "packages/core/pipe.py" in first, "the warning didn't name the shared file"

    second = run_deliver(board, mine, "Prompt", "s-overlap")
    assert "editing the same files" not in second, (
        "the warning repeats every turn — the tab's context gets resent on every turn"
    )


@needs_pwsh
def test_shared_plan_file_is_not_counted_as_an_overlap(tmp_path: Path) -> None:
    """Every stream edits the wave plan by how the work is set up — that's not an overlap, it's normal.

    A guard that shouts about every shared plan gets ignored along with everything else it says.

    The plans folder here is the STUB PROJECT'S OWN, from its profile: hardcoded into the code, it
    would make this the norm in exactly one repository, while in every other one the wave plan would
    land in the overlaps — meaning the warning would fire on every unrelated turn.
    """
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "wave9-one"
    neighbour = tmp_path / "wave9-two"
    claim(board, mine, "wave9", "1")
    claim(board, neighbour, "wave9", "2")
    for tab in (mine, neighbour):
        (tab / ".parallel-streams.md").write_text(profile_text(), encoding="utf-8")
    now = datetime.now().isoformat(timespec="seconds")
    plan = f"{STUB_PLANS}2026-08-13-server-wave9.md"
    patch_claim(board, mine, files=[plan], files_at=now)
    patch_claim(board, neighbour, files=[plan], files_at=now)

    assert "editing the same files" not in run_deliver(board, mine, "Prompt", "s-plan"), (
        "a shared wave plan is passed off as a work overlap — the guard would get noisy and get ignored"
    )


@needs_pwsh
def test_a_plan_folder_of_another_project_is_an_ordinary_overlap(tmp_path: Path) -> None:
    """The profile is what makes a place shared by design — not a folder name from a neighbouring project.

    Keep the folder hardcoded, and in another project the guard would stay silent about a real work
    overlap, just because it happened to land in a folder with the same name.
    """
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "wave9-three"
    neighbour = tmp_path / "wave9-four"
    claim(board, mine, "wave9", "3", "-StreamName", "Pipeline")
    claim(board, neighbour, "wave9", "4", "-StreamName", "Storefronts")
    for tab in (mine, neighbour):
        (tab / ".parallel-streams.md").write_text(profile_text(), encoding="utf-8")
    now = datetime.now().isoformat(timespec="seconds")
    alien = f"{ALIEN_PLANS}2026-08-13-server-wave9.md"
    patch_claim(board, mine, files=[alien], files_at=now)
    patch_claim(board, neighbour, files=[alien], files_at=now)

    first = context_text(run_deliver(board, mine, "Prompt", "s-alien-plan"))
    assert "editing the same files" in first, (
        f"an overlap in a folder the profile never named as the plans folder is hidden: {first!r}"
    )


@needs_pwsh
def test_author_learns_that_the_finding_was_taken_into_account(tmp_path: Path) -> None:
    """The finding's author learns its fate — otherwise they never learn it at all.

    The finding's fate decides whether to set up a task for it in "Wave Loose Ends". The notice
    self-closes on display: it exists to take the question off the author's hands, not to add work
    closing records.
    """
    board = tmp_path / "board.jsonl"
    author = tmp_path / "wave9-author"
    taker = tmp_path / "wave9-taker"
    claim(board, author, "wave9", "1")
    claim(board, taker, "wave9", "2")

    mark = add(board, "wave9/2", "fix the contract", cwd=author)
    run_tool(board, "-Mode", "Done", "-Id", mark, cwd=taker)

    first = context_text(run_deliver(board, author, "Start", "s-ack"))
    assert "acknowledged" in first and "fix the contract" in first, (
        f"the author didn't learn their finding was handled: {first!r}"
    )

    second = run_deliver(board, author, "Start", "s-ack-again")
    assert "acknowledged" not in second, (
        "the notice arrived again — it must self-close, not require closing by hand"
    )


@needs_pwsh
def test_owner_sees_stuck_records_only_in_the_main_folder(tmp_path: Path, wave_repo: Path) -> None:
    """A stuck record surfaces for the owner — otherwise no one sees it at all.

    The addressee is released, silent, or doesn't exist: the record sits open, and the sender's
    already been told it succeeded. This is the one place where the mechanism admits delivery didn't happen.
    """
    board = tmp_path / "board.jsonl"
    board.write_text(
        board_line(id="lost0001", at=now_minus(3), to="wave9/44", title="no one to receive it")
        + "\n",
        encoding="utf-8",
    )

    owner = context_text(run_deliver(board, wave_repo, "Start", "s-owner"))
    assert "stuck" in owner, f"the owner didn't see the stuck record: {owner!r}"
    assert "no one to receive it" in owner, "the summary didn't name the finding itself"
    assert "Wave Loose Ends" in owner, "the summary didn't say what to do with the finding"

    inside = run_deliver(board, here_of(wave_repo), "Start", "s-inside")
    assert "stuck" not in inside, (
        "a summary of someone else's stuck records reached a worktree — that's noise in the stream's context"
    )


# ─────────────────────────────────────────────────────────────────────────────────────────────
# A project with no waves: the wave gets substituted by itself.
#
# The channel gets installed in projects with no waves at all too, and a wave may have no plan even
# where waves exist. A tab used to run into a dead end: it couldn't announce itself (the tool
# required a wave), and release advised writing a line into a plan section that doesn't exist.
#
# The texts a human sees were approved by the owner VERBATIM, so they're checked as whole lines, not
# by fragment: an accidentally rewritten wording fails the check right away. That's their protection —
# there's nowhere else to get it from.
# ─────────────────────────────────────────────────────────────────────────────────────────────


def today_wave() -> str:
    """The wave name the tool substitutes itself when none was named — today's date."""
    return datetime.now().strftime("%Y-%m-%d")


def claim_bare(board: Path, cwd: Path, *extra: str) -> str:
    """An announcement with no wave and no stream number — how a tab announces in a project with no waves."""
    cwd.mkdir(parents=True, exist_ok=True)
    return run_tool(board, "-Mode", "Claim", *extra, cwd=cwd)


def said(text: str) -> list[str]:
    """Output lines with indentation stripped — approved wordings are checked against these whole."""
    return [line.strip() for line in text.splitlines() if line.strip()]


def strip_claim_field(board: Path, worktree: Path, field: str) -> None:
    """Removes a field from an UNCLOSED claim — what a claim filed by an earlier version looks like."""
    record = claim_of(board, worktree, only_open=True)
    record.fields.pop(field, None)
    write_claim(record)


@needs_pwsh
def test_claim_without_a_wave_opens_one_by_todays_date(tmp_path: Path) -> None:
    """No wave was named and there's nowhere to take one from — the tool substitutes it itself, by today's date.

    A refusal here used to be a dead end: without announcing, a stream is indistinguishable from
    "never opened" from the outside, and a human has nowhere to take a wave number from in a project
    with no waves.
    """
    board = tmp_path / "board.jsonl"
    out = claim_bare(board, tmp_path / "solo")
    today = today_wave()

    assert f"Stream {today}/1 announced for this session" in out, (
        f"announcing with no wave didn't substitute one by date: {out!r}"
    )
    assert f"Wave not named — taken from today's date. Address for neighbours: {today}/1." in said(
        out
    ), f"the line about the substituted wave was rewritten or lost: {out!r}"
    assert "Stream number not named — issued the next free one: 1." in said(out), (
        f"the tab wasn't told its stream number was issued by the tool itself: {out!r}"
    )


@needs_pwsh
def test_second_tab_joins_the_work_that_is_already_running(tmp_path: Path) -> None:
    """A second tab joins the SAME wave, rather than starting its own.

    Start its own, and neighbours would never see each other — not in the stream map, not in
    addresses — and the whole coordination channel would fall apart into single-tab waves.
    """
    board = tmp_path / "board.jsonl"
    claim_bare(board, tmp_path / "first")
    out = claim_bare(board, tmp_path / "second")
    today = today_wave()

    assert f"Stream {today}/2 announced for this session" in out, (
        f"the second tab didn't join the work already under way: {out!r}"
    )
    assert (
        f"Wave not named — session joined work already under way, {today}, streams in it: 2."
        in said(out)
    ), f"the line about joining was rewritten or lost: {out!r}"
    assert "Stream number not named — issued the next free one: 2." in said(out), (
        f"the second tab wasn't issued the next free number: {out!r}"
    )


@needs_pwsh
def test_a_named_wave_is_never_joined_automatically(tmp_path: Path) -> None:
    """‼️ A tab never auto-joins a named wave.

    A wave from a plan has its stream numbers announced IN THE PLAN. Joining it, a tab would take
    someone else's number, and half the wave's findings would go to the wrong place — silently, with
    a cheerful report to both sides.
    """
    board = tmp_path / "board.jsonl"
    claim(board, tmp_path / "wave6-compute", "wave6", "4")
    out = claim_bare(board, tmp_path / "loner")

    assert "wave6" not in out, f"the tab joined the plan's wave and took a number in it: {out!r}"
    assert f"Stream {today_wave()}/1 announced for this session" in out, (
        f"its own date-named wave wasn't set up: {out!r}"
    )


@needs_pwsh
def test_an_old_claim_without_the_flag_is_treated_as_a_named_wave(tmp_path: Path) -> None:
    """A claim from an earlier version carries no "wave was self-supplied" flag — and can't be
    joined: it was made with a named wave, where numbers come from the plan.

    Along the way this also checks the address of a wave named by a word: it exists in the registry,
    and a finding can be addressed to it the same way as to a wave from a plan.
    """
    board = tmp_path / "board.jsonl"
    elder = tmp_path / "elder"
    claim(board, elder, "sprint-alpha", "1")
    strip_claim_field(board, elder, "wave_auto")

    addressed = run_tool(board, "-Mode", "Add", "-To", "sprint-alpha/1", "-Title", "by word")
    assert "is live" in addressed, (
        f"the address of a wave named by a word didn't parse, even though it's in the registry: {addressed!r}"
    )

    out = claim_bare(board, tmp_path / "newcomer")
    assert "sprint-alpha" not in out, (
        f"the tab joined an old-format claim that carries no flag at all: {out!r}"
    )
    assert f"Stream {today_wave()}/1 announced for this session" in out, (
        f"its own date-named wave wasn't set up: {out!r}"
    )


@needs_pwsh
def test_a_finding_reaches_a_stream_of_a_date_named_wave(tmp_path: Path) -> None:
    """A finding reaches a stream even in a wave named by date.

    Address parsing used to accept only `wave<number>` or a bare number on the left, so
    `2026-08-24/2` never parsed at all: the finding landed on the board and reached no one — silently,
    like everything this mechanism fixes.
    """
    board = tmp_path / "board.jsonl"
    author = tmp_path / "first"
    mate = tmp_path / "second"
    claim_bare(board, author)
    claim_bare(board, mate)
    today = today_wave()

    added = run_tool(
        board, "-Mode", "Add", "-To", f"{today}/2", "-Title", "the contract changed", cwd=author
    )
    assert "is live" in added, f"the report didn't see the neighbour's live claim: {added!r}"

    shown = run_deliver(board, mate, "Start", "s-date-wave")
    assert "the contract changed" in context_text(shown), (
        "a finding addressed to a date-named wave's stream didn't reach the tab running it"
    )


@needs_pwsh
def test_release_without_a_plan_sends_the_result_to_the_owner(tmp_path: Path) -> None:
    """No plan — release doesn't send you off to write a line into its section.

    Advising a line be written into a file that doesn't exist is a dead end: the tab can neither
    carry it out nor figure out what to do instead.
    """
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "no-plan"
    claim_bare(board, mine)

    done = release(board, mine)
    assert done.returncode == 0, done.stderr
    assert (
        "No wave plan — nowhere to write a stream line; the summary goes in your reply to the owner."
        in said(done.stdout)
    ), f"the line about having no plan was rewritten or lost: {done.stdout!r}"
    assert (
        'The line for your stream in the wave plan\'s "Stream status" section is written and '
        "committed BEFORE release." not in said(done.stdout)
    ), "release with no plan still sent the tab to write a line into the plan"
    assert (
        "Committing from this folder is no longer possible — the guard sees the stream as released."
        in said(done.stdout)
    ), f"release didn't warn that committing from this folder no longer works: {done.stdout!r}"
    assert f"Stream {today_wave()}/1 released. Findings will no longer be accepted for it." in said(
        done.stdout
    ), f"the release-with-no-plan line was rewritten or lost: {done.stdout!r}"


@needs_pwsh
def test_release_of_a_named_wave_keeps_the_line_in_the_plan(tmp_path: Path) -> None:
    """The wave is named — release texts are unchanged, word for word, and need no plan file for it.

    ‼️ The plan rule rests on exactly ONE thing: was the wave substituted by itself. Rest it on a
    plan file named in the claim instead, and this project's waves would see "no plan" texts, because
    the announce command doesn't always name a plan file. So the plan is deliberately left unnamed in
    the claim here.
    """
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "wave9-planned"
    claim(board, mine, "wave9", "1")

    done = release(board, mine)
    assert done.returncode == 0, done.stderr
    assert (
        'The line for your stream in the wave plan\'s "Stream status" section is written and '
        "committed BEFORE release." in said(done.stdout)
    ), f"a named wave's stream lost its previous final release line: {done.stdout!r}"
    assert (
        "Committing from this folder is no longer possible — the guard sees the stream as released."
        in said(done.stdout)
    ), (
        f"a stream with a plan wasn't warned that committing from this folder no longer works: {done.stdout!r}"
    )
    assert (
        "Stream wave9/1 released. Findings will no longer be accepted for it — their place is now "
        "the Wave Loose Ends." in said(done.stdout)
    ), f"a named wave's stream had its release line rewritten: {done.stdout!r}"


@needs_pwsh
def test_a_wave_taken_from_the_plan_name_is_not_an_invented_one(tmp_path: Path) -> None:
    """A wave taken from the plan's file name is a NAMED one: its stream numbers come from the plan,
    texts unchanged.

    Mix it up with a substituted one, and a neighbour's tab would join the plan's wave, taking someone
    else's number in it.
    """
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "planned"
    mine.mkdir()
    plan = mine / "2026-08-24-wave9.md"
    plan.write_text("# wave 9 plan\n", encoding="utf-8")

    out = claim_bare(board, mine, "-Plan", str(plan))
    assert "Wave taken from the plan file name." in said(out), (
        f"the line about the wave taken from the plan name was rewritten or lost: {out!r}"
    )
    assert "Stream wave9/1 announced for this session" in out, (
        f"the wave wasn't taken from the plan's file name: {out!r}"
    )

    later = claim_bare(board, tmp_path / "loner")
    assert "wave9" not in later, (
        f"the tab joined the wave taken from the plan's file name: {later!r}"
    )

    done = release(board, mine)
    assert done.returncode == 0, done.stderr
    assert (
        'The line for your stream in the wave plan\'s "Stream status" section is written and '
        "committed BEFORE release." in said(done.stdout)
    ), f"a stream with a plan lost its previous final release line: {done.stdout!r}"


@needs_pwsh
def test_forced_release_without_a_plan_names_the_leftovers_to_the_owner(tmp_path: Path) -> None:
    """A forced release with no plan names what's left in the inbox to the owner, not "Wave Loose Ends"."""
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "forced-no-plan"
    claim_bare(board, mine)
    add(board, f"{today_wave()}/1", "unread")

    done = release(board, mine, "-Force")
    assert done.returncode == 0, done.stderr
    assert (
        "‼️ Released with a non-empty inbox: 1 entries left — no one will get them, name them in "
        "your reply to the owner." in said(done.stdout)
    ), f"the line about a forced release with no plan was rewritten or lost: {done.stdout!r}"
    assert "Wave Loose Ends" not in done.stdout, (
        "a forced release sent the tab to a plan section this project doesn't have"
    )


@needs_pwsh
def test_forced_release_of_a_named_wave_keeps_the_tails_line(tmp_path: Path) -> None:
    """A forced release in a wave with a plan keeps the previous text: what's left moves into "Wave Loose Ends"."""
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "forced-wave9"
    claim(board, mine, "wave9", "2")
    add(board, "wave9/2", "unread")

    done = release(board, mine, "-Force")
    assert done.returncode == 0, done.stderr
    assert (
        "‼️ Released with a non-empty inbox: 1 entries left — no one will get them, move them into "
        "the Wave Loose Ends." in said(done.stdout)
    ), f"the line about a forced release in a wave with a plan was rewritten: {done.stdout!r}"


@needs_pwsh
def test_stuck_summary_without_a_plan_points_at_the_owner(tmp_path: Path, wave_repo: Path) -> None:
    """The stuck summary for the owner follows the same rule as every other piece of advice.

    This is the one place where the mechanism admits delivery didn't happen. Pointing to a plan
    section that doesn't exist would leave the finding with no place at all.
    """
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "gone"
    claim_bare(board, mine)
    assert release(board, mine).returncode == 0, "releasing an empty stream didn't go through"
    board.write_text(
        board_line(
            id="lost0002", at=now_minus(3), to=f"{today_wave()}/1", title="no one to receive it"
        )
        + "\n",
        encoding="utf-8",
    )

    owner = context_text(run_deliver(board, wave_repo, "Start", "s-owner-no-plan"))
    assert "stuck" in owner, f"the owner didn't see the stuck record: {owner!r}"
    assert "There is no wave plan — name the finding in your reply to the owner." in said(owner), (
        f"the summary sent the owner to a plan section that doesn't exist: {owner!r}"
    )
    assert "Wave Loose Ends" not in owner, (
        "the summary still carried the advice about a plan section"
    )


@needs_pwsh
def test_release_without_a_plan_names_the_leftovers_to_the_owner(tmp_path: Path) -> None:
    """A refusal over a non-empty inbox also doesn't send the tab to a plan section that doesn't exist."""
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "busy-no-plan"
    claim_bare(board, mine)
    add(board, f"{today_wave()}/1", "unread")

    refused = release(board, mine)
    assert refused.returncode != 0, "the stream released with a non-empty inbox"
    assert "Not your work — name it in your reply to the owner and release with -Force." in said(
        refused.stderr
    ), f"the line about unrelated work with no plan was rewritten or lost: {refused.stderr!r}"
    assert "Wave Loose Ends" not in refused.stderr, (
        "the refusal sent the tab to a plan section this project doesn't have"
    )


@needs_pwsh
def test_a_finding_for_a_released_stream_without_a_plan_goes_to_the_owner(tmp_path: Path) -> None:
    """A released stream with no plan: the finding is named to the owner, not carried into "Wave Loose Ends".

    A refusal must say what to do with the finding. A plan section in a project with no waves is a
    pointer into nothing, and after it the finding lands nowhere at all.
    """
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "no-plan-done"
    claim_bare(board, mine)
    assert release(board, mine).returncode == 0, "releasing an empty stream didn't go through"

    done = tool(board, "-Mode", "Add", "-To", f"{today_wave()}/1", "-Title", "late finding")
    assert done.returncode != 0, "the tool accepted a finding for a released stream"
    assert "There is no wave plan — name the finding in your reply to the owner." in said(
        done.stderr
    ), f"the line about a finding with no plan was rewritten or lost: {done.stderr!r}"
    assert "Wave Loose Ends" not in done.stderr, (
        "the refusal sent the tab to a plan section this project doesn't have"
    )


# ─────────────────────────────────────────────────────────────────────────────────────────────
# Dispute over a stream number: a wave's tabs open ALL AT ONCE.
#
# That's not a rare case, it's the ordinary course of work: a plan gets split into streams and tabs
# get opened one after another within a single minute. Before these checks, all of them announced as
# stream #1 of one wave — the registry snapshot was read once, BEFORE writing your own claim, and the
# next free number came out the same for everyone. A finding for such a stream reached all three of
# them, and "whose piece of work is this" answered incorrectly.
# ─────────────────────────────────────────────────────────────────────────────────────────────


def claim_file_of(board: Path, worktree: Path) -> Path:
    """The named tab's claim file: the unclosed one, and failing that the single closed one.

    The closed one is handed over because the suite deliberately goes to a RELEASED stream's file
    too — holding it open, corrupting it, deleting it. But as long as the folder has a live record,
    it is always that one that's meant.
    """
    return claim_of(board, worktree, only_open=False).file


def address_of(board: Path, worktree: Path) -> str:
    """The address of the stream the tab is running NOW — the way neighbours will call it."""
    fields = claim_of(board, worktree, only_open=True).fields
    return f"{fields['wave']}/{fields['stream']}"


@needs_pwsh
def test_tabs_started_at_once_do_not_share_one_stream_number(tmp_path: Path) -> None:
    """Six tabs launched on a shared time signal must end up with six different addresses.

    That's exactly how they get opened: a plan gets split into streams — and the tabs are opened all
    at once. A shared address between them is silent: a finding goes to all of them at once, and
    "whose piece of work is this" gets the wrong answer, with neither side finding out.

    Six tabs, not three: with three the defect isn't caught on anywhere near every run, and a wave
    does get split into six streams — the more there are, the tighter the claims bunch up and the
    more often numbers collide.
    """
    assert pwsh
    board = tmp_path / "board.jsonl"
    tabs = [tmp_path / f"atonce-{number}" for number in range(6)]
    for tab in tabs:
        tab.mkdir()
    # A shared signal: everyone waits for the same moment and starts from it, not one after another.
    start = (datetime.now() + timedelta(seconds=6)).isoformat(timespec="seconds")
    running = [
        subprocess.Popen(
            [
                pwsh,
                "-NoProfile",
                "-Command",
                f"$t=[datetime]::Parse('{start}',[cultureinfo]::InvariantCulture); "
                f"while((Get-Date) -lt $t){{Start-Sleep -Milliseconds 2}}; "
                f"& '{TOOL}' -Mode Claim -BoardPath '{board}'",
            ],
            cwd=str(tab),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        for tab in tabs
    ]
    for process in running:
        out, err = process.communicate(timeout=180)
        # Name the failure reason right away: without it a crash reads as "something went wrong",
        # and sorting it out means reproducing a rare race all over again.
        assert process.returncode == 0, (
            f"announcing failed: {err.decode('utf-8', 'replace')}{out.decode('utf-8', 'replace')}"
        )

    addresses = [address_of(board, tab) for tab in tabs]
    assert len(set(addresses)) == len(tabs), (
        f"tabs started at the same moment shared one address: {addresses}"
    )


# One process makes one entry into the critical section under the registry lock. Kept as a separate
# file, not an inline command string: the entry must look exactly like it does in the tool — the same
# shared toolkit file, the same two lock functions wrapping the work.
LOCK_STAND = """#Requires -Version 7
param([string]$Lib, [string]$Dir, [string]$Marks, [string]$StartAt, [int]$HoldMs)
. $Lib
# A shared time signal: without it the processes drift apart during shell warm-up, and on an
# implementation with NO lock at all they might never even meet — the guard would stay silent
# exactly where it's supposed to shout.
$moment = [datetime]::Parse($StartAt, [cultureinfo]::InvariantCulture)
while ((Get-Date) -lt $moment) { Start-Sleep -Milliseconds 2 }
$handle = Enter-RegistryLock -Dir $Dir
if (-not $handle) { exit 2 }
$mark = Join-Path $Marks "inside-$PID"
try {
    [System.IO.File]::WriteAllText($mark, "$PID")
    # How many of us are inside right now. More than one means mutual exclusion isn't working.
    $together = @(Get-ChildItem -LiteralPath $Marks -File -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -like 'inside-*' })
    if ($together.Count -gt 1) {
        # A violator writes ITS OWN file: a shared log would need dividing up, and that's a lock
        # all over again.
        [System.IO.File]::WriteAllText((Join-Path $Marks "violation-$PID"),
            "seen inside: $($together.Count)")
    }
    Start-Sleep -Milliseconds $HoldMs
} finally {
    Remove-Item -LiteralPath $mark -Force -ErrorAction SilentlyContinue
    # Make sure the mark is GONE before releasing the lock: deleting a file antivirus happens to be
    # holding at that instant gets deferred by Windows — the name stays visible, and the next one in
    # would count two inside for no reason.
    $till = (Get-Date).AddSeconds(5)
    while ((Test-Path -LiteralPath $mark) -and (Get-Date) -lt $till) { Start-Sleep -Milliseconds 10 }
    Exit-RegistryLock -Handle $handle
}
"""

# A stand with two roles: one holds the lock, one tries to take it away. The wait limit is swapped
# for a short one — otherwise the "while held, the second one isn't let in" check would take half a
# minute. The swap works because the function name is resolved at call time, not when the file loads.
LOCK_ROLES = """#Requires -Version 7
param(
    [string]$Lib,
    [string]$Dir,
    [ValidateSet('hold', 'grab')]
    [string]$Role,
    [string]$Signal,
    [string]$Until = '',
    [int]$HoldMs = 0,
    [int]$WaitSeconds = 30
)
. $Lib
function Get-RegistryLockWaitSeconds { return $WaitSeconds }
# The stand must not litter the error stream with a story about waiting.
function Get-RegistryLockSpeakAfterSeconds { return 3600 }
switch ($Role) {
    'hold' {
        # Took the lock and sits inside. The mark is written AFTER taking it: its appearance is how
        # the check learns the holder is already inside, without guessing by elapsed time.
        $handle = Enter-RegistryLock -Dir $Dir
        if (-not $handle) { exit 2 }
        [System.IO.File]::WriteAllText($Signal, "holding")
        if ($Until) {
            # Released on the check's SIGNAL, not by the clock: otherwise the check's safety margin
            # is the gap between "how long we hold it" and "how fast the neighbouring process starts
            # up", and that gap vanishes on a loaded machine. The clock stays only as a safeguard
            # against hanging.
            $till = (Get-Date).AddMilliseconds($HoldMs)
            while (-not (Test-Path -LiteralPath $Until) -and (Get-Date) -lt $till) {
                Start-Sleep -Milliseconds 10
            }
        } else {
            Start-Sleep -Milliseconds $HoldMs
        }
        Exit-RegistryLock -Handle $handle
    }
    'grab' {
        # Tries to get in. "no" in the file means "wasn't let in" — that's what we wait for while
        # the lock is held.
        $handle = Enter-RegistryLock -Dir $Dir
        [System.IO.File]::WriteAllText($Signal, $(if ($handle) { 'entered' } else { 'no' }))
        Exit-RegistryLock -Handle $handle
    }
}
"""


def lock_stand_args(stand: Path, registry: Path, **extra: object) -> list[str]:
    """The shared part of launching any lock stand."""
    assert pwsh
    argv = [
        pwsh,
        "-NoProfile",
        "-File",
        str(stand),
        "-Lib",
        str(COORDINATION_DIR / "lib" / "wave-board-lib.ps1"),
        "-Dir",
        str(registry),
    ]
    for name, value in extra.items():
        argv += [f"-{name}", str(value)]
    return argv


def wait_for_file(path: Path, seconds: float = 60) -> str:
    """Waits for a non-empty file to appear — how a stand reports it's already inside."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path.exists():
            text = path.read_text(encoding="utf-8").strip()
            if text:
                return text
        time.sleep(0.02)
    raise AssertionError(f"the stand never marked itself in {path} within {seconds}s")


@needs_pwsh
def test_two_tabs_are_never_inside_the_claim_at_once(tmp_path: Path) -> None:
    """Exactly one is ever inside the announcement's critical section — checked directly, not by outcome.

    The six-tab check next to this one guards the OUTCOME of the work (addresses came out different)
    and does so PROBABILISTICALLY: on an implementation with no lock it doesn't fail on every run —
    measured at four failures out of five. So a single green run on a build proves nothing about the
    absence of a race, and a wave can't be left under a guard like that.

    Here the actual cause is caught directly. Eight processes enter the critical section on a shared
    time signal; each one, on entry, writes its own mark and checks how many marks are sitting next to
    it. Two — means two are inside, and that stays as a file on disk that outlives the process exiting.
    A shared signal is mandatory: without it the processes drift apart during shell warm-up and might
    not even meet, even where there's no lock at all.

    ‼️ This same guard is responsible for portability. Mutual exclusion is held by the system (a file
    opened with no shared access); on Windows this is verified, on other systems .NET fakes it through
    advisory kernel locks. There's no way to test this on the development machine — but the guard runs
    on WHATEVER system the toolkit is actually launched on, and won't let a silent failure through.
    """
    assert pwsh
    registry = tmp_path / "streams"
    registry.mkdir()
    marks = tmp_path / "marks"
    marks.mkdir()
    stand = tmp_path / "lock-stand.ps1"
    stand.write_text(LOCK_STAND, encoding="utf-8")

    for _ in range(3):
        start = (datetime.now() + timedelta(seconds=3)).isoformat(timespec="seconds")
        running = [
            subprocess.Popen(
                lock_stand_args(stand, registry, Marks=marks, StartAt=start, HoldMs=200),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            for _ in range(8)
        ]
        for process in running:
            out, err = process.communicate(timeout=180)
            # Read out the output instead of waiting silently: a full pipe would hang the process
            # solid, and the stand wouldn't crash, it would hang until the wait limit.
            assert process.returncode == 0, (
                f"a stand process never took the lock at all: {err.decode('utf-8', 'replace')}"
                f"{out.decode('utf-8', 'replace')}"
            )
        left = [path.name for path in marks.glob("inside-*")]
        assert not left, f"a process exited without clearing its own mark: {left}"

    breached = sorted(path.read_text(encoding="utf-8") for path in marks.glob("violation-*"))
    assert not breached, (
        f"two processes entered the announcement's critical section at once: {breached}"
    )


@needs_pwsh
def test_a_held_lock_keeps_the_neighbour_out(tmp_path: Path) -> None:
    """While the lock is held, a neighbour isn't let inside — and honestly walks away with nothing.

    The other side of the mutual-exclusion stand: that one catches two getting in, this one catches
    whether a refusal happens at all. Without it a "lock" could let everyone in and still look
    healthy: no mark of two being inside would ever appear, simply because the processes happened to
    miss each other in time.

    Along the way this also checks that the wait ends in a refusal, not a hang: the stand swaps the
    wait limit for a short one.
    """
    registry = tmp_path / "streams"
    registry.mkdir()
    stand = tmp_path / "role-stand.ps1"
    stand.write_text(LOCK_ROLES, encoding="utf-8")

    held = tmp_path / "held.txt"
    release_now = tmp_path / "release.txt"
    # The holder sits inside until the check allows it to exit: this way there's no time margin at
    # all, that a slow machine could eat up, between "a neighbour tries to get in" and "the lock is
    # still held".
    holder = subprocess.Popen(
        lock_stand_args(
            stand, registry, Role="hold", Signal=held, Until=release_now, HoldMs=120000
        ),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        wait_for_file(held)
        answer = tmp_path / "answer.txt"
        taker = subprocess.run(
            lock_stand_args(stand, registry, Role="grab", Signal=answer, WaitSeconds=2),
            capture_output=True,
            timeout=120,
        )
        assert taker.returncode == 0, taker.stderr.decode("utf-8", "replace")
        assert answer.read_text(encoding="utf-8").strip() == "no", (
            "a neighbour entered the critical section while the lock was held"
        )
    finally:
        release_now.write_text("go", encoding="utf-8")
        kept, failed = holder.communicate(timeout=180)
        assert holder.returncode == 0, (
            f"the holder stand crashed: {failed.decode('utf-8', 'replace')}"
            f"{kept.decode('utf-8', 'replace')}"
        )


@needs_pwsh
def test_a_killed_holder_frees_the_lock_at_once(tmp_path: Path) -> None:
    """A killed tab frees the lock immediately — nothing to wait for and nothing to seize.

    This is exactly why the lock is held by a HANDLE, not by the file's existence. By file existence
    a crashed tab would lock up the board until the lock "goes stale", and seizing a stale one can't
    be made safe with off-the-shelf means: the decision "I'm taking it" is made based on one file
    state, while a DIFFERENT one gets taken away — a neighbour's fresh lock gets seized while that
    neighbour is still working inside it.

    The lock file STAYS on disk, and that's checked too: it must not be deleted — a second process
    would create the file anew and take the lock on the new one, while the first still holds the old one.
    """
    registry = tmp_path / "streams"
    registry.mkdir()
    stand = tmp_path / "role-stand.ps1"
    stand.write_text(LOCK_ROLES, encoding="utf-8")

    held = tmp_path / "held.txt"
    holder = subprocess.Popen(
        lock_stand_args(stand, registry, Role="hold", Signal=held, HoldMs=60000),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    wait_for_file(held)
    # Kill the holder without letting it close the handle: this is how a tab closed mid-word leaves.
    holder.kill()
    # Read out the output here too: the pipe could have filled before the kill, and then waiting for
    # the process to end would hang solid.
    holder.communicate(timeout=60)

    answer = tmp_path / "answer.txt"
    taker = subprocess.run(
        lock_stand_args(stand, registry, Role="grab", Signal=answer, WaitSeconds=5),
        capture_output=True,
        timeout=120,
    )
    assert taker.returncode == 0, taker.stderr.decode("utf-8", "replace")
    # ‼️ Judge by the ANSWER, not by the clock. The stand's wait limit is set short: had the killed
    # tab not released the lock, the one trying to take it would have come back with "no". Measuring
    # wall-clock time here would add nothing, and would instead tie the check to machine speed: on a
    # loaded build box a single shell launch already eats seconds, and the check would fail on
    # correct code.
    assert answer.read_text(encoding="utf-8").strip() == "entered", (
        "the killed tab's lock wasn't released — the board is locked until the wait limit"
    )
    assert (registry / ".claim.lock").exists(), (
        "the lock file was deleted — a second process would take the lock on a new one while the first still holds the old one"
    )


# Holds the named file, letting no one else in — the way antivirus, Windows Search, a backup tool,
# or a cloud-sync folder holds it for a fraction of a second.
HOLD_FILE_STAND = """#Requires -Version 7
param([string]$Path, [string]$Signal, [int]$HoldMs, [string]$UntilLockTaken = '', [int]$ExtraMs = 0)
$stream = [System.IO.File]::Open($Path, 'Open', 'Read', 'None')
try {
    [System.IO.File]::WriteAllText($Signal, 'holding')
    if ($UntilLockTaken) {
        # Released on an EVENT, not by the clock: wait until the announcing tab takes the registry
        # lock, and only then sit out a short extra bit. Otherwise the check's safety margin is the
        # gap between "how long we hold it" and "how fast the tab gets around to reading", and on a
        # machine three times slower that gap vanishes: the hold ends before the file gets read, and
        # the check turns green for nothing.
        $till = (Get-Date).AddMilliseconds($HoldMs)
        while ((Get-Date) -lt $till) {
            try {
                $probe = [System.IO.File]::Open($UntilLockTaken, 'OpenOrCreate', 'Write', 'None')
                $probe.Dispose()
            } catch {
                # The lock is held — meaning the tab is already inside and about to read the claim.
                break
            }
            Start-Sleep -Milliseconds 10
        }
        Start-Sleep -Milliseconds $ExtraMs
    } else {
        Start-Sleep -Milliseconds $HoldMs
    }
} finally {
    $stream.Dispose()
}
"""


def hold_file(
    tmp_path: Path,
    target: Path,
    hold_ms: int,
    until_lock_taken: Path | None = None,
    extra_ms: int = 0,
) -> subprocess.Popen:
    """Takes a file away from everyone else and returns the holder once it's already holding it.

    `until_lock_taken` — the registry lock's path: the hold then lasts until the announcing tab takes
    the lock, plus `extra_ms` on top. This way the check doesn't depend on machine speed.
    """
    assert pwsh
    stand = tmp_path / "file-holder.ps1"
    stand.write_text(HOLD_FILE_STAND, encoding="utf-8")
    signal = tmp_path / f"holding-{target.name}.txt"
    argv = [
        pwsh,
        "-NoProfile",
        "-File",
        str(stand),
        "-Path",
        str(target),
        "-Signal",
        str(signal),
        "-HoldMs",
        str(hold_ms),
    ]
    if until_lock_taken is not None:
        argv += ["-UntilLockTaken", str(until_lock_taken), "-ExtraMs", str(extra_ms)]
    holder = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    wait_for_file(signal)
    return holder


@needs_pwsh
def test_a_briefly_locked_claim_file_is_waited_out_not_skipped(tmp_path: Path) -> None:
    """A neighbour's claim that got taken away for an instant is WAITED OUT — not treated as nonexistent.

    A claim file gets taken away for a fraction of a second by antivirus, Windows Search, a backup
    tool, and a cloud-sync folder. It used to be read in a single attempt, and any such failure
    silently turned the neighbour into someone who doesn't exist: a second tab took its number, cheerfully
    reported success, and warned about nothing. The dispute-resolution circle that followed read the
    same corrupted snapshot and didn't see the rival either — the address collision stuck forever.

    The findings board has been protected from this same trouble by retries from the very start; the
    claim registry was left without them, and the excuse "there's only one writer for the file" answers
    a question about writing, not about reading.
    """
    board = tmp_path / "board.jsonl"
    first = tmp_path / "first"
    claim_bare(board, first)
    assert address_of(board, first).endswith("/1"), (
        "the check is set up wrong: the first number wasn't taken"
    )

    # The hold lasts until the announcing tab takes the registry lock, plus half a second on top —
    # it would hold that long on any machine, fast or three times slower.
    holder = hold_file(
        tmp_path,
        claim_file_of(board, first),
        20000,
        until_lock_taken=board.parent / "streams" / ".claim.lock",
        extra_ms=500,
    )
    try:
        second = tmp_path / "second"
        out = claim_bare(board, second)
        assert address_of(board, second).endswith("/2"), (
            f"a neighbour with a locked claim file was counted as nonexistent — its number was issued a second time: {out!r}"
        )
    finally:
        holder.communicate(timeout=60)


@needs_pwsh
def test_an_unreadable_claim_file_refuses_the_claim_instead_of_reusing_the_number(
    tmp_path: Path,
) -> None:
    """A neighbour's claim can't be read at all — announcing refuses out loud, instead of handing out
    its number again.

    Retries save you from a brief obstacle, but not a long one. What's left is one choice: refuse for
    a few seconds, asking to retry — or silently hand the neighbour's own number to someone else a
    second time and leave two streams sharing one address forever. A refusal is fixable, an address
    collision isn't.
    """
    board = tmp_path / "board.jsonl"
    first = tmp_path / "first"
    claim_bare(board, first)

    holder = hold_file(tmp_path, claim_file_of(board, first), 20000)
    try:
        second = tmp_path / "second"
        second.mkdir()
        started = time.monotonic()
        done = tool(board, "-Mode", "Claim", cwd=second)
        spent = time.monotonic() - started

        assert done.returncode != 0, (
            f"announcing went through without seeing the neighbour — the addresses collided silently: {done.stdout!r}"
        )
        assert "couldn't read" in done.stderr, (
            f"the refusal didn't name the reason: {done.stderr!r}"
        )
        assert spent < 15, f"the refusal took {spent:.1f}s — the tab was made to wait for nothing"
        # There's still only one claim in the registry — the first tab's. We don't read its content:
        # the stand is holding its file, and looking inside it is exactly what the check forbids.
        #
        # ‼️ This checks the FIRST registry read — the one that happens before writing your own claim.
        # For the second one, in the dispute-resolution circle, a refusal there leaves the claim in
        # the registry: it's already been written. The harm from that is small (the number is chosen
        # from a full snapshot, and announcing again would return the same one), but this check can't
        # promise "after a refusal there will be no claim" at all.
        assert len(list((board.parent / "streams").glob("*.json"))) == 1, (
            "the refusal came, yet the claim landed anyway — neighbours will see a ghost stream"
        )
    finally:
        holder.kill()
        holder.communicate(timeout=60)


# Kinds of claim-file corruption. All four are real, not invented: an empty file and one cut off
# midway are left behind by a write interrupted mid-word; a claim with no worktree is a claim from a
# DIFFERENT version of the toolkit; a file of nothing but spaces is the same interrupted write on a
# different filesystem.
BROKEN_CLAIMS = {
    "empty file": "",
    "spaces only": "   \n  \n",
    "cut off midway": '{"wave":"wave6","stream":"3","worktr',
    "another version's claim, no worktree": '{"wave":"wave6","stream":"3"}',
}


def spoil_claim(board: Path, worktree: Path, text: str) -> None:
    """Corrupts the named tab's claim file — the way an interrupted write corrupts it."""
    claim_file_of(board, worktree).write_text(text, encoding="utf-8")


@needs_pwsh
@pytest.mark.parametrize("porch", sorted(BROKEN_CLAIMS), ids=lambda name: name.split(",")[0])
def test_a_broken_claim_file_never_makes_its_stream_invisible(tmp_path: Path, porch: str) -> None:
    """A corrupted claim must not make its stream silently invisible — not to neighbours, not to its owner.

    Same root cause as a locked file: the file sits right there, and the stream vanishes from the
    list. The only difference is that a lock passes on its own and corruption doesn't; for whoever is
    choosing a number from the registry or looking up a task's owner, there's no difference at all.

    This outcome stayed silent until the last fix, and its price was two streams with one address: a
    second tab announced, got the neighbour's address, and warned about nothing. The owner of the
    corrupted claim was invisible to themselves too: release answered "no claim on this tab — nothing
    to release" and exited with success, and the stream listing said "no stream claims".
    """
    board = tmp_path / "board.jsonl"
    first = tmp_path / "first"
    claim_bare(board, first)
    taken = address_of(board, first)
    spoil_claim(board, first, BROKEN_CLAIMS[porch])

    second = tmp_path / "second"
    second.mkdir()
    claimed = tool(board, "-Mode", "Claim", cwd=second)
    assert claimed.returncode != 0, (
        f"the second tab announced right over an invisible neighbour: {claimed.stdout!r}"
    )
    assert "broken and won't parse" in claimed.stderr, (
        f"the refusal didn't name the reason: {claimed.stderr!r}"
    )
    assert taken not in claimed.stdout, "the neighbour's address was issued a second time"

    # The owner of the corrupted claim must not hear "nothing to release": the stream is still theirs.
    given = tool(board, "-Mode", "Release", cwd=first)
    assert given.returncode != 0, f"release succeeded with a corrupted claim: {given.stdout!r}"
    assert "nothing to release" not in given.stdout, (
        f"the owner was told there's no claim — the stream will stay listed as theirs: {given.stdout!r}"
    )

    # And "who's running which stream" must not answer "none".
    listed = tool(board, "-Mode", "Streams", cwd=first)
    assert "No stream claims" not in listed.stdout, (
        f"the stream listing declared the registry empty even though a claim sits right there: {listed.stdout!r}"
    )


@needs_pwsh
def test_an_unusual_but_valid_claim_file_is_still_read(tmp_path: Path) -> None:
    """A legitimate but unusual claim still gets read — strictness must not catch its own.

    A refusal over a corrupted claim stops work for every tab in the project until the file is fixed.
    That cost can't be paid for a false positive, so the other side is checked too: a claim in
    UTF-16, in UTF-8 with a byte-order mark, with Windows line endings, and with an extra unknown
    field are all legitimate claims, and the stream behind them must stay visible.
    """
    board = tmp_path / "board.jsonl"
    first = tmp_path / "first"
    claim_bare(board, first)
    path = claim_file_of(board, first)
    record = json.loads(path.read_text(encoding="utf-8"))
    record["unseen_field"] = "from a future version"
    text = json.dumps(record, ensure_ascii=False, indent=2).replace("\n", "\r\n")

    for encoding in ("utf-16", "utf-8-sig"):
        path.write_text(text, encoding=encoding)
        second = tmp_path / f"second-{encoding}"
        out = claim_bare(board, second)
        assert address_of(board, second).endswith("/2"), (
            f"a legitimate claim in {encoding} was mistaken for a corrupted one — the addresses collided: {out!r}"
        )
        claim_file_of(board, second).unlink()


@needs_pwsh
def test_the_task_owner_question_never_answers_nobody_when_a_claim_is_busy(tmp_path: Path) -> None:
    """ "Whose piece of work is this" doesn't answer "no one's taken it" while a neighbour's claim can't be read.

    The project's rules require asking this question BEFORE offering the owner work outside their
    own tasks. An answer of "no one's taken this task" is a direct green light to take someone else's
    piece, and the owner will confirm it, because they have no way of knowing otherwise. The cost is
    two tabs doing the same work and colliding in a merge conflict — not the "invisible line in the
    listing" that's usually the excuse for tolerating this.
    """
    board = tmp_path / "board.jsonl"
    owner = tmp_path / "task-owner"
    claim(board, owner, "wave6", "3", "-Tasks", "10-13")

    asking = tmp_path / "asker"
    asking.mkdir()
    holder = hold_file(tmp_path, claim_file_of(board, owner), 20000)
    try:
        asked = tool(board, "-Mode", "Streams", "-Task", "11", cwd=asking)
        assert "isn't claimed by any stream" not in asked.stdout, (
            f"an unrelated task was declared unclaimed — a tab will take it with the owner's blessing: {asked.stdout!r}"
        )
        assert asked.returncode != 0, (
            f"the answer came out confident even though the registry is incomplete: {asked.stdout!r}"
        )
    finally:
        holder.kill()
        holder.communicate(timeout=60)


@needs_pwsh
def test_a_finding_for_a_released_stream_is_refused_even_when_its_claim_is_busy(
    tmp_path: Path,
) -> None:
    """A finding for a RELEASED stream is refused even when its claim can't be read at that instant.

    With an intact registry, the refusal arrives as designed. With that same stream's claim file
    locked, the entry used to be accepted with a report saying "the stream hasn't announced itself
    yet — it'll wait for its claim and arrive in the first minute of work". There will never be a
    claim: the stream is released. The cost is a lost finding plus a reassured author who, after a
    report like that, never sets up a fallback item in the plan.
    """
    board = tmp_path / "board.jsonl"
    gone = tmp_path / "released"
    claim(board, gone, "wave6", "4")
    given = release(board, gone)
    assert given.returncode == 0, given.stderr

    holder = hold_file(tmp_path, claim_file_of(board, gone), 20000)
    try:
        author = tmp_path / "author"
        author.mkdir()
        done = tool(board, "-Mode", "Add", "-To", "wave6/4", "-Title", "finding", cwd=author)
        assert done.returncode != 0, (
            f"a finding was accepted for a released stream: {done.stdout!r}"
        )
        assert "hasn't announced itself yet" not in done.stdout, (
            f"a released stream was passed off as one never opened — the author would relax, and "
            f"the finding would vanish: {done.stdout!r}"
        )
    finally:
        holder.kill()
        holder.communicate(timeout=60)


@needs_pwsh
def test_refusals_about_the_registry_directory_name_the_real_cause(tmp_path: Path) -> None:
    """A refusal about the claims folder names the real cause, not one canned line for every kind of trouble.

    It used to answer any trouble with "there's not a folder where the claims folder should be,
    remove it" — on a nonexistent drive and in a folder with no permissions alike, where there was
    nothing to remove. Then a branch with a real reason appeared, but the reason turned out empty:
    creating a folder over a blocked path silently reports success, having created nothing. And a
    nonexistent drive never even got that far: the tool used to crash earlier, while parsing the
    path, and leaked a raw system message.
    """
    blocked = tmp_path / "in-the-way"
    blocked.write_text("I'm a file, not a folder", encoding="utf-8")
    tab = tmp_path / "tab"
    tab.mkdir()

    denied = tool(blocked / "board.jsonl", "-Mode", "Claim", cwd=tab)
    assert denied.returncode != 0, "announcing went through right over a blocked path"
    assert "blocked by a file" in denied.stderr and str(blocked) in denied.stderr, (
        f"the culprit wasn't named: {denied.stderr!r}"
    )

    # A nonexistent drive: the refusal must be ours, in plain terms, not a raw system message.
    missing = tool(dead_board_path(), "-Mode", "Claim", cwd=tab)
    assert missing.returncode != 0, "announcing went through on a nonexistent drive"
    assert "claims folder" in missing.stderr, (
        f"the refusal didn't come from the tool but was a raw system message: {missing.stderr!r}"
    )


@needs_pwsh
def test_an_unopenable_lock_refuses_at_once_instead_of_waiting_for_a_neighbour(
    tmp_path: Path,
) -> None:
    """A lock that can't be opened at all refuses right away — it doesn't pass itself off as a
    neighbour holding it.

    A contested lock and an unfixable obstacle arrive the same way: a failed file open. Confuse them,
    and a tab honestly waits half a minute, prints a scary "another session is announcing right now",
    and then fails anyway one step later. Before the lock existed, the refusal here was instant and honest.

    The obstacle is chosen to reach exactly the point of TELLING THEM APART: the registry folder is
    real (otherwise everything would end earlier, on the folder check), while a folder sits where the
    lock FILE itself should be — it can't be opened as a file, not now and not in half a minute.
    """
    board = tmp_path / "board.jsonl"
    registry = board.parent / "streams"
    registry.mkdir(parents=True)
    (registry / ".claim.lock").mkdir()

    tab = tmp_path / "tab"
    tab.mkdir()
    started = time.monotonic()
    done = tool(board, "-Mode", "Claim", cwd=tab)
    spent = time.monotonic() - started

    assert done.returncode != 0, (
        f"announcing went through right over a lock that can't be set up: {done.stdout!r}"
    )
    assert "couldn't set up the claim registry lock" in done.stderr, (
        f"the refusal didn't name the reason: {done.stderr!r}"
    )
    assert spent < 15, (
        f"the refusal took {spent:.1f}s — an obstacle was mistaken for a neighbour holding it"
    )


@needs_pwsh
def test_a_blocked_registry_path_refuses_at_once_instead_of_waiting(tmp_path: Path) -> None:
    """An unfixable obstacle refuses right away and for real — it doesn't pass itself off as a
    neighbour holding a lock.

    A contested lock and an obstacle are easy to confuse: both arrive as a failed file open. Confuse
    them, and a tab honestly waits out the full limit, prints a scary "another session is announcing
    right now", and then fails anyway while writing its claim. Before the lock existed, the refusal
    here was instant and honest.

    The obstacle is the simplest one there is: a file sits where the claims folder should be.
    This checks both the refusal's text and its timing: waiting for the lock would give itself away in seconds.
    """
    board = tmp_path / "board.jsonl"
    # A file sits where the claims folder should be. No folder can be set up there, and waiting for
    # it makes no sense.
    (board.parent / "streams").write_text("not a folder", encoding="utf-8")

    tab = tmp_path / "tab"
    tab.mkdir()
    started = time.monotonic()
    done = tool(board, "-Mode", "Claim", cwd=tab)
    spent = time.monotonic() - started

    assert done.returncode != 0, (
        f"announcing went through right over a broken registry: {done.stdout!r}"
    )
    assert "not a folder" in done.stderr, f"the refusal didn't name the reason: {done.stderr!r}"
    assert spent < 15, (
        f"the refusal took {spent:.1f}s — an obstacle was mistaken for a neighbour holding it"
    )


needs_windows_acl = pytest.mark.skipif(
    os.name != "nt" or not shutil.which("icacls"),
    reason="nothing to close folder access with — Windows access rules aren't available",
)


def deny_listing(folder: Path) -> None:
    """Blocks reading the folder's CONTENTS while leaving access to the files themselves.

    That's how Windows folder protection and part of the endpoint-security tools behave, and on a
    network share it's the right to enter without the right to list. This is exactly the state in
    which a folder listing used to answer with emptiness.
    """
    who = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}"
    done = subprocess.run(
        ["icacls", str(folder), "/deny", f"{who}:(RD)"], capture_output=True, timeout=60
    )
    assert done.returncode == 0, done.stdout.decode("utf-8", "replace")


def dead_board_path() -> Path:
    """A board path on a drive that does NOT exist on this machine.

    ‼️ The drive letter isn't hardcoded: on a build box or a machine with network drives, a hardcoded
    letter might turn out to be live, and the check would silently change meaning — a dead path would
    become an ordinary one. No free letter found — skip honestly, rather than turn green for nothing.
    """
    if os.name != "nt":
        pytest.skip("finding a nonexistent drive is written for Windows")
    for letter in "ZYXWVUT":
        if not os.path.exists(f"{letter}:\\"):
            return Path(f"{letter}:/no-such-drive/board.jsonl")
    pytest.skip("no free drive letter — nothing to build a dead path from")


def deny_listing_or_skip(folder: Path) -> None:
    """Denies access and MAKES SURE it's actually denied; if it didn't take, skips with a reason.

    ‼️ An access denial doesn't work under every account: some service accounts bypass it, and then
    the check silently changes meaning — there's no obstacle, and the check either turns green for
    nothing or fails on correct code. That's exactly what happened on the build box. The check must
    neither turn green silently nor fail where there's nothing to check.
    """
    deny_listing(folder)
    try:
        os.listdir(folder)
    except PermissionError:
        return
    allow_listing(folder)
    pytest.skip("folder access denial doesn't work here — nothing to check")


def allow_listing(folder: Path) -> None:
    """Restores permissions — otherwise the folder won't be deletable and temp-folder cleanup breaks."""
    who = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}"
    subprocess.run(["icacls", str(folder), "/remove:d", who], capture_output=True, timeout=60)


@needs_pwsh
@needs_windows_acl
def test_an_unlistable_registry_is_never_taken_for_an_empty_one(tmp_path: Path) -> None:
    """A claims folder that can't be listed is not "no claims".

    The quietest hole in the whole mechanism, and it wasn't in reading files, it was in the VERY
    FIRST question: what's even in the folder. Listing through the shell with a name pattern, when
    access to the folder's contents is closed off, returns an empty list and REPORTS NO ERROR —
    nothing to catch, and the whole strict guard further up the code simply never got called at all.

    Out in the open it looked like this: a neighbour is running the first stream, a second tab
    announces and gets the same number with a success code; "whose piece is this" answers "nobody
    took it"; a finding for the live stream gets "the stream hasn't announced itself yet". All of it
    silent.
    """
    board = tmp_path / "board.jsonl"
    first = tmp_path / "first"
    claim(board, first, "wave6", "1", "-Tasks", "10-13")
    registry = board.parent / "streams"

    deny_listing_or_skip(registry)
    try:
        second = tmp_path / "second"
        second.mkdir()
        claimed = tool(board, "-Mode", "Claim", "-Wave", "wave6", cwd=second)
        assert claimed.returncode != 0, (
            f"a tab announced against an invisible registry — its number will collide with a neighbour's: {claimed.stdout!r}"
        )
        assert "couldn't list" in claimed.stderr, f"the reason wasn't named: {claimed.stderr!r}"

        asked = tool(board, "-Mode", "Streams", "-Task", "11", cwd=second)
        assert "isn't claimed by any stream" not in asked.stdout, (
            f"an unrelated task was declared unclaimed against an invisible registry: {asked.stdout!r}"
        )
        assert asked.returncode != 0, f"the answer came out confident: {asked.stdout!r}"

        offered = tool(board, "-Mode", "Add", "-To", "wave6/1", "-Title", "finding", cwd=second)
        assert "hasn't announced itself yet" not in offered.stdout, (
            f"a live stream was passed off as one never opened: {offered.stdout!r}"
        )
        assert offered.returncode != 0, (
            f"a finding was accepted against an invisible registry: {offered.stdout!r}"
        )
    finally:
        allow_listing(registry)


@needs_pwsh
@needs_windows_acl
def test_handing_over_a_stream_does_not_pass_on_an_unreadable_registry(tmp_path: Path) -> None:
    """A stream can't be released while the registry can't be read: otherwise a finding stays unclaimed forever.

    A subtle seam: parsing a "wave/stream" address relies on the list of announced wave names when
    the wave is named BY A WORD. That list is derived from the registry, and used to be built once,
    tolerantly. An incomplete list means the address doesn't parse, the finding no longer counts as
    this stream's finding, the inbox looks empty — and release succeeds, leaving the entry on the
    board forever. The finding's author, meanwhile, has already been told "a session is running this
    stream, it'll most likely get there on its own".

    The wave is deliberately named by a word: for waves named by number or date, address parsing
    never goes to the registry, and this obstacle changes nothing there.
    """
    board = tmp_path / "board.jsonl"
    owner = tmp_path / "owner"
    claim(board, owner, "sprint-alpha", "1")
    neighbour = tmp_path / "neighbour"
    claim(board, neighbour, "sprint-alpha", "2")
    add(board, "sprint-alpha/1", "important finding", cwd=neighbour)

    # Control: with an intact registry, release is refused — an unread finding sits in the inbox.
    control = release(board, owner)
    assert control.returncode != 0, "the check is set up wrong: the inbox came out empty"
    assert "still has" in control.stderr, control.stderr

    registry = board.parent / "streams"
    deny_listing_or_skip(registry)
    try:
        given = release(board, owner)
        assert given.returncode != 0, (
            f"a stream released against an invisible registry — the finding stays unclaimed on the board: {given.stdout!r}"
        )
        assert "released" not in given.stdout, (
            f"the tab was told the stream was released: {given.stdout!r}"
        )
    finally:
        allow_listing(registry)


needs_git = pytest.mark.skipif(
    not shutil.which("git"), reason="git not found — nothing to set up trees with"
)


def real_worktrees(root: Path, tabs: dict[str, str]) -> None:
    """A real repository with worktrees: {folder name: branch name}.

    It's real because part of a stream's names comes from git, and on plain stub folders such names
    simply never appear — the check would silently weaken.
    """
    main = root / "repo"

    def git(*args: str, cwd: Path = main) -> None:
        done = subprocess.run(
            ["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=120
        )
        assert done.returncode == 0, done.stderr

    main.mkdir(parents=True)
    git("init", "-q", "-b", "main", ".")
    git("config", "user.email", "check@stand")
    git("config", "user.name", "check")
    (main / "readme.md").write_text("probe", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "start")
    for folder, branch in tabs.items():
        git("worktree", "add", "-q", "-b", branch, str(root / folder))


def rename_branch(tab: Path, name: str) -> None:
    """Renames a worktree's branch — the same way it gets renamed by hand by the middle of a wave."""
    done = subprocess.run(
        ["git", "branch", "-m", name], cwd=str(tab), capture_output=True, text=True, timeout=120
    )
    assert done.returncode == 0, done.stderr


@needs_pwsh
@needs_git
def test_a_reused_branch_name_belongs_to_the_one_who_carries_it_now(tmp_path: Path) -> None:
    """A name a stream only REMEMBERS goes to whoever carries it now — and only to them.

    Branch names get reused in a live repository. Let name memory exist without this rule, and a
    name could legitimately point at two streams at once, while closing a finding with a named
    address is SHARED: whoever closed it first silenced it for everyone. Reproduced: the finding went
    to both tabs, both were told "handled — close it", and the one that only remembers the name
    silenced the other's finding. The real addressee saw nothing at all and released green with an
    empty inbox, while the author got "acknowledged" from a stream they never named.

    Hence the rule: no more than one stream answers to any given name, and whoever carries the name
    now wins over whoever only remembers it.
    """
    real_worktrees(tmp_path, {"first": "alpha", "second": "spare", "third": "third-branch"})
    board = tmp_path / "board.jsonl"
    first = tmp_path / "first"
    second = tmp_path / "second"
    claim(board, first, "wave9", "1")
    rename_branch(first, "gamma")
    # The first tab remembers "alpha"; announcing again, it keeps that memory.
    claim(board, first, "wave9", "1")
    # The second tab takes the freed-up name — ordinary business in a live repository.
    rename_branch(second, "alpha")
    claim(board, second, "wave9", "2")

    offered = tool(
        board,
        "-Mode",
        "Add",
        "-To",
        "alpha",
        "-Title",
        "for the current alpha",
        cwd=tmp_path / "third",
        known=True,
    )
    assert offered.returncode == 0, f"the finding wasn't accepted: {offered.stderr!r}"

    to_carrier = run_deliver(board, second, "Start", "carrier")
    assert "for the current alpha" in to_carrier, (
        f"the finding didn't reach whoever carries the name now: {to_carrier!r}"
    )
    to_rememberer = run_deliver(board, first, "Start", "rememberer")
    assert "for the current alpha" not in to_rememberer, (
        "the finding also went to whoever only remembers the name — it would silence it at the real "
        f"addressee's: {to_rememberer!r}"
    )

    # And it must not be able to close someone else's named finding even knowing the id.
    mark = offered.stdout.split("id ")[1].split(")")[0].strip()
    denied = tool(board, "-Mode", "Done", "-Id", mark, cwd=first)
    assert denied.returncode != 0, (
        "someone else's named finding was closed — the addressee will never see it"
    )
    assert "not you" in denied.stderr, f"the refusal didn't name the reason: {denied.stderr!r}"

    # A human can see that the name was taken away from the stream.
    listed = run_tool(board, "-Mode", "Streams", cwd=first)
    assert "names taken away: alpha" in listed, (
        f"the taken-away name isn't shown anywhere — a human won't notice the discrepancy: {listed!r}"
    )


@needs_pwsh
@needs_windows_acl
def test_a_released_stream_gets_nothing_even_when_the_registry_is_unreadable(
    tmp_path: Path,
) -> None:
    """A released stream gets no findings even when its claim is missing from the registry snapshot.

    Normally a released stream stays quiet because it doesn't answer to any name — that's decided
    against the whole registry at once. But the registry snapshot can turn out incomplete: the claims
    folder didn't list, while its own file is still read directly. Then names fall back to the ones
    the stream carries — and a released stream would get the finding again, along with an instruction
    to close it.

    The guard against this case lives inside the delivery guard itself. The check sets up exactly
    that state: folder listing blocked, its own file accessible.
    """
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "departing"
    claim_bare(board, mine)
    add(board, "departing", "leftover finding", cwd=tmp_path)
    given = release(board, mine, "-Force")
    assert given.returncode == 0, given.stderr

    registry = board.parent / "streams"
    deny_listing_or_skip(registry)
    try:
        brought = run_deliver(board, mine, "Start", "released-no-registry")
        assert "leftover finding" not in brought, (
            f"a released stream got a finding through fallback names: {brought!r}"
        )
    finally:
        allow_listing(registry)


@needs_pwsh
@needs_git
def test_a_name_two_streams_remember_is_refused_with_the_real_reason(tmp_path: Path) -> None:
    """A name remembered by two streams and carried by neither is refused with the REAL reason.

    Such a name deliberately goes to no one: otherwise the finding would reach both, and closing a
    named address is shared — either side could clear it for the other. The refusal used to say the
    addressee wasn't among the worktrees and offer three explanations, none of them correct; the
    truth was visible only in the stream listing, which the refusal didn't even point to. We kept
    catching defects circle after circle over misleading refusals like this.
    """
    real_worktrees(tmp_path, {"first": "shared", "second": "spare", "third": "third-branch"})
    board = tmp_path / "board.jsonl"
    first, second = tmp_path / "first", tmp_path / "second"
    claim(board, first, "wave9", "1")
    rename_branch(first, "first-new")
    claim(board, first, "wave9", "1")
    # The second tab takes the same name and also moves off it: now "shared" is remembered by two and
    # carried by neither.
    rename_branch(second, "shared")
    claim(board, second, "wave9", "2")
    rename_branch(second, "second-new")
    claim(board, second, "wave9", "2")

    denied = tool(
        board,
        "-Mode",
        "Add",
        "-To",
        "shared",
        "-Title",
        "for whom?",
        cwd=tmp_path / "third",
        known=True,
    )
    assert denied.returncode != 0, (
        f"a finding was accepted by a name that belongs to no one: {denied.stdout!r}"
    )
    assert "is remembered by two streams" in denied.stderr, (
        f"the real reason wasn't named: {denied.stderr!r}"
    )
    assert "not among the worktrees" not in denied.stderr, (
        f"the refusal still explains the trouble incorrectly: {denied.stderr!r}"
    )
    assert "-Mode Streams" in denied.stderr, (
        f"the human wasn't pointed to where the discrepancy is visible: {denied.stderr!r}"
    )


@needs_pwsh
def test_a_released_stream_neither_gets_findings_nor_kills_them(tmp_path: Path) -> None:
    """A released stream neither gets delivery nor gets to close a finding.

    It was just told "findings will no longer be accepted", while delivery kept carrying them — and
    the delivery text tells the reader outright to close the record if it doesn't apply to their
    work. Closing a named address is SHARED, so a released stream would silence the finding for good:
    its author would get "acknowledged" while there was no one left to handle it. A released stream's
    inbox is non-empty exactly when it released with -Force — what's left then gets moved into "Wave
    Loose Ends" by hand, not closed by a tab that no longer exists.
    """
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "departing"
    claim_bare(board, mine)
    mark = add(board, "departing", "leftover finding", cwd=tmp_path)

    given = release(board, mine, "-Force")
    assert given.returncode == 0, given.stderr
    assert "released" in given.stdout, given.stdout

    brought = run_deliver(board, mine, "Start", "after-release")
    assert "leftover finding" not in brought, (
        f"a released stream got the finding delivered — it has nothing to do with it: {brought!r}"
    )

    denied = tool(board, "-Mode", "Done", "-Id", mark, cwd=mine)
    assert denied.returncode != 0, (
        "a released stream closed a finding that no one is left to handle"
    )


@needs_pwsh
@needs_git
def test_a_finding_by_the_current_branch_name_reaches_the_stream(tmp_path: Path) -> None:
    """A finding addressed by the CURRENT branch name is recognized by all three, even though the
    stream announced under a different one.

    The third side of the agreement is accepting a finding. It checks the finding against the
    stream's names, and taking only the ones recorded in the claim means that after a branch rename,
    the stream isn't recognized under its new name: the report to the author gets more cautious than
    the truth ("whether the tab is alive is unknown") in a case where it's actually known the stream
    is being run. The finding isn't lost here, but an unnoticed regression of a fix like this is
    exactly the mechanism by which defects survived circle after circle.

    The trees are real: the branch's current name comes from git, and it doesn't exist at all on stub
    folders.
    """
    real_worktrees(tmp_path, {"tab": "alpha", "neighbour": "neighbour-branch"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    claim(board, tab, "wave6", "1")

    renamed = subprocess.run(
        ["git", "branch", "-m", "beta"], cwd=str(tab), capture_output=True, text=True, timeout=120
    )
    assert renamed.returncode == 0, renamed.stderr

    offered = tool(
        board,
        "-Mode",
        "Add",
        "-To",
        "beta",
        "-Title",
        "by the new name",
        cwd=tmp_path / "neighbour",
        known=True,
    )
    assert offered.returncode == 0, (
        f"acceptance didn't recognize the stream by its new branch name: {offered.stderr!r}"
    )
    assert "is live" in offered.stdout, (
        f"the stream was recognized by something other than its claim — the report to the author is "
        f"more cautious than the truth: {offered.stdout!r}"
    )

    brought = run_deliver(board, tab, "Start", "new-name")
    assert "by the new name" in brought, f"delivery didn't bring the finding: {brought!r}"

    given = release(board, tab)
    assert given.returncode != 0 and "still has" in given.stderr, (
        f"release didn't see the finding: {given.stdout!r} {given.stderr!r}"
    )


@needs_pwsh
@needs_git
def test_a_finding_by_a_former_branch_name_still_reaches_the_stream(tmp_path: Path) -> None:
    """A finding by a FORMER branch name still arrives even after the tab announced itself again.

    A tab can announce a second time, and announcing silently rewrites the claim. Rename the branch
    and announce again, and the old name would vanish from everywhere — a finding sent under it
    wouldn't arrive and wouldn't hold up release either: acceptance would take it in (the tree's still
    there, after all) and promise the author delivery.

    So announcing carries the branch's earlier names into the new claim, and they remain the stream's
    names.
    """
    real_worktrees(tmp_path, {"tab": "alpha", "neighbour": "neighbour-branch"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    claim(board, tab, "wave6", "1")

    subprocess.run(["git", "branch", "-m", "beta"], cwd=str(tab), capture_output=True, timeout=120)
    # A second announcement: the claim is rewritten wholesale, and the former name must survive in it.
    claim(board, tab, "wave6", "1")

    offered = tool(
        board,
        "-Mode",
        "Add",
        "-To",
        "alpha",
        "-Title",
        "by the former name",
        cwd=tmp_path / "neighbour",
        known=True,
    )
    assert offered.returncode == 0, (
        f"the stream forgot its former name — a finding by it wasn't accepted: {offered.stderr!r}"
    )

    brought = run_deliver(board, tab, "Start", "former-name")
    assert "by the former name" in brought, (
        f"a finding by the former name wasn't delivered — it will never arrive: {brought!r}"
    )

    given = release(board, tab)
    assert given.returncode != 0 and "still has" in given.stderr, (
        f"release didn't see the finding by the former name: {given.stdout!r} {given.stderr!r}"
    )


@needs_pwsh
def test_all_three_sides_know_the_stream_by_the_same_names(tmp_path: Path) -> None:
    """Acceptance, delivery, and release must recognize a stream by the SAME set of names.

    The hole here is a different kind than a silent read: the file system doesn't lie at all, the two
    sides of the mechanism just agreed on different things. Acceptance checked names AS OF
    ANNOUNCEMENT TIME, delivery only against those found out RIGHT NOW. A branch gets renamed or
    switched (ordinary business by the middle of a wave), a neighbour posts a finding by the branch
    name the stream is called in the plan: acceptance takes it in and promises "a session is running
    this stream — it'll most likely get there on its own", and delivery never brings it, not this
    turn, not the next day either.

    So it's not the three sides checked separately, but their AGREEMENT: the same name passes through
    acceptance, delivery, and release. Let any pair drift apart and it fails.
    """
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "own-folder"
    claim_bare(board, mine)
    # The stream's branch is named DIFFERENTLY from its folder: that exact mismatch is where the loss lived.
    patch_claim(board, mine, branch="feat/stream-branch")

    taken = tool(
        board,
        "-Mode",
        "Add",
        "-To",
        "feat/stream-branch",
        "-Title",
        "neighbour's finding",
        cwd=tmp_path,
    )
    assert taken.returncode == 0, (
        f"acceptance didn't recognize the stream by its branch name: {taken.stderr!r}"
    )

    brought = run_deliver(board, mine, "Start", "by-branch-name")
    assert "neighbour's finding" in brought, (
        f"acceptance took the finding in, but delivery doesn't know it — it will never arrive: {brought!r}"
    )

    given = release(board, mine)
    assert given.returncode != 0, (
        f"the stream released along with a finding addressed by its branch name: {given.stdout!r}"
    )
    assert "still has" in given.stderr, (
        f"the finding by branch name never made it into the inbox: {given.stderr!r}"
    )


@needs_pwsh
def test_the_owner_of_a_broken_claim_is_told_which_file_to_remove(tmp_path: Path) -> None:
    """The owner of a corrupted claim must learn the file's PATH and a way out that actually works.

    A refusal with no path is a dead end for no reason: "fix the file" doesn't say which one, and
    "announce again" is impossible — announcing reads the whole registry strictly, hits the same
    file, and refuses too. A human reads their own refusal and finds no way out of it.
    """
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "mine"
    claim_bare(board, mine)
    path = claim_file_of(board, mine)
    path.write_text("", encoding="utf-8")

    given = tool(board, "-Mode", "Release", cwd=mine)
    assert given.returncode != 0, f"release went through with a corrupted claim: {given.stdout!r}"
    assert str(path) in given.stderr, f"the path to its own file wasn't named: {given.stderr!r}"
    assert "Remove this file" in given.stderr, f"a working way out wasn't named: {given.stderr!r}"


@needs_pwsh
def test_a_dead_path_is_never_taken_for_an_empty_registry(tmp_path: Path) -> None:
    """A dropped drive or share is not "no claims yet", and the two must not be confused.

    Listing a folder turns one kind of failure into the legitimate answer "no registry yet": the
    first tab to announce is the one that creates it. But the system answers with that exact same
    failure for a DEAD PATH too — a dropped drive, a vanished network share. While the two weren't
    told apart, on a dead path "whose piece is this" answered "no one's taken the task", and release
    answered "no claim on this tab", both with a success code: the same consequence every hole of this
    class has.

    The difference is simple: is there at least one live folder further up the path.
    """
    board = dead_board_path()
    tab = tmp_path / "tab"
    tab.mkdir()

    asked = tool(board, "-Mode", "Streams", "-Task", "11", cwd=tab)
    assert "isn't claimed by any stream" not in asked.stdout, (
        f"on a dead path an unrelated task was declared unclaimed: {asked.stdout!r}"
    )
    assert asked.returncode != 0, f"the answer came out confident on a dead path: {asked.stdout!r}"

    given = tool(board, "-Mode", "Release", cwd=tab)
    assert "nothing to release" not in given.stdout, (
        f"on a dead path it said there's no claim: {given.stdout!r}"
    )
    assert given.returncode != 0, f"release went through on a dead path: {given.stdout!r}"


@needs_pwsh
def test_a_finding_on_a_missing_drive_is_refused_in_our_own_words(tmp_path: Path) -> None:
    """On a broken path the tool refuses, not the system with its raw message.

    Parsing a path through the shell asks it about the drive, and on a nonexistent drive (or a
    dropped network share alike) it crashes outright. This was fixed for announcing a while back, and
    accepting a finding failed the exact same way — leaking a raw system message that tells a human
    neither what happened nor what to do.
    """
    tab = tmp_path / "tab"
    tab.mkdir()
    done = tool(
        dead_board_path(),
        "-Mode",
        "Add",
        "-To",
        "wave6/3",
        "-Title",
        "finding",
        cwd=tab,
    )
    assert done.returncode != 0, "a finding landed on a nonexistent drive"
    # Any link in the chain could refuse (listing the registry, writing to the board) — what matters
    # is that the TOOL refuses in its own words, not the system with a raw message.
    assert "claim" in done.stderr or "board" in done.stderr, (
        f"the refusal didn't come from the tool: {done.stderr!r}"
    )
    assert not done.stderr.strip().startswith("Cannot find drive"), (
        f"a raw system message leaked out: {done.stderr!r}"
    )


@needs_pwsh
def test_a_leftover_lock_file_is_neither_a_barrier_nor_a_claim(tmp_path: Path) -> None:
    """A leftover lock file neither blocks announcing nor counts as a stream's claim.

    The lock file lives forever, deliberately: the lock is held by an open handle, not by the file,
    and it must not be deleted — a second process would create the file anew and take the lock on the
    new one, while the first still holds the old one. Hence two properties that must hold on every
    announcement.

    First: the file being there doesn't mean "taken". It's left behind by every past tab, and if
    announcing got stuck on it, the board would lock up after the very first closed tab.

    Second: it sits INSIDE the claims registry, and the registry gets read whole. Let a listing pick
    it up, and a ghost stream would show up in the neighbour list, and the next number would skip past it.
    """
    board = tmp_path / "board.jsonl"
    registry = board.parent / "streams"
    registry.mkdir(parents=True)
    lock = registry / ".claim.lock"
    lock.write_text("process 31337@machine, taken 2026-01-01T10:00:00", encoding="utf-8")

    tab = tmp_path / "after-a-crash"
    out = claim_bare(board, tab)
    assert "announced for this session" in out, f"a leftover lock file blocked announcing: {out!r}"
    assert "wasn't handed over" not in out, (
        f"the tab waited for a lock that no one is holding: {out!r}"
    )
    assert address_of(board, tab).endswith("/1"), (
        "the lock was mistaken for someone else's claim, and the stream number skipped ahead"
    )

    assert lock.exists(), (
        "the lock file was deleted — a second process would take the lock on a new one"
    )
    streams = run_tool(board, "-Mode", "Streams")
    assert "Stream claims: 1" in streams, (
        f"the lock file ended up in the claims listing: {streams!r}"
    )


@needs_pwsh
def test_a_number_taken_by_a_neighbour_is_given_up_after_the_claim_is_written(
    tmp_path: Path,
) -> None:
    """A shared number must not survive announcing silently.

    We set up exactly what a simultaneous start produces: a neighbour's claim appears in the registry
    AFTER a tab has already chosen its own number. Whoever announced later yields — the order is the
    same on both sides, or they'd trade numbers back and forth forever.
    """
    board = tmp_path / "board.jsonl"
    first = tmp_path / "first"
    second = tmp_path / "second"
    claim_bare(board, first)
    # Hide the neighbour's claim: this way a tab picks a number without seeing it yet — and takes the same one.
    hidden = claim_file_of(board, first)
    kept = hidden.read_text(encoding="utf-8")
    hidden.unlink()
    claim_bare(board, second)
    assert address_of(board, second).endswith("/1"), (
        "the check is set up wrong: the numbers didn't collide"
    )

    hidden.write_text(kept, encoding="utf-8")
    patch_claim(board, first, claimed_at="2026-01-01T10:00:00")
    out = claim_bare(board, second)

    assert address_of(board, second) == f"{today_wave()}/2", (
        f"the tab stayed on someone else's number — the finding will reach both: {out!r}"
    )
    assert "shifted to the next free one" in out, (
        f"not a word was said about the shift — neighbours will be told the old address: {out!r}"
    )


@needs_pwsh
def test_a_number_from_the_plan_is_never_moved_and_never_doubled(tmp_path: Path) -> None:
    """A number from the plan is the stream's name, findings are addressed by it: it can't be moved,
    and doubling it is worse still.

    This check used to pin down TODAY'S behaviour — the second tab got the same address, the warning
    was printed AFTER the write, and the address was led by two live claims. That was defect 1
    exactly: who gets a finding was decided by the directory listing's order. Now there is a refusal
    BEFORE the write in its place, with one explicit way out — the take-over key; the behaviour
    pinned down before is overturned deliberately.

    The number still can't be moved: it is named in the plan and findings are addressed by it — so
    the second tab doesn't "move on to the next free one", it gets refused, and a human settles the
    dispute.
    """
    board = tmp_path / "board.jsonl"
    first = tmp_path / "wave9-first"
    second = tmp_path / "wave9-second"
    second.mkdir()
    claim(board, first, "wave9", "3")
    denied = tool(board, "-Mode", "Claim", "-Wave", "wave9", "-Stream", "3", cwd=second)

    assert denied.returncode != 0, (
        f"the second tab got the same address — the address is led by two again: {denied.stdout!r}"
    )
    assert "Another worktree has an open claim on this same stream" not in denied.stdout, (
        f"the warning AFTER the write came back instead of a refusal BEFORE it: {denied.stdout!r}"
    )
    assert not list(registry_dir(board).glob("*wave9-second*")), (
        "the second tab's claim got written after all — the refusal doesn't come before the write"
    )
    assert address_of(board, first) == "wave9/3", (
        "a named number got shifted — the plan's address moved on its own"
    )
    # The way out of the refusal is one, explicit and named: a takeover does happen deliberately (the
    # first tab was closed without releasing), and a human settles that dispute, not the mechanism.
    taken = claim(board, second, "wave9", "3", "-TakeOver")
    assert address_of(board, second) == "wave9/3", (
        f"the take-over key didn't hand the address over: {taken!r}"
    )


@needs_pwsh
def test_claim_warns_about_a_number_that_cannot_be_addressed(tmp_path: Path) -> None:
    """A stream number given as a word makes the stream unaddressable — that has to be said right away.

    Address parsing requires a number on the right: `incidents/incidentchannel` doesn't parse at all,
    and no finding can be sent to such a stream the main way. A refusal isn't an option — the work is
    already under way; but staying silent means leaving the tab with an address that doesn't exist,
    and that gets discovered weeks later.
    """
    board = tmp_path / "board.jsonl"
    worded = claim(board, tmp_path / "incidents-channel", "incidents", "incidentchannel")
    assert "can't be used to address the stream" in worded, (
        f"a word-form number was accepted silently — the stream is left with no address: {worded!r}"
    )

    numbered = claim(board, tmp_path / "incidents-second", "incidents", "2")
    assert "can't be used to address the stream" not in numbered, (
        f"the warning fired on an ordinary stream number: {numbered!r}"
    )


@needs_pwsh
def test_a_finding_for_a_silent_stream_without_a_plan_goes_to_the_owner(tmp_path: Path) -> None:
    """The advice to duplicate a finding in a plan section applies only where a plan exists.

    The "stream is claimed, but the tab hasn't checked in for a while" branch used to bypass the
    shared check, even though the recipient's claim had already been found by that point. In a
    project with no waves it sent the reader to a plan section that doesn't exist — and after advice
    like that, the finding landed nowhere at all.
    """
    board = tmp_path / "board.jsonl"
    author = tmp_path / "author"
    silent = tmp_path / "silent-one"
    claim_bare(board, author)
    claim_bare(board, silent)
    long_ago = (datetime.now() - timedelta(days=2)).isoformat(timespec="seconds")
    patch_claim(board, silent, seen_at=long_ago)

    out = run_tool(
        board, "-Mode", "Add", "-To", f"{today_wave()}/2", "-Title", "fix the contract", cwd=author
    )
    assert "hasn't checked in for a while" in out, f"the report isn't about the silent tab: {out!r}"
    assert "Name the finding in your reply to the owner." in out, (
        f"with no wave plan the finding was sent to a plan section: {out!r}"
    )
    assert "Loose Ends" not in out, (
        "in a project with no waves the plan-section advice is still there"
    )

    # Second branch: a wave with a plan keeps the previous text, word for word.
    planned = tmp_path / "wave9-author"
    quiet = tmp_path / "wave9-quiet"
    claim(board, planned, "wave9", "1")
    claim(board, quiet, "wave9", "2")
    patch_claim(board, quiet, seen_at=long_ago)
    planned_out = run_tool(
        board, "-Mode", "Add", "-To", "wave9/2", "-Title", "fix the contract", cwd=planned
    )
    assert "Duplicate the finding as an item in the Wave Loose Ends." in planned_out, (
        f"a wave with a plan had its previous advice rewritten: {planned_out!r}"
    )


@needs_pwsh
def test_an_old_claim_outside_a_wave_is_told_that_it_has_no_plan(tmp_path: Path) -> None:
    """A claim from an earlier version carries no flag — it's judged by its wave's name.

    Such claims already sit in registries, and their wave is sometimes named by a word even though it
    has no wave plan behind it. The old rule "no flag means there's a plan" used to send them to write
    a line into a file section that doesn't exist — a dead end exactly where a tab is finishing its work.
    """
    board = tmp_path / "board.jsonl"
    outside = tmp_path / "outside-a-wave"
    claim(board, outside, "incidents", "1")
    strip_claim_field(board, outside, "wave_auto")

    done = release(board, outside)
    assert done.returncode == 0, done.stderr
    assert (
        "No wave plan — nowhere to write a stream line; the summary goes in your reply to the owner."
        in said(done.stdout)
    ), f"a claim with no flag and no plan was advised to use a plan section: {done.stdout!r}"

    # Second branch: the same old-format claim, but with a PLAN's wave, keeps the same texts.
    planned = tmp_path / "wave9-old"
    claim(board, planned, "wave9", "1")
    strip_claim_field(board, planned, "wave_auto")
    kept = release(board, planned)
    assert kept.returncode == 0, kept.stderr
    assert (
        'The line for your stream in the wave plan\'s "Stream status" section is written and '
        "committed BEFORE release." in said(kept.stdout)
    ), f"an old-format claim with a plan's wave lost its previous release line: {kept.stdout!r}"


@needs_pwsh
def test_a_wave_with_mixed_claims_is_judged_by_its_first_claim(
    tmp_path: Path, wave_repo: Path
) -> None:
    """Whoever announced first founds the wave — its claim decides whether the wave has a plan.

    The old rule "if even one claim is self-substituted" made a whole planned wave plan-less the
    moment a single tab announced into it without naming a wave: the plan-section texts vanished for
    all its streams at once. The answer must be the same for every tab and must not change from run to run.
    """
    board = tmp_path / "board.jsonl"
    invented = tmp_path / "self-started"
    named = tmp_path / "explicitly-named"
    claim_bare(board, invented)
    claim(board, named, today_wave(), "2")
    board.write_text(
        board_line(
            id="lost0003", at=now_minus(3), to=f"{today_wave()}/9", title="no one to receive it"
        )
        + "\n",
        encoding="utf-8",
    )

    # The tab that made up the wave itself announced first — the wave has no plan.
    patch_claim(board, invented, claimed_at="2026-01-01T10:00:00")
    patch_claim(board, named, claimed_at="2026-01-02T10:00:00")
    first = context_text(run_deliver(board, wave_repo, "Start", "s-mixed-invented"))
    assert "There is no wave plan — name the finding in your reply to the owner." in said(first), (
        f"a wave founded with no plan was treated as a planned wave: {first!r}"
    )

    # Only the announcement times were swapped — the answer must flip right along with them.
    patch_claim(board, invented, claimed_at="2026-01-02T10:00:00")
    patch_claim(board, named, claimed_at="2026-01-01T10:00:00")
    second = context_text(run_deliver(board, wave_repo, "Start", "s-mixed-named"))
    assert "Wave Loose Ends" in second, (
        f"a wave founded by a named claim was declared plan-less because of a neighbouring claim: {second!r}"
    )


# ─────────────────────────────────────────────────────────────────────────────────────────────
# A session's key is the ROOT of its worktree, not whatever folder it happened to be started in.


def subfolder_of(tab: Path) -> Path:
    """A subfolder of a worktree — a session is very often started from exactly such a place."""
    deep = tab / "docs" / "deep"
    deep.mkdir(parents=True, exist_ok=True)
    return deep


@needs_pwsh
@needs_git
def test_a_claim_and_its_release_meet_whatever_subfolder_the_tab_started_in(tmp_path: Path) -> None:
    """Claimed from the tree root, released from a subfolder — it is one and the same claim.

    A session's key used to be the current folder, and these two commands then diverged by key:
    release didn't find its own claim and answered "nothing to release" WITH A SUCCESS CODE. The
    session closed, and the neighbours went on addressing findings to a stream they believed alive —
    the most expensive loss this mechanism has, because the sender is told it succeeded.

    The reverse is checked too: a claim filed from a subfolder must also land in the ROOT's claim,
    or the registry would gain a second file on the same tree and the stream would double outside.
    """
    real_worktrees(tmp_path, {"tab": "tab-branch"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    deep = subfolder_of(tab)

    claim(board, tab, "wave9", "3", "-StreamName", "Session key")
    given = release(board, deep)

    assert given.returncode == 0, f"release from a subfolder fell over: {given.stderr!r}"
    assert "Stream wave9/3 released." in given.stdout, (
        f"release from a subfolder didn't find the claim filed from the root: {given.stdout!r}"
    )
    records = read_registry(registry_dir(board))
    assert len(records) == 1, (
        f"claim files started on one tree: {len(records)} — from outside the stream is doubled"
    )
    assert records[0].released, "the claim stayed open even though release reported success"
    assert records[0].worktree == folder_key(tab), (
        f"the claim records not the tree root but {records[0].worktree}: under that key neither "
        "release nor the neighbours will find it"
    )

    # The reverse: claiming from a subfolder and releasing from the root. A different number — the
    # previous one is taken in this wave already, and a taken number can't be issued twice.
    claim(board, deep, "wave9", "7", "-StreamName", "Reverse")
    back = release(board, tab)
    assert back.returncode == 0, f"release from the root fell over: {back.stderr!r}"
    assert "Stream wave9/7 released." in back.stdout, (
        f"release from the root didn't find the claim filed from a subfolder: {back.stdout!r}"
    )
    assert len(read_registry(registry_dir(board))) == 1, (
        "a claim filed from a subfolder started a second claim on the same tree"
    )


@needs_pwsh
@needs_git
def test_a_tab_started_in_a_subfolder_is_seen_alive_by_its_neighbours(tmp_path: Path) -> None:
    """A session works from a subfolder — the neighbours still see it as alive.

    The liveness beacon is written by the delivery hook, and it is looked for along the paths git
    names. Were the writer to address the current folder, the two would part whenever work runs
    from a subfolder: a live session looks abandoned, and a finding goes into "Wave Loose Ends"
    past the very human sitting at the screen.
    """
    real_worktrees(tmp_path, {"tab": "alpha", "neighbour": "beta"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    deep = subfolder_of(tab)

    assert run_deliver(board, deep, "Prompt", "s-subfolder").strip() == "", (
        "the delivery hook spoke up where there is nothing to show"
    )
    assert (tab / BEACON).exists(), (
        "the beacon didn't land in the tree root — worktree parsing looks for it exactly there"
    )
    assert not (deep / BEACON).exists(), "the beacon stayed in the subfolder, where no one reads it"

    seen = run_tool(
        board,
        "-Mode",
        "Add",
        "-To",
        "alpha",
        "-Title",
        "to a live neighbour",
        cwd=tmp_path / "neighbour",
        known=True,
    )
    assert "checked in recently" in seen, (
        f"the neighbour thinks a session working from a subfolder is abandoned: {seen!r}"
    )


@needs_pwsh
@needs_git
def test_a_claim_filed_by_the_older_version_from_a_subfolder_is_still_released(
    tmp_path: Path,
) -> None:
    """A claim filed by the older version from a subfolder is found by release's second route.

    A claim's file name is derived from the path, so such claims are keyed by the subfolder, while
    today's key is the tree root. By file name one's own claim isn't found, and without a second
    route the change would orphan exactly the streams it is made for.

    The file name here is deliberately not the canonical one: release must search by the worktree
    folder recorded IN the claim, not by the file name. This is reading, not a move — the record is
    edited in place, and not a single file is created or deleted.
    """
    real_worktrees(tmp_path, {"tab": "orphan-branch"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    deep = subfolder_of(tab)
    orphan = put_claim(
        registry_dir(board),
        "older-version-claim",
        **open_claim(str(deep), wave="wave9", stream="4"),
    )

    given = release(board, deep)

    assert given.returncode == 0, f"release fell over: {given.stderr!r}"
    assert "Stream wave9/4 released." in given.stdout, (
        f"release didn't find the older version's claim and orphaned the stream: {given.stdout!r}"
    )
    fields = read_claim_json(orphan)
    assert fields is not None and fields.get("state") == "released", (
        f"release wrote into the wrong file — the older version's claim stayed open: {fields!r}"
    )
    assert len(read_registry(registry_dir(board))) == 1, (
        "release started a new claim file instead of writing into the one it found"
    )


@needs_pwsh
def test_when_git_cannot_name_the_tree_root_claim_and_release_refuse_aloud(tmp_path: Path) -> None:
    """git doesn't answer — claim and release refuse aloud, the delivery hook works on.

    A silent fallback to the current folder would change the session's IDENTITY, and the blow would
    land in the worst place: release would stop finding its own claim and would exit with success.
    For a tolerant reader the same fallback is harmless — a miss there costs one invisible line,
    not a stream.

    The scene: the repository marker is in place, but git can say nothing about it. That is exactly
    the fork where a fallback is dangerous; where there is no repository at all there is no tree
    either — the current folder is then the session's only identity, and there is nothing for the
    keys to diverge from.
    """
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    tab.mkdir()
    (tab / ".git").write_text("gitdir: Q:/no-such-path/.git", encoding="utf-8")

    denied = tool(board, "-Mode", "Claim", "-Wave", "wave9", "-Stream", "5", cwd=tab)
    assert denied.returncode != 0, (
        f"the claim went through with an unknown session key: {denied.stdout!r}"
    )
    assert "couldn't work out the worktree root" in denied.stderr, (
        f"the refusal didn't name a reason: {denied.stderr!r}"
    )
    assert not list(registry_dir(board).glob("*.json")), (
        "the claim landed after all — under a key by which nobody will find it later"
    )

    refused = release(board, tab)
    assert refused.returncode != 0, f"release reported success blindly: {refused.stdout!r}"
    assert "couldn't work out the worktree root" in refused.stderr, (
        f"release didn't name the reason for its refusal: {refused.stderr!r}"
    )

    assert run_deliver(board, tab, "Prompt", "s-silent-git").strip() == "", (
        "the delivery hook spoke up where there is nothing to show"
    )
    assert (tab / BEACON).exists(), (
        "the delivery hook fell silent because of git — it is told to work off the current folder, "
        "and to do it quietly"
    )


@needs_pwsh
@needs_git
def test_release_closes_the_claim_of_the_very_folder_it_was_run_from(tmp_path: Path) -> None:
    """Stand in exactly a record's folder — THAT record is released, not the tree root's one.

    The reviewer's scene in full. Two records in the registry: a live one filed from the tree root,
    and a ghost whose worktree folder is a subfolder of that same tree (that is how the older
    version's claims lie). Display prints the folder FROM THE RECORD and advises "release the spare
    one by standing in exactly its folder" — and the human does just that.

    While release first resolved the folder up to the tree ROOT, that single printed way out was
    not merely unworkable but harmful: from the ghost's folder the LIVE record got closed, the
    ghost stayed open and went on holding the address, and the human was told it had succeeded.
    Reproduced on a live scene.

    The reverse (a session in a subfolder, its own record at the root) must meanwhile keep working
    as before — it is checked separately, in the same place where a claim from the root meets a
    release from a subfolder.
    """
    real_worktrees(tmp_path, {"tab": "tab-branch"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    deep = subfolder_of(tab)

    claim(board, tab, "wave9", "3", "-StreamName", "Live stream")
    live = claim_of(board, tab, only_open=True)
    live_before = live.file.read_bytes()
    ghost = put_claim(
        registry_dir(board),
        "ghost-from-subfolder",
        **open_claim(str(deep), wave="wave9", stream="4", name="Ghost", seen_at=now_minus(3)),
    )

    given = release(board, deep)

    assert given.returncode == 0, f"release from the ghost's folder fell over: {given.stderr!r}"
    assert "Stream wave9/4 released." in given.stdout, (
        "release closed the wrong record: the human stood in the ghost's folder, yet the root's "
        f"stream was released — the ghost went on holding the address: {given.stdout!r}"
    )
    assert (read_claim_json(ghost) or {}).get("state") == "released", (
        f"the ghost stayed open: {read_claim_json(ghost)!r}"
    )
    assert live.file.read_bytes() == live_before, (
        "the root's live record changed — it was released instead of the ghost, and the session "
        "will never learn of it"
    )

    # ‼️ Release must name WHAT it closed: the address, the name and the worktree folder. While only
    # the address was printed, a swapped record was not visible to the human at all.
    assert "Ghost" in given.stdout, (
        f"release didn't name the closed claim — a swapped record isn't visible: {given.stdout!r}"
    )
    assert folder_key(deep) in folder_key(given.stdout), (
        f"release didn't name the worktree folder of the claim it closed: {given.stdout!r}"
    )


# ─────────────────────────────────────────────────────────────────────────────────────────────
# "Not visible" is not "not there". The probe answering "is there a repository here at all" knows
# THREE answers, and the third ("couldn't tell") is a refusal in strict mode, not a quiet fallback.

MARKER_STAND = """param([string]$Lib, [string]$StartDir, [string]$Marker)
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
. $Lib
if ($StartDir) {
    (Get-RepoMarkerState -StartDir $StartDir).Kind
    exit 0
}
# We substitute the probe's answer. The scene "the drive dropped out from under a running process"
# can't be built on a live machine: a process can't have its current folder taken away, and it
# can't be started in one that doesn't exist. The probe itself is checked by the neighbouring test,
# on a genuinely dead path; what is checked here is the FORK that rests on its answer.
function Get-RepoMarkerState {
    param([string]$StartDir)
    return [pscustomobject]@{ Kind = $Marker; Reason = 'substituted by the check' }
}
try { "strict: $(Get-TreeRoot -Strict)" } catch { "strict refused: $($_.Exception.Message)" }
"tolerant: $(Get-TreeRoot)"
"""


def dead_folder_path() -> Path:
    """A folder on a drive this machine does NOT have — an unreachable path all the way through.

    The letter is picked the same way as for the dead board: a hard-wired one may turn out to be
    live, and the scene would silently change its meaning.
    """
    return dead_board_path().parent / "tab"


def marker_stand(tmp_path: Path) -> Path:
    """A stand that dot-sources the library: there is no other way to reach the probe itself."""
    stand = tmp_path / "marker-stand.ps1"
    stand.write_text(MARKER_STAND, encoding="utf-8")
    return stand


def ask_marker(stand: Path, start: Path) -> str:
    assert pwsh
    done = subprocess.run(
        [
            pwsh,
            "-NoProfile",
            "-File",
            str(stand),
            "-Lib",
            str(COORDINATION_DIR / "lib" / "wave-board-lib.ps1"),
            "-StartDir",
            str(start),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def ask_tree_root(stand: Path, cwd: Path, marker: str) -> str:
    """What the strict and tolerant readers of the session key answer to a substituted probe."""
    assert pwsh
    done = subprocess.run(
        [
            pwsh,
            "-NoProfile",
            "-File",
            str(stand),
            "-Lib",
            str(COORDINATION_DIR / "lib" / "wave-board-lib.ps1"),
            "-Marker",
            marker,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(cwd),
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


@needs_pwsh
@needs_git
def test_the_repo_marker_tells_apart_no_repo_from_cannot_tell(tmp_path: Path) -> None:
    """Three answers instead of two: marker found, marker definitely absent, couldn't tell.

    There used to be two answers, and an unreachable path (a dropped drive, a vanished network
    share) was passed off as "there is no repository here". The difference between them is
    load-bearing: "no" lets a session work by the current folder, because there is no tree and
    nothing for the keys to diverge from, while "not visible" grants no such licence — a tree may
    be there, and a silent fallback would change the session's IDENTITY.
    """
    real_worktrees(tmp_path, {"tab": "tab-branch"})
    stand = marker_stand(tmp_path)
    plain = tmp_path / "no-repo"
    plain.mkdir()

    assert ask_marker(stand, plain) == "none", "a folder outside a repository wasn't called 'no'"
    assert ask_marker(stand, tmp_path / "tab") == "found", (
        "the repository marker wasn't found inside a worktree"
    )
    assert ask_marker(stand, dead_folder_path()) == "unknown", (
        "an unreachable path was passed off as 'there is no repository here' — and that is a "
        "licence for a session to change its own identity silently"
    )


@needs_pwsh
def test_an_unreadable_marker_refuses_aloud_to_the_strict_and_stays_silent_for_the_rest(
    tmp_path: Path,
) -> None:
    """A "couldn't tell" answer refuses aloud where a stream's fate hangs on the key.

    Claim and release read a session's key strictly: their silent fallback to the current folder
    hits the most expensive place — release stops finding its own claim and exits with SUCCESS. For
    the hook and display the same fallback is harmless, a miss there costs one invisible line, and
    refusing them is not allowed.

    The answer "there is no repository here at all" must meanwhile stay quiet for both: there is no
    tree, so there is nothing for the keys to diverge from — otherwise the toolkit would stop
    working everywhere a plain folder stands in place of a repository.
    """
    stand = marker_stand(tmp_path)
    plain = tmp_path / "no-repo"
    plain.mkdir()

    unknown = ask_tree_root(stand, plain, "unknown")
    assert "strict refused" in unknown, (
        f"on 'couldn't tell' the strict reader changed the session's identity silently: {unknown!r}"
    )
    assert (
        "not seeing something is not the same" in unknown and "substituted by the check" in unknown
    ), (
        "the refusal named neither the substance nor the reason — the human has nothing to go and "
        f"sort it out with: {unknown!r}"
    )
    assert "tolerant: " in unknown, (
        f"the tolerant reader refused too — the delivery hook is required to be mute: {unknown!r}"
    )

    none = ask_tree_root(stand, plain, "none")
    assert "strict refused" not in none and "strict: " in none, (
        f"where there is no repository at all the strict reader refused for nothing: {none!r}"
    )


@needs_pwsh
@needs_git
def test_a_worktree_written_in_another_case_is_still_the_same_folder(tmp_path: Path) -> None:
    """The worktree folder recorded in a claim is compared with the session key WITHOUT case.

    ‼️ Honestly: against the code from before this change the check is GREEN — the shell compares
    strings case-insensitively by itself, and all five comparisons silently inherited that. It is
    added not as proof of a fix but as a guard for a property that stopped resting on the shell's
    default: normalizing the worktree folder is now ONE for the whole toolkit and folds case
    EXPLICITLY, because the same key is used by ordering (which compares strings byte by byte) and
    by sets, where the shell's convention doesn't hold.

    Let the session key part from the recorded folder by so much as the case of the drive letter,
    and the session would count its own claim as a rival, lose its memory of former branch names,
    and fail to recognize itself in the display.
    """
    real_worktrees(tmp_path, {"tab": "tab-branch"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"

    claim(board, tab, "wave9", "3", "-StreamName", "Letter case")

    def spell_loudly() -> None:
        """Rewrites the claim's worktree folder in another case — as another source might have."""
        record = claim_of(board, tab, only_open=True)
        record.fields["worktree"] = str(record.fields["worktree"]).upper()
        write_claim(record)

    spell_loudly()
    again = claim(board, tab, "wave9", "3", "-StreamName", "Letter case")
    assert "has an open claim on this same stream" not in again, (
        f"the session counted its own claim as a rival: {again!r}"
    )
    assert len(read_registry(registry_dir(board))) == 1, (
        "the claim started a second one — the recorded folder wasn't recognized as its own"
    )

    spell_loudly()
    listed = run_tool(board, "-Mode", "Streams", cwd=tab)
    assert "this is you" in listed, f"the session didn't see itself in the display: {listed!r}"

    spell_loudly()
    given = release(board, tab)
    assert "Stream wave9/3 released." in given.stdout, (
        f"release didn't find its own claim because of case: {given.stdout!r} / {given.stderr!r}"
    )


# ─────────────────────────────────────────────────────────────────────────────────────────────
# Visibility: the worktree folder in the display, the "this is you" mark, a full ordering of lines,
# a loud line about a doubled address. Without it both of the coming refusals ("folder taken",
# "address taken") are unworkable: they name SOMEONE ELSE'S worktree folder to the human, and today
# there is nowhere for them to see it.


def shown_streams(text: str) -> list[str]:
    """The stream lines of the display — in the order they were printed.

    A stream line starts with two spaces; the note under a loud line starts with three, and it
    doesn't belong to the ordering.
    """
    return [
        line for line in text.splitlines() if line.startswith("  ") and not line.startswith("   ")
    ]


def stream_line_of(text: str, folder: Path) -> str:
    """The display line belonging to EXACTLY this worktree folder.

    Picking it out by the path occurring anywhere won't do: a superseded record names on the same
    line the folder the address WENT TO — and a neighbour's line would be found along with one's
    own. So we check exactly the folder the line calls its own.
    """
    wanted = folder_key(folder)
    found = [
        line
        for line in shown_streams(text)
        if (named := re.search(r", folder ([^,)]+)", line)) and folder_key(named.group(1)) == wanted
    ]
    assert len(found) == 1, f"display lines for folder {folder}: {len(found)}, not one: {text!r}"
    return found[0]


def shown_folders(text: str) -> list[str]:
    """The worktree folders named by the stream lines — in the same order."""
    found: list[str] = []
    for line in shown_streams(text):
        folder = re.search(r", folder ([^,)]+)", line)
        if folder:
            found.append(folder_key(folder.group(1)))
    return found


@needs_pwsh
def test_show_keeps_one_order_on_the_same_registry(
    tmp_path: Path, registry_invariants: RegistryWatch
) -> None:
    """Two runs of the display on one registry give ONE order of lines, and that order is full.

    Display used to sort only by wave and stream number. Two records on one address don't happen in
    a sound registry — but the change ships onto a dirty one, where such pairs already lie as a
    legacy of the "a takeover doubles the address" defect. On them the sort key ran out, and the
    order was decided by the directory listing: a human couldn't compare two runs by eye, while
    decisions about such a pair are made by accepting a finding.

    The scene is built so that the directory listing ARGUES with the right order: the later claim's
    file is named earlier alphabetically than the earlier claim's. Had they agreed, the check would
    have gone green silently on an unsorted display too.
    """
    registry_invariants.waive(
        "two open records on one address are assembled deliberately: this is the legacy of the "
        "defect for whose sake the ordering is being made full"
    )
    board = tmp_path / "board.jsonl"
    folder = registry_dir(board)
    late = tmp_path / "late"
    early = tmp_path / "early"
    put_claim(
        folder,
        "aa-late",
        **open_claim(str(late), wave="wave9", stream="3", claimed_at="2026-09-02T18:00:00"),
    )
    put_claim(
        folder,
        "zz-early",
        **open_claim(str(early), wave="wave9", stream="3", claimed_at="2026-09-01T09:00:00"),
    )
    put_claim(
        folder,
        "mm-other-number",
        **open_claim(str(tmp_path / "other"), wave="wave9", stream="1"),
    )

    first = run_tool(board, "-Mode", "Streams")
    second = run_tool(board, "-Mode", "Streams")

    assert shown_streams(first) == shown_streams(second), (
        "two runs of the display on one registry gave a different order of lines — they can't be "
        "compared by eye"
    )
    assert shown_folders(first) == [
        folder_key(tmp_path / "other"),
        folder_key(early),
        folder_key(late),
    ], (
        "the display doesn't go by the full key (wave, number, time of claim, path): the order of "
        f"two records on one address is decided by the directory listing — {shown_streams(first)!r}"
    )


@needs_pwsh
@needs_git
def test_show_prints_the_worktree_and_marks_your_own(tmp_path: Path) -> None:
    """A stream line names the worktree folder and marks your own record.

    Both refusals name someone else's folder to the human. While the display printed only the
    address, the name and the branch, there was nowhere to find that folder — that is, the refusal
    was unworkable: a human could neither recognize themselves in it nor see whether it is alive.
    """
    real_worktrees(tmp_path, {"tab": "alpha"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    gone = tmp_path / "vanished"
    claim(board, tab, "wave9", "3", "-StreamName", "Visibility")
    put_claim(registry_dir(board), "theirs", **open_claim(str(gone), wave="wave9", stream="8"))

    listed = run_tool(board, "-Mode", "Streams", cwd=tab)

    mine = [line for line in shown_streams(listed) if line.startswith("  wave9/3")]
    theirs = [line for line in shown_streams(listed) if line.startswith("  wave9/8")]
    assert len(mine) == 1 and len(theirs) == 1, f"the display didn't name both streams: {listed!r}"
    assert folder_key(tab) in folder_key(mine[0]), (
        f"your own line didn't name the worktree folder — the refusal is unworkable: {mine[0]!r}"
    )
    assert "this is you" in mine[0], (
        f"your own record isn't marked — a human won't tell it from someone else's: {mine[0]!r}"
    )
    assert folder_key(gone) in folder_key(theirs[0]), (
        f"someone else's line didn't name the worktree folder: {theirs[0]!r}"
    )
    assert "this is you" not in theirs[0], f"someone else's record is marked yours: {theirs[0]!r}"
    assert "folder is gone" in theirs[0], (
        f"the record's folder isn't on disk, and the evidence for it isn't printed: {theirs[0]!r}"
    )
    assert "folder is gone" not in mine[0], f"a live folder was declared vanished: {mine[0]!r}"


@needs_pwsh
def test_show_shouts_about_a_doubled_address(
    tmp_path: Path, registry_invariants: RegistryWatch
) -> None:
    """A doubled address is said aloud on a line of its own, with both worktree folders.

    Two similar-looking lines in a list a human will scroll straight past; decisions about such a
    pair, meanwhile, are made by accepting a finding, and made by the order of a directory listing.
    So the doubling is spoken of loudly and with evidence: both folders are named, and there is
    somewhere to go and sort it out.
    """
    registry_invariants.waive(
        "a doubled address is assembled deliberately — we check that the display shouts about it "
        "rather than staying quiet"
    )
    board = tmp_path / "board.jsonl"
    folder = registry_dir(board)
    first = tmp_path / "first"
    second = tmp_path / "second"
    put_claim(folder, "one", **open_claim(str(first), wave="wave9", stream="3"))
    put_claim(folder, "another", **open_claim(str(second), wave="wave9", stream="3"))

    listed = run_tool(board, "-Mode", "Streams")

    loud = [line for line in listed.splitlines() if line.startswith("‼️")]
    assert len(loud) == 1, f"the display didn't say the doubled address aloud: {listed!r}"
    assert "wave9/3" in loud[0], f"the loud line didn't name the doubled address: {loud[0]!r}"
    assert folder_key(first) in folder_key(loud[0]) and folder_key(second) in folder_key(loud[0]), (
        f"the loud line didn't name both worktree folders — nowhere to go and look: {loud[0]!r}"
    )

    # ‼️ And the main thing: the loud line must not vanish on an EMPTY filter by task. It was counted
    # before the filter even earlier, but printed after it — that is, it disappeared in exactly the
    # most dangerous answer. "No one has taken the task" reads as licence to take that piece up,
    # while at that very moment two records are running it at once, and who gets a finding is
    # decided by the order of the directory listing.
    empty = run_tool(board, "-Mode", "Streams", "-Task", "42")
    assert "isn't claimed by any stream" in empty, (
        f"the scene is built wrong — the filter by task found something: {empty!r}"
    )
    still_loud = [line for line in empty.splitlines() if line.startswith("‼️")]
    assert len(still_loud) == 1 and "wave9/3" in still_loud[0], (
        "the answer 'no one has taken the task' says nothing at all about the doubled address — "
        f"and that is exactly a licence to take up a piece that two are running: {empty!r}"
    )

    # And the other side: on a sound registry the display is quiet, not shouting for nothing.
    calm = tmp_path / "calm" / "board.jsonl"
    put_claim(registry_dir(calm), "one", **open_claim(str(first), wave="wave9", stream="3"))
    quiet = [
        line for line in run_tool(calm, "-Mode", "Streams").splitlines() if line.startswith("‼️")
    ]
    assert not quiet, "the display shouts about doubling where one record falls on the address"


@needs_pwsh
@needs_git
def test_a_claim_filed_by_the_older_version_from_a_subfolder_still_gets_its_mail(
    tmp_path: Path,
) -> None:
    """An older version's claim from a subfolder is found not only by release but by the hook too.

    A session's key is now the worktree root, while such claims lie under a subfolder's key.
    Release looks for them by a second route (the worktree folder recorded in the claim), whereas
    the delivery hook read only the canonical key — and out came the worst of all possible things:
    accepting a finding takes it with a cheerful "a session is running that stream, it will get
    there on its own", and it never reaches the session. The hook takes the stream address FROM its
    own claim: without it, it doesn't know what the stream is called.

    ‼️ The expectation about the file staying unchanged is INVERTED here deliberately. The check used
    to pin down that the hook doesn't touch a claim found by the second route by a single byte —
    and along with that it pinned down its eternal silence: the liveness mark and the list of
    touched files were set by the hook only under the canonical key, and such a claim's key is a
    different one. A day later it landed in the owner's summary of what is stuck, and the
    neighbours stopped counting the session alive — that is, a finding would go into "Wave Loose
    Ends" past the very human sitting at the screen.

    It is safe for exactly this reason: the second route searches by an EXACT match of the worktree
    folder, which means the record it finds belongs to this very session and the file gains no
    second writer. The general ban on writing into SOMEONE ELSE'S claim file stands, and it is
    checked here as well that the hook still doesn't CREATE files: the file name stays the same,
    and no second one shows up in the registry.
    """
    real_worktrees(tmp_path, {"tab": "orphan-branch"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    deep = subfolder_of(tab)
    orphan = put_claim(
        registry_dir(board),
        "older-version-claim",
        **open_claim(str(deep), wave="wave9", stream="4", seen_at=now_minus(3)),
    )
    before = read_claim_json(orphan) or {}

    add(board, "wave9/4", "a finding for the address", cwd=tmp_path)
    brought = run_deliver(board, deep, "Start", "s-orphan-from-subfolder")

    assert "a finding for the address" in brought, (
        "a finding taken with the report 'it will get there on its own' never reached the session: "
        f"the delivery hook didn't find the older version's claim — {brought!r}"
    )
    records = read_registry(registry_dir(board))
    assert len(records) == 1, (
        "the delivery hook started a second file in the registry — creating files stays forbidden "
        "to it after the change too"
    )
    assert records[0].file == orphan, (
        f"the hook moved the claim into another file ({records[0].file.name}) — it is only allowed "
        "to write into the one it found"
    )
    after = read_claim_json(orphan) or {}
    assert str(after.get("seen_at", "")) > str(before.get("seen_at", "")), (
        "the liveness mark wasn't updated: the older version's claim gets its mail but from outside "
        f"looks silent — in a day it goes to the summary of what's stuck ({before=}, {after=})"
    )
    assert after.get("state") == "open" and after.get("wave") == "wave9", (
        f"the hook rewrote the claim instead of marking it: {after!r}"
    )


# ─────────────────────────────────────────────────────────────────────────────────────────────
# The folder rule: one worktree folder holds no more than ONE unclosed claim.
#
# There is physically one claim per folder — its name is derived from the path. So announcing another
# stream from a taken folder does not "argue", it ERASES the previous entry silently, with a success
# code: the previous stream's tasks look untaken, no one addresses findings to it, and its own release
# at the end closes someone else's entry. That is how stream 9 of wave 5 vanished without a trace in a
# neighbouring project on 31.08.2026.
#
# Hence the place of the refusal — BEFORE writing. A warning AFTER is pointless here: there is nothing
# left to erase.


def tool_source() -> str:
    """The tool's own text — the ABSENCE of a switch is checked against it, not just behaviour."""
    return TOOL.read_text(encoding="utf-8")


def tool_switches() -> set[str]:
    """The tool's switches, as declared in its own parameter block."""
    source = tool_source()
    start = source.index("\nparam(")
    return set(re.findall(r"\[switch\]\$(\w+)", source[start : source.index("\n)", start)]))


def claim_block() -> str:
    """The text of the announcing block — from its own heading to the release heading."""
    source = tool_source()
    start = source.index("\n    'Claim' {")
    return source[start : source.index("\n    'Release' {", start)]


def folder_taken_refusal(
    board: Path, tab: Path, *, address: str, name: str, tasks: str, branch: str, state: str
) -> list[str]:
    """The folder rule's refusal WHOLE — in the very lines the decision promises.

    Checked WHOLE, and not by the address occurring in it: half the refusal's work is three ways out
    with the values already filled in. Had we checked the address alone, the refusal could have stayed
    a dead end (the session is told "you may not" and not told what to do), and the check would not
    have noticed.
    """
    kept = claim_of(board, tab, only_open=True)
    wave = str(kept.fields.get("wave", ""))
    stream = str(kept.fields.get("stream", ""))
    stamp = datetime.fromisoformat(str(kept.fields["claimed_at"])).strftime("%Y-%m-%d %H:%M")
    return [
        f'this worktree folder already holds a different stream: {wave}/{stream} "{name}", '
        f"tasks {tasks} — {state}, branch {branch}, claimed {stamp}.",
        f"There is ONE claim per folder: announcing stream {address} would erase it silently — the "
        "previous stream's tasks would look untaken, no one would address findings to it, and its "
        "release at the end would close someone else's entry.",
        "The previous stream is finished — release it right here: pwsh scripts/wave-board.ps1 "
        "-Mode Release",
        "This is that same stream and you're announcing it again — name its address: pwsh "
        f"scripts/wave-board.ps1 -Mode Claim -Wave {wave} -Stream {stream}",
        "The work is new — set up a separate worktree and announce from there.",
    ]


@needs_pwsh
@needs_git
def test_another_address_from_a_taken_folder_is_refused_before_a_single_byte_is_written(
    tmp_path: Path,
) -> None:
    """Another stream from a taken folder — refused, and the previous claim intact BYTE FOR BYTE.

    Byte for byte, because "the stream was not lost" and "the file was rewritten with the same fields"
    look alike from outside and cost differently: a rewritten claim loses the moment it was claimed
    (that is, its seniority in the dispute over the number) and the memory of former branch names, the
    ones findings still travel to the stream by.

    The refusal has to be actionable: it names the previous stream whole (address, name, tasks, state,
    branch and the moment it was claimed) and prints THREE ways out as ready-made lines. Otherwise the
    session hits a non-zero code on its very first action, decides the tool is broken and goes off to
    work with no claim — and a session invisible from outside is worse than any of the defects the
    rule fixes.
    """
    real_worktrees(tmp_path, {"tab": "taken-folder-branch"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    claim(board, tab, "wave9", "8", "-StreamName", "Occupier", "-Tasks", "10-13")
    kept = claim_of(board, tab, only_open=True)
    before = kept.file.read_bytes()
    expected = folder_taken_refusal(
        board,
        tab,
        address="wave9/3",
        name="Occupier",
        tasks="10-13",
        branch="taken-folder-branch",
        state="live",
    )

    denied = tool(board, "-Mode", "Claim", "-Wave", "wave9", "-Stream", "3", cwd=tab)

    assert denied.returncode != 0, (
        f"announcing another stream from a taken folder went through: {denied.stdout!r}"
    )
    assert kept.file.read_bytes() == before, (
        "the previous claim's file was touched — and with it went the stream's seniority and the "
        "memory of the branch names findings still travel to it by"
    )
    said_lines = said(denied.stderr)
    for line in expected:
        assert line in said_lines, (
            f"a line of the refusal was reworded or lost: {line!r} — {denied.stderr!r}"
        )
    records = read_registry(registry_dir(board))
    assert len(records) == 1, f"a second entry appeared in the registry: {names_of(records)}"
    assert records[0].address == "wave9/8" and not records[0].released, (
        f"the previous stream vanished from the registry or closed itself: {records[0].fields!r}"
    )


@needs_pwsh
@needs_git
def test_a_different_wave_with_the_same_stream_number_is_refused_before_a_single_byte_is_written(
    tmp_path: Path,
) -> None:
    """The same stream NUMBER but from a DIFFERENT wave — also refused, previous claim intact byte for byte.

    The neighbouring check above takes the edge "same wave, different number". This one is its mirror:
    the number is the very same, the wave is different. A stream's address is the pair (wave, number)
    WHOLE, and either of the two halves can fail to match on its own. Were the rule to check the number
    alone, forgetting the wave, it would decide that announcing wave B with wave A's number is that
    same stream announcing again, and it would erase A's claim silently: the same defect of 31.08.2026
    (see the neighbouring check), only from the other side of the pair.
    """
    real_worktrees(tmp_path, {"tab": "taken-folder-other-wave-branch"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    claim(board, tab, "wave9", "8", "-StreamName", "Occupier", "-Tasks", "10-13")
    kept = claim_of(board, tab, only_open=True)
    before = kept.file.read_bytes()
    expected = folder_taken_refusal(
        board,
        tab,
        address="wave10/8",
        name="Occupier",
        tasks="10-13",
        branch="taken-folder-other-wave-branch",
        state="live",
    )

    denied = tool(board, "-Mode", "Claim", "-Wave", "wave10", "-Stream", "8", cwd=tab)

    assert denied.returncode != 0, (
        f"announcing a different wave with the same stream number from a taken folder went through: {denied.stdout!r}"
    )
    assert kept.file.read_bytes() == before, (
        "the previous claim's file was touched — and with it went the stream's seniority and the "
        "memory of the branch names findings still travel to it by"
    )
    said_lines = said(denied.stderr)
    for line in expected:
        assert line in said_lines, (
            f"a line of the refusal was reworded or lost: {line!r} — {denied.stderr!r}"
        )
    records = read_registry(registry_dir(board))
    assert len(records) == 1, f"a second entry appeared in the registry: {names_of(records)}"
    assert records[0].address == "wave9/8" and not records[0].released, (
        f"the previous stream vanished from the registry or closed itself: {records[0].fields!r}"
    )


@needs_pwsh
@needs_git
def test_the_same_claim_goes_through_once_the_previous_stream_is_released(tmp_path: Path) -> None:
    """Release the previous stream, and the same announcement goes through. That is the first way out.

    Without this half the folder rule would be a dead end: the refusal advises releasing the previous
    stream right here, and if the announcement still does not go through after the release, the advice
    is a lie. A released claim counts as no obstacle: the session that ran that stream is gone, and
    the next stream in the same folder is the normal course of work.
    """
    real_worktrees(tmp_path, {"tab": "round-trip-branch"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    claim(board, tab, "wave9", "8", "-StreamName", "Previous", "-Tasks", "10-13")
    assert (
        tool(board, "-Mode", "Claim", "-Wave", "wave9", "-Stream", "3", cwd=tab).returncode != 0
    ), "the check is built wrong: announcing another stream from a taken folder did not refuse"

    assert release(board, tab).returncode == 0, "releasing the previous stream did not go through"
    passed = claim(board, tab, "wave9", "3", "-StreamName", "Next")

    assert "Stream wave9/3 announced for this session" in passed, (
        f"after the release the announcement still failed — the way out of the refusal lies: {passed!r}"
    )
    assert claim_of(board, tab, only_open=True).address == "wave9/3", (
        "the new stream did not take the place of the released one"
    )


@needs_pwsh
@needs_git
def test_no_key_at_all_lets_a_claim_overwrite_the_stream_that_holds_the_folder(
    tmp_path: Path,
) -> None:
    """There is NO force-overwrite switch in the tool AT ALL — and none must ever appear.

    A neighbouring copy has such a switch, and it is overloaded with a second, harmless meaning
    (releasing with a non-empty inbox) that the tool itself recommends — hence the habit of hitting it
    without looking. And destructive it is without any need: releasing the previous stream happens in
    that very same folder, loses nothing and gives the same outcome. So the whole class is cut out,
    not the one case.

    It is exactly the ABSENCE that is checked, in four ways at once: the tool has exactly four known
    switches (a new bypass would have to be declared as a fifth), the announcing block does not
    mention a force switch (a second meaning cannot be fitted to it unnoticed), the folder rule's
    refusal prints no switch at all — otherwise the session would take the single printed way out —
    and the address MOVE switch does not bypass the folder rule either.

    ‼️ That last one is the real protection today. The move switch is the only switch added to
    announcing after the class of bypasses was cut out, and the temptation to fit it with a second
    meaning ("erase whatever was lying here while you are at it") is exactly the one that made a
    neighbour's stream vanish silently. A move takes the ADDRESS away from another folder and writes
    not one byte into the other file; it does not touch YOUR OWN folder's claim and does not cancel
    the folder rule.
    """
    real_worktrees(tmp_path, {"tab": "no-bypass-branch"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    claim(board, tab, "wave9", "8", "-StreamName", "Holds the folder", "-Tasks", "10-13")
    kept = claim_of(board, tab, only_open=True)
    before = kept.file.read_bytes()

    forced = tool(board, "-Mode", "Claim", "-Wave", "wave9", "-Stream", "3", "-Force", cwd=tab)

    assert forced.returncode != 0, (
        f"the release-with-a-non-empty-inbox switch worked as a bypass of the folder rule: {forced.stdout!r}"
    )
    assert kept.file.read_bytes() == before, (
        "the previous stream's claim was overwritten by a switch"
    )
    assert tool_switches() == {"AllowUnknownStream", "ForAll", "Force", "TakeOver"}, (
        f"a new switch appeared in the tool: {sorted(tool_switches())} — if it is a bypass of the "
        "folder rule, streams will start vanishing silently again"
    )
    assert "$Force" not in claim_block(), (
        "the announcing block mentions the force switch again — a second meaning turns it into a "
        "switch people hit without looking"
    )
    offered = [line for line in said(forced.stderr) if "-Force" in line]
    assert not offered, (
        f"the refusal offers a switch instead of three harmless ways out: {offered!r}"
    )

    taken = tool(board, "-Mode", "Claim", "-Wave", "wave9", "-Stream", "3", "-TakeOver", cwd=tab)

    assert taken.returncode != 0, (
        f"the move switch worked as a bypass of the folder rule: {taken.stdout!r}"
    )
    assert "this worktree folder already holds a different stream" in taken.stderr, (
        f"the wrong guard refused — the folder rule was bypassed: {taken.stderr!r}"
    )
    assert kept.file.read_bytes() == before, "the previous claim was overwritten by the move switch"


@needs_pwsh
@needs_git
def test_the_registry_lock_is_free_the_moment_the_folder_rule_refuses(tmp_path: Path) -> None:
    """After a refusal the registry lock is let go: a neighbouring session announces at once, no wait.

    The refusal comes from under the lock taken for picking a number. Were the tool to leave without
    letting it go, every neighbouring session would pay half a minute of waiting for someone else's
    refusal on its very first action — and after the wait it would announce WITHOUT the lock, that is,
    on a number that could collide with a neighbour's.
    """
    real_worktrees(tmp_path, {"tab": "refusal-branch", "neighbour": "neighbour-branch"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    mate = tmp_path / "neighbour"
    claim(board, tab, "wave9", "8", "-StreamName", "Occupier", "-Tasks", "10-13")
    denied = tool(board, "-Mode", "Claim", "-Wave", "wave9", "-Stream", "3", cwd=tab)
    assert denied.returncode != 0, "the check is built wrong: there was no refusal"

    started = time.monotonic()
    neighbour = tool(board, "-Mode", "Claim", "-Wave", "wave9", "-Stream", "4", cwd=mate)
    elapsed = time.monotonic() - started

    assert neighbour.returncode == 0, (
        f"the neighbouring session did not announce: {neighbour.stderr!r}"
    )
    assert "Waiting for the claim registry lock" not in neighbour.stdout, (
        f"the neighbour waited on a lock abandoned by the refusal: {neighbour.stdout!r}"
    )
    assert "The claim registry lock wasn't handed over" not in neighbour.stdout, (
        "the neighbour gave up waiting for the lock and picked a number without it — the very case "
        f"where two streams get one address: {neighbour.stdout!r}"
    )
    assert elapsed < 15, (
        f"the neighbour's announcement took {elapsed:.1f}s against a 30s lock wait limit — it looks "
        "as if the lock stayed held after the refusal"
    )


@needs_pwsh
@needs_git
def test_a_claim_from_a_subfolder_of_a_neighbours_tree_never_erases_their_stream(
    tmp_path: Path,
) -> None:
    """Announcing from a subfolder of SOMEONE ELSE'S tree does not erase the neighbour's claim.

    A session's key is now the worktree root, so announcing from any folder of a neighbour's tree
    lands on THE SAME key as the neighbour's claim and would overwrite it silently, with a success
    code. Before, such an announcement made a file of its own and harmed no one — that is, without the
    folder rule the change of key by itself creates the very defect it fixes.

    The case is not invented: all the project's worktrees lie in one folder, from any of them to any
    other is exactly one hop, and the rules plainly tell a session to go and look whose piece this is.
    """
    real_worktrees(tmp_path, {"neighbour": "neighbour-branch", "tab": "own-branch"})
    board = tmp_path / "board.jsonl"
    mate = tmp_path / "neighbour"
    claim(board, mate, "wave9", "5", "-StreamName", "Neighbour", "-Tasks", "20-22")
    kept = claim_of(board, mate, only_open=True)
    before = kept.file.read_bytes()

    denied = tool(board, "-Mode", "Claim", "-Wave", "wave9", "-Stream", "6", cwd=subfolder_of(mate))

    assert denied.returncode != 0, (
        f"announcing from someone else's subfolder went through — the neighbour's claim is erased: {denied.stdout!r}"
    )
    assert kept.file.read_bytes() == before, "the neighbour's claim was overwritten"
    assert 'wave9/5 "Neighbour", tasks 20-22' in denied.stderr, (
        f"the refusal did not name the stream that holds this folder: {denied.stderr!r}"
    )
    records = read_registry(registry_dir(board))
    assert len(records) == 1 and records[0].address == "wave9/5", (
        f"the registry changed although the announcement was refused: {names_of(records)}"
    )


@needs_pwsh
@needs_git
def test_a_claim_of_the_older_version_from_a_subfolder_is_written_back_in_place(
    tmp_path: Path,
) -> None:
    """An older version's claim from a subfolder plus an announcement on the same address give ONE entry.

    A claim's file name is derived from the path, and for such claims the key is the subfolder, while
    the canonical key today is the tree root. Without a second route the announcement made a SECOND
    open entry of the same stream alongside it: the tool printed the session a warning that it was
    arguing with itself, and wrote the second entry anyway, with a success code. Which of them a
    finding would then reach was decided by the directory listing — and that is the very defect the
    whole change was undertaken for.

    The second route is the one release and the delivery hook already use: an exact match on the
    worktree folder recorded in the claim. We write back into the FOUND file: not one file is created,
    deleted or renamed.
    """
    real_worktrees(tmp_path, {"tab": "orphan-branch"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    deep = subfolder_of(tab)
    orphan = put_claim(
        registry_dir(board),
        "older-version-claim",
        **open_claim(str(deep), wave="wave9", stream="4"),
    )

    out = claim(board, deep, "wave9", "4", "-StreamName", "The same stream")

    records = read_registry(registry_dir(board))
    assert len(records) == 1, (
        f"the announcement made a second entry of the same stream: {names_of(records)} — which of "
        "them a finding reaches is decided by the directory listing"
    )
    assert records[0].file == orphan, (
        f"the entry landed in a new file instead of the found one: {records[0].file.name}"
    )
    assert records[0].fields.get("name") == "The same stream", (
        f"the announcement never reached the found claim: {records[0].fields!r}"
    )
    assert "Another worktree has an open claim" not in out, (
        f"the session was told that it is arguing with itself: {out!r}"
    )


@needs_pwsh
@needs_git
def test_a_claim_of_the_older_version_from_a_subfolder_holds_the_folder_too(tmp_path: Path) -> None:
    """An older version's claim from a subfolder is your own, and the folder rule sees it.

    Otherwise the second route would itself become a hole: were the rule not to recognize such a claim
    as THIS folder's claim, an announcement on a different address would write the new stream straight
    into its file — that is, would erase the previous stream the same way, only more quietly.
    """
    real_worktrees(tmp_path, {"tab": "orphan-branch"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    deep = subfolder_of(tab)
    orphan = put_claim(
        registry_dir(board),
        "older-version-claim",
        **open_claim(str(deep), wave="wave9", stream="4"),
    )
    before = orphan.read_bytes()

    denied = tool(board, "-Mode", "Claim", "-Wave", "wave9", "-Stream", "9", cwd=deep)

    assert denied.returncode != 0, (
        f"another stream was written over an older version's claim: {denied.stdout!r}"
    )
    assert orphan.read_bytes() == before, "the older version's claim was overwritten"
    assert "wave9/4" in denied.stderr, (
        f"the refusal did not name the folder's holder: {denied.stderr!r}"
    )


# ─────────────────────────────────────────────────────────────────────────────────────────────
# The short re-announcement: a session announces again from ITS OWN folder, naming neither the wave
# nor the number.
#
# The wave-substitution ladder had no "your own previous claim" step, so the stream drifted off into
# the wave named by today's date and lost, along with the address, its name, its tasks, the plan path,
# the "is there a plan" flag and its seniority in the dispute over the number. Neighbours meanwhile
# went on addressing findings to the old address, and it was no longer in the registry. With the
# folder rule the case became VISIBLE (the announcement got refused), but no more correct: the session
# hit a refusal where it should simply carry on with its own stream.
#
# The entry is checked WHOLE, and not by a string occurring in it. Half of what was lost (the moment
# of the claim, the "is there a plan" flag, the plan path) is not visible from outside at all, and a
# piecewise check would miss exactly that half — and on the "is there a plan" flag hangs the whole
# "Wave Loose Ends or a reply to the owner" fork.


def claim_stamp(fields: dict[str, object]) -> str:
    """The moment a claim was made — in the very shape the tool prints it."""
    return datetime.fromisoformat(str(fields["claimed_at"])).strftime("%Y-%m-%d %H:%M")


def reclaimed_the_same_stream(before: dict[str, object], after: dict[str, object]) -> None:
    """After a short re-announcement the entry must match the previous one WHOLE.

    Except for the liveness mark: that is what says "the session is on the move", and it is supposed
    to be refreshed. Everything else — the address, the name, the tasks, the plan path, the "is there
    a plan" flag, the moment of the claim, the memory of branch names, the worktree folder, the state
    — belongs to the STREAM and not to the call, and a re-announcement does not touch it.
    """
    was = {key: value for key, value in before.items() if key != "seen_at"}
    now = {key: value for key, value in after.items() if key != "seen_at"}
    assert now == was, (
        "the short re-announcement changed the stream's entry — so the stream lost part of itself:\n"
        f"  was: {was}\n"
        f"  now: {now}"
    )


@needs_pwsh
def test_a_short_reclaim_continues_a_stream_of_a_named_wave(tmp_path: Path) -> None:
    """The wave was named in the first announcement — a short reclaim continues THAT SAME stream.

    The costliest of the three cases: in a wave that comes from a plan the stream numbers are declared
    IN THE PLAN, and a stream that has drifted into the wave named by today's date becomes invisible
    to neighbours under exactly the address the plan calls it by. Findings go off into the void, with
    a cheerful report back to the sender.
    """
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    claim(board, tab, "wave9", "3", "-StreamName", "Stream identity", "-Tasks", "10-13")
    before = dict(claim_of(board, tab, only_open=True).fields)
    assert before["wave_auto"] is False, (
        f'the check is built wrong: a named wave has the wrong "is there a plan" flag: {before!r}'
    )

    out = claim_bare(board, tab)

    reclaimed_the_same_stream(before, dict(claim_of(board, tab, only_open=True).fields))
    assert (
        "Wave not named — inherited from your previous entry. You're continuing stream wave9/3 "
        f'"Stream identity", claimed {claim_stamp(before)}.' in said(out)
    ), f"the fourth source of the wave is not named, or its line was reworded: {out!r}"
    assert (
        "The work is different — release the previous stream right here (-Mode Release) and announce again."
        in said(out)
    ), f"the way out of an inherited address is not named: {out!r}"
    assert "issued the next free one" not in out, (
        f"an inherited number was passed off as freshly issued — the session was lied to: {out!r}"
    )

    # The "is there a plan" flag is checked in earnest too: the whole release fork hangs on it.
    done = release(board, tab)
    assert done.returncode == 0, done.stderr
    assert (
        'The line for your stream in the wave plan\'s "Stream status" section is written and '
        "committed BEFORE release." in said(done.stdout)
    ), f"after the reclaim a stream of a planned wave was left with no plan: {done.stdout!r}"


@needs_pwsh
def test_a_short_reclaim_continues_a_stream_whose_wave_came_from_the_plan_name(
    tmp_path: Path,
) -> None:
    """The wave came from the plan's file name — a short reclaim keeps both it and the plan path.

    The plan path sits in the claim as a field of its own, and losing it is the quietest loss of all:
    from outside it is not visible at all, yet it is needed where the session is told which section of
    the plan to write its summary into.
    """
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    tab.mkdir()
    plan = tab / "2026-08-24-wave9.md"
    plan.write_text("# wave 9 plan\n", encoding="utf-8")
    claim_bare(board, tab, "-Plan", str(plan), "-StreamName", "From the plan name", "-Tasks", "1-4")
    before = dict(claim_of(board, tab, only_open=True).fields)
    assert before["plan"] == str(plan) and before["wave_auto"] is False, (
        f"the check is built wrong: the wave did not come from the plan's file name: {before!r}"
    )

    out = claim_bare(board, tab)

    reclaimed_the_same_stream(before, dict(claim_of(board, tab, only_open=True).fields))
    assert (
        "Wave not named — inherited from your previous entry. You're continuing stream wave9/1 "
        f'"From the plan name", claimed {claim_stamp(before)}.' in said(out)
    ), f"the fourth source of the wave is not named, or its line was reworded: {out!r}"

    done = release(board, tab)
    assert done.returncode == 0, done.stderr
    assert (
        'The line for your stream in the wave plan\'s "Stream status" section is written and '
        "committed BEFORE release." in said(done.stdout)
    ), f"after the reclaim the stream lost the plan taken from the file name: {done.stdout!r}"


@needs_pwsh
def test_a_short_reclaim_continues_a_stream_of_a_wave_the_tool_invented(tmp_path: Path) -> None:
    """The tool supplied the wave itself — a reclaim starts no second one and loses no seniority.

    Here the address did not change even before the fix (the tool gave this folder back its previous
    number), which is why the loss was the least noticeable of all: away went the name, the tasks and
    the MOMENT OF THE CLAIM — that is, the seniority in the dispute over the number. A session that
    announced itself again began yielding its number to neighbours who came into the wave LATER than
    it did.
    """
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    claim_bare(board, tab, "-StreamName", "No plan", "-Tasks", "5-7")
    before = dict(claim_of(board, tab, only_open=True).fields)
    assert before["wave_auto"] is True, (
        f"the check is built wrong: the wave was not supplied by the tool itself: {before!r}"
    )

    out = claim_bare(board, tab)

    reclaimed_the_same_stream(before, dict(claim_of(board, tab, only_open=True).fields))
    assert (
        "Wave not named — inherited from your previous entry. You're continuing stream "
        f'{today_wave()}/1 "No plan", claimed {claim_stamp(before)}.' in said(out)
    ), f"the fourth source of the wave is not named, or its line was reworded: {out!r}"

    done = release(board, tab)
    assert done.returncode == 0, done.stderr
    assert (
        "No wave plan — nowhere to write a stream line; the summary goes in your reply to the owner."
        in said(done.stdout)
    ), f"after the reclaim a planless stream acquired a plan: {done.stdout!r}"


@needs_pwsh
def test_a_short_reclaim_of_an_old_claim_does_not_invent_the_flag_it_never_had(
    tmp_path: Path,
) -> None:
    """An older version's claim has no "the wave was supplied itself" flag — and none may be invented.

    Every reader judges such a claim by the name of the wave: `waveN` is a plan's wave, a word or a
    date is a wave of its own. Let a reclaim invent a value for it, and a wave named by a WORD would
    suddenly become "supplied by the tool itself" — and a neighbour has every right to join such a
    wave and take in it a number the plan has already declared. Half the wave's findings would go
    astray, silently.

    So what is inherited is not a computed value but the field exactly as it lay — together with its
    absence.
    """
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    claim(board, tab, "sprint-alpha", "1", "-StreamName", "An older version's claim")
    strip_claim_field(board, tab, "wave_auto")
    before = dict(claim_of(board, tab, only_open=True).fields)
    assert "wave_auto" not in before, (
        "the check is built wrong: the flag was not removed from the claim"
    )

    claim_bare(board, tab)

    after = dict(claim_of(board, tab, only_open=True).fields)
    reclaimed_the_same_stream(before, after)
    assert "wave_auto" not in after, f"the reclaim invented a flag the claim never had: {after!r}"

    # A check in earnest: the neighbour's right to join this wave must not come into being.
    newcomer = claim_bare(board, tmp_path / "neighbour")
    assert "sprint-alpha" not in newcomer, (
        f"the neighbour joined a wave named by a word and took a number in it: {newcomer!r}"
    )


@needs_pwsh
@needs_git
def test_a_short_reclaim_keeps_the_names_the_stream_is_remembered_by(tmp_path: Path) -> None:
    """A short reclaim — and the memory of the stream's former branch names stayed with it.

    Name inheritance is tied to the ADDRESS, and a short announcement names no address. So these two
    changes hold each other up: were they to drift apart, a session announcing itself again would get
    a new address and lose with it the names findings still travel to it by. The loss is silent:
    accepting takes such a finding (the tree is in place) and promises the author delivery, and there
    is no delivery.

    The trees are real: the branch name is taken from git, and on stub folders there is none at all.
    """
    real_worktrees(tmp_path, {"tab": "alpha", "neighbour": "neighbour-branch"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    neighbour = tmp_path / "neighbour"
    claim(board, tab, "wave6", "1", "-StreamName", "The same stream")
    rename_branch(tab, "beta")

    claim_bare(board, tab)

    record = claim_of(board, tab, only_open=True)
    assert record.address == "wave6/1", (
        f"the short reclaim moved the stream onto a different address: {record.fields!r}"
    )
    assert record.fields["former_branches"] == ["alpha"], (
        f"the stream forgot the name it was known by before the branch was renamed: {record.fields!r}"
    )

    offered = tool(
        board,
        "-Mode",
        "Add",
        "-To",
        "alpha",
        "-Title",
        "by the branch's former name",
        cwd=neighbour,
        known=True,
    )
    assert offered.returncode == 0, (
        f"accepting did not recognize the stream by its branch's former name: {offered.stderr!r}"
    )

    brought = run_deliver(board, tab, "Start", "short-reclaim")
    assert "by the branch's former name" in brought, (
        f"the finding sent by the former name was not delivered — it will never arrive: {brought!r}"
    )


@needs_pwsh
@needs_git
def test_a_new_stream_over_a_released_one_does_not_inherit_its_names(tmp_path: Path) -> None:
    """A stream released, the next announced from the same folder — the released one's names stay behind.

    Before, former branch names were carried across on a match of the FOLDER alone. And folders get
    reused all the time: a stream is released, the next one is announced in the same folder — and the
    new one began answering to the released one's name and receiving the findings addressed to it. The
    author who sent a finding by the released stream's branch name read "noted" from a stream they had
    never named, while the stream itself never saw the finding at all.

    A branch name is a way of addressing a finding to a STREAM, so it is inherited by address (wave
    and number), and not by folder. That inheritance stayed as it was where the address matches is
    guarded by the neighbouring check about the short re-announcement.
    """
    real_worktrees(tmp_path, {"tab": "alpha", "neighbour": "neighbour-branch"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    neighbour = tmp_path / "neighbour"
    claim(board, tab, "wave6", "1")
    # The branch was renamed and re-announced on the same address — the stream now REMEMBERS the old name.
    rename_branch(tab, "beta")
    claim(board, tab, "wave6", "1")
    assert claim_of(board, tab, only_open=True).fields["former_branches"] == ["alpha"], (
        "the check is built wrong: the stream did not remember its branch's former name"
    )

    offered = tool(
        board,
        "-Mode",
        "Add",
        "-To",
        "alpha",
        "-Title",
        "to the released one by its former name",
        cwd=neighbour,
        known=True,
    )
    assert offered.returncode == 0, (
        f"the finding by the former name was not accepted: {offered.stderr!r}"
    )

    given = release(board, tab, "-Force")
    assert given.returncode == 0, (
        f"releasing the stream did not go through: {given.stdout!r} {given.stderr!r}"
    )

    claim(board, tab, "wave6", "2", "-StreamName", "Next")
    record = claim_of(board, tab, only_open=True)
    assert record.fields["former_branches"] == [], (
        f"the new stream took the released one's names for itself: {record.fields!r}"
    )

    # A positive check IN THE SAME environment: what is its own does reach the new stream. Without it
    # the silence of the check below would be indistinguishable from a dead delivery hook — and it
    # would go green whatever the code did.
    mine = tool(
        board,
        "-Mode",
        "Add",
        "-To",
        "wave6/2",
        "-Title",
        "to the new stream by address",
        cwd=neighbour,
        known=True,
    )
    assert mine.returncode == 0, f"the finding for the new stream was not accepted: {mine.stderr!r}"

    brought = run_deliver(board, tab, "Start", "folder-reuse")
    assert "to the new stream by address" in brought, (
        f"the delivery hook is silent entirely — the check below would be green at any code: {brought!r}"
    )
    assert "to the released one by its former name" not in brought, (
        f"the released stream's finding reached the one who merely sat down in its folder: {brought!r}"
    )


# ─────────────────────────────────────────────────────────────────────────────────────────────
# Stream identity: who exactly is being continued, and who has merely sat down in the same folder.
#
# The checks below close four findings of the independent review of this change. They have one
# thing in common: "the same stream" was recognized by signs that DON'T belong to the STREAM — by
# the folder, by a number that happened to match, by silence about the wave — and identity leaked
# now to the folder's new tenant, now to a released neighbour, and now was lost altogether.


@needs_pwsh
@needs_git
def test_a_stream_claimed_after_a_release_gets_a_free_number_and_none_of_the_names(
    tmp_path: Path,
) -> None:
    """A stream is honestly released, the next announces from the same folder — FREE number, no names.

    The memory of branch names passed to the folder's new tenant all by itself, without a single
    switch, and the root here runs deeper than inheritance: picking a number returned the number of
    THIS folder's OWN previous claim without looking at its state. A released one counted as its
    own too, so the next stream in the reused folder got the same address — and along with the
    address it inherited both the released one's memory of names and its post. And at release time
    the tool prints a promise that findings for a released stream will no longer be accepted.

    The decision speaks about this case plainly: the folder rule doesn't apply, the announcement is
    an ordinary one, the number is FREE, the memory of names is NOT inherited — it passes only
    between claims of one and the same address.

    The trees are real: a stream's names are taken from git, and on stub folders they never appear.
    """
    real_worktrees(tmp_path, {"tab": "alpha", "neighbour": "neighbour-branch"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    neighbour = tmp_path / "neighbour"
    claim(board, tab, "wave6", "1", "-StreamName", "Releasing")
    # The branch was renamed and the same address announced again — the stream now REMEMBERS the
    # former name.
    rename_branch(tab, "beta")
    claim(board, tab, "wave6", "1")
    assert claim_of(board, tab, only_open=True).fields["former_branches"] == ["alpha"], (
        "the check is built wrong: the stream didn't remember the former name of its branch"
    )
    offered = tool(
        board,
        "-Mode",
        "Add",
        "-To",
        "alpha",
        "-Title",
        "for the released one by its old name",
        cwd=neighbour,
        known=True,
    )
    assert offered.returncode == 0, f"a finding by the old name wasn't accepted: {offered.stderr!r}"
    assert release(board, tab, "-Force").returncode == 0, "releasing the stream failed"

    claim_bare(board, tab, "-Wave", "wave6", "-StreamName", "Next")

    record = claim_of(board, tab, only_open=True)
    assert record.address == "wave6/2", (
        f"the next stream of the same folder got the released one's number: {record.fields!r} — "
        "neighbours will go on sending findings to that address that it never awaited"
    )
    assert record.fields["former_branches"] == [], (
        f"the new stream took the released one's names for itself: {record.fields!r}"
    )

    # A positive check IN THE VERY SAME setup: what belongs to the new stream does reach it. Without
    # it, the silence of the check below would be indistinguishable from a dead delivery hook.
    mine = tool(
        board,
        "-Mode",
        "Add",
        "-To",
        record.address,
        "-Title",
        "for the new stream by address",
        cwd=neighbour,
        known=True,
    )
    assert mine.returncode == 0, f"the finding for the new stream wasn't accepted: {mine.stderr!r}"

    brought = run_deliver(board, tab, "Start", "after-the-release")
    assert "for the new stream by address" in brought, (
        f"the delivery hook says nothing at all — the check below would be green on any code: {brought!r}"
    )
    assert "for the released one by its old name" not in brought, (
        f"a released stream's finding reached whoever merely sat down in its folder: {brought!r}"
    )


@needs_pwsh
def test_a_reclaim_that_names_only_the_wave_keeps_the_rest_of_the_stream(tmp_path: Path) -> None:
    """The wave was named, the number wasn't — the stream continues WHOLE, not by halves.

    The entire inheritance step hung on the condition "the wave wasn't named". Yet a tab is fully
    entitled to announce itself afresh, naming its own wave in words (or passing a plan path) and
    not naming a number: the address didn't change from that — the number was still picked as its
    own. But the name, the tasks and the plan path were erased, the claim time was reset, and on
    top of that the tool printed an untruth, as if the number had been issued as the next free one.

    Continuing a stream is never partial: unnamed fields are taken from one's own unclosed claim of
    the SAME ADDRESS, wherever the wave itself came from. The whole record is checked — half of
    what is lost (the claim time, the plan path) is not visible from the outside at all.
    """
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    tab.mkdir()
    plan = tab / "2026-08-24-wave9.md"
    plan.write_text("# wave 9 plan\n", encoding="utf-8")
    claim(
        board,
        tab,
        "wave9",
        "3",
        "-StreamName",
        "Stream identity",
        "-Tasks",
        "10-13",
        "-Plan",
        str(plan),
    )
    before = dict(claim_of(board, tab, only_open=True).fields)

    out = claim_bare(board, tab, "-Wave", "wave9")

    reclaimed_the_same_stream(before, dict(claim_of(board, tab, only_open=True).fields))
    assert (
        f'You\'re continuing stream wave9/3 "Stream identity", claimed {claim_stamp(before)}.'
        in said(out)
    ), f"the tab wasn't told it is continuing its own stream, or the line was rewritten: {out!r}"
    assert (
        "The work is different — release the previous stream right here (-Mode Release) and "
        "announce again." in said(out)
    ), f"the way out of the inherited address isn't named: {out!r}"
    assert "issued the next free one" not in out, (
        f"an inherited number was passed off as freshly issued — the tab was told an untruth about "
        f"its own address: {out!r}"
    )


@needs_pwsh
def test_a_reclaim_that_names_only_the_wave_keeps_its_seniority(
    tmp_path: Path, registry_invariants: RegistryWatch
) -> None:
    """And seniority survives with it: the yield ring won't hand the address to a later neighbour.

    Of everything lost in a partial re-announcement, the claim time is the most dangerous: it, and
    it alone, measures seniority in a dispute over a number. Reset it, and the tab yields its
    address to anyone who announced themselves between its two announcements — that is, it moves
    silently to a number its neighbours know nothing about, while at its former address findings
    are accepted by somebody else.
    """
    registry_invariants.waive(
        'the invariant "one leading record per address": a rival for the same number is built by '
        "hand here, and what is being checked is precisely that the tab does NOT give the address "
        "up. The address rule deliberately doesn't part this pair: the number here is INHERITED "
        "from the tab's own previous record, that is, it stays issued, and the address rule doesn't "
        "cover an issued number — there the number may be moved, and the dispute is settled by the "
        "yield ring"
    )
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    claim(board, tab, "wave9", "3", "-StreamName", "Senior", "-Tasks", "10-13")
    # The stream has been running since yesterday. Otherwise there is nothing to check: a claim made
    # a second ago stays the senior one even with the time reset — the reset shifts it by that very
    # second.
    patch_claim(
        board,
        tab,
        claimed_at=(datetime.now() - timedelta(days=1)).isoformat(timespec="seconds"),
    )
    put_claim(
        registry_dir(board),
        "neighbour-who-came-later",
        **open_claim(
            str(tmp_path / "neighbour"),
            wave="wave9",
            stream="3",
            claimed_at=(datetime.now() - timedelta(hours=1)).isoformat(timespec="seconds"),
        ),
    )

    out = claim_bare(board, tab, "-Wave", "wave9")

    assert claim_of(board, tab, only_open=True).address == "wave9/3", (
        "the tab gave its address up to a neighbour that announced itself LATER than it did — so "
        f"the re-announcement reset the claim time, and seniority along with it: {out!r}"
    )
    assert "shifted to the next free one" not in out, (
        f"the stream was moved off its own address while its seniority was alive: {out!r}"
    )


@needs_pwsh
@needs_git
def test_a_claim_never_writes_over_the_live_record_of_a_dirty_folder(tmp_path: Path) -> None:
    """A released and an open record in one folder — an announcement mustn't overwrite the LIVE one.

    There were two choices of "this folder's previous claim", and they diverged: the folder rule
    took the FIRST record in the registry listing (a released one doesn't count, so no refusal was
    raised), while the file write went to the one found under the canonical key — that is, to the
    live one. Announcing another stream went through with a success code and erased a working one:
    exactly the incident this whole change was started for, only coming in from the other side.

    Such a folder is not invented: an announcement writes an older version's claim from a subfolder
    in place, so its file stays lying under the old name next to the new one.
    """
    real_worktrees(tmp_path, {"tab": "dirty-folder-branch"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    claim(board, tab, "wave9", "8", "-StreamName", "Live one", "-Tasks", "10-13")
    live = claim_of(board, tab, only_open=True)
    before = live.file.read_bytes()
    # A released record of THE SAME folder under its own file name. Its number is lower — so it
    # comes first in the registry listing, and the former choice "the first in order" fell to it.
    put_claim(
        registry_dir(board),
        "released-of-the-older-version",
        **open_claim(
            str(tab),
            wave="wave9",
            stream="1",
            state="released",
            claimed_at=str(live.fields["claimed_at"]),
            released_at=str(live.fields["claimed_at"]),
        ),
    )
    expected = folder_taken_refusal(
        board,
        tab,
        address="wave9/3",
        name="Live one",
        tasks="10-13",
        branch="dirty-folder-branch",
        state="live",
    )

    denied = tool(board, "-Mode", "Claim", "-Wave", "wave9", "-Stream", "3", cwd=tab)

    assert denied.returncode != 0, (
        f"announcing another stream went through over the folder's live record: {denied.stdout!r}"
    )
    assert live.file.read_bytes() == before, (
        "the live stream was overwritten silently — the folder rule looked at the released record "
        "while the write went over the working one"
    )
    said_lines = said(denied.stderr)
    for line in expected:
        assert line in said_lines, (
            f"the refusal named the wrong stream or the line was rewritten: {line!r} — "
            f"{denied.stderr!r}"
        )
    records = read_registry(registry_dir(board))
    assert len(records) == 2, (
        f"the registry changed though the announcement was refused: {names_of(records)}"
    )


@needs_pwsh
def test_the_continued_stream_is_named_by_the_address_it_really_had(tmp_path: Path) -> None:
    """The "you're continuing stream …" line names the address the stream HAD, not the one just issued.

    The line is printed after the yield ring. A senior neighbour holds the number, the tab is
    shifted to the next free one — and the tab was told it is continuing a stream at an address it
    never had, and "claimed yesterday" on top of that. On the next line the tool honestly speaks
    about the shift, but the first line is believed before the second one is read, and it is the
    address from that first line the tab passes on to its neighbours.
    """
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab"
    claim_bare(board, tab, "-StreamName", "Shifted", "-Tasks", "5-7")
    mine = claim_of(board, tab, only_open=True)
    before = dict(mine.fields)
    earlier = datetime.fromisoformat(str(mine.fields["claimed_at"])) - timedelta(hours=1)
    put_claim(
        registry_dir(board),
        "senior-neighbour",
        **open_claim(
            str(tmp_path / "neighbour"),
            wave=today_wave(),
            stream="1",
            wave_auto=True,
            claimed_at=earlier.isoformat(timespec="seconds"),
        ),
    )

    out = claim_bare(board, tab)

    assert claim_of(board, tab, only_open=True).address == f"{today_wave()}/2", (
        f"the check is built wrong: the yield ring didn't shift the stream — {out!r}"
    )
    assert (
        "Wave not named — inherited from your previous entry. You're continuing stream "
        f'{today_wave()}/1 "Shifted", claimed {claim_stamp(before)} — the number was yielded to a '
        "neighbour, the new address is named below." in said(out)
    ), f"the line about continuing the stream names a foreign address or was rewritten: {out!r}"
    assert f"You're continuing stream {today_wave()}/2" not in out, (
        f"the tab was told it continues an address its stream never had: {out!r}"
    )
    assert (
        f"‼️ A neighbouring session announced number {today_wave()}/1 at the very same moment — "
        f"your stream was shifted to the next free one: {today_wave()}/2." in said(out)
    ), f"the tab wasn't told about the shift itself: {out!r}"


# ─────────────────────────────────────────────────────────────────────────────────────────────
# DEFECT 1: a move doubles the address.
#
# A tab announced itself from a shared folder, set up a worktree and announced itself from there
# under the same address — the registry ended up with two open records of one address, and who got
# a finding was decided by the directory listing order. It is cured by two changes at once, and the
# order between them is strict:
#   • the address rule — a refusal BEFORE the write, with the clues and one explicit take-over key;
#   • one single sign of "the record is closed" — otherwise the losing tab goes on receiving the
#     new owner's post and silencing it for them.
#
# ‼️ A move is written as a field IN ONE'S OWN claim, not by editing someone else's file: another
# folder's claim has a second writer (that folder's delivery hook), which rewrites it whole on every
# turn and takes no lock. This same thing buys compatibility with an older copy of the toolkit in
# two dozen live trees.
# ─────────────────────────────────────────────────────────────────────────────────────────────


def address_taken_refusal(
    board: Path, rival: Path, *, address: str, state: str, disk: str, distinct: str
) -> list[str]:
    """The address rule's refusal in full — in the very lines the decision promises.

    It is checked IN FULL, not by the address occurring in it: half the refusal's work is the clues
    (the other folder, its state, whether it is on disk) and three ways out with the values already
    substituted. The order of the ways out is part of the promise too: the HARMLESS one first, the
    destructive one last, because a tab uses the first thing printed.
    """
    fields = claim_of(board, rival, only_open=False).fields
    stamp = datetime.fromisoformat(str(fields["seen_at"])).strftime("%Y-%m-%d %H:%M")
    where = str(fields["worktree"])
    wave, stream = address.split("/")
    return [
        f"address {address} is already run by an unclosed claim of a DIFFERENT worktree folder: "
        f"{where} — {state}, checked in {stamp}, {disk}.",
        "There is ONE leading entry per address: announce as a second one, and which of you got a "
        "finding would be decided by the directory listing order — half of what is addressed would "
        "vanish with a cheerful report of success.",
        "A different split of the same wave — announce under your own number: pwsh "
        f"scripts/wave-board.ps1 -Mode Claim -Wave {wave} -Stream {distinct}",
        f"That stream is finished — release it, standing in exactly its folder {where}: "
        "pwsh scripts/wave-board.ps1 -Mode Release",
        "This is your stream and you moved here (or are picking up an abandoned session) — take "
        f"the address for yourself, folder {where} will lose it: pwsh scripts/wave-board.ps1 "
        f"-Mode Claim -Wave {wave} -Stream {stream} -TakeOver",
    ]


@needs_pwsh
def test_a_move_with_a_named_address_is_refused_before_a_single_byte_is_written(
    tmp_path: Path,
) -> None:
    """A move without the take-over key — refused BEFORE the write, the old claim untouched byte for byte.

    This is the main form of defect 1: a tab announced itself from a shared folder, set up a
    worktree and announces itself from there under the same, explicitly named address. Today that
    left two open records of one address in the registry — the refusal is placed where the doubling
    hasn't happened yet.
    """
    board = tmp_path / "board.jsonl"
    common = tmp_path / "common"
    tree = tmp_path / "tree"
    tree.mkdir()
    claim(board, common, "wave9", "3", "-StreamName", "Move", "-Tasks", "10-13")
    kept = claim_of(board, common, only_open=True)
    before = kept.file.read_bytes()

    denied = tool(board, "-Mode", "Claim", "-Wave", "wave9", "-Stream", "3", cwd=tree)

    assert denied.returncode != 0, (
        f"the move went through silently — the address is run by two: {denied.stdout!r}"
    )
    assert kept.file.read_bytes() == before, (
        "the old claim's file was touched — and \"not a byte into someone else's file\" is what the "
        "whole compatibility with an older copy of the toolkit in live worktrees rests on"
    )
    records = read_registry(registry_dir(board))
    assert len(records) == 1, f"a second record appeared in the registry: {names_of(records)}"
    expected = address_taken_refusal(
        board, common, address="wave9/3", state="live", disk="folder still there", distinct="3k"
    )
    said_lines = said(denied.stderr)
    for line in expected:
        assert line in said_lines, (
            f"a line of the refusal was rewritten or went missing: {line!r} — {denied.stderr!r}"
        )
    # ‼️ The order of the ways out: the harmless one FIRST, the destructive one LAST. A tab uses the
    # first thing printed, and had we swapped them round, the refusal itself would be nudging people
    # into taking someone else's address away.
    order = [said_lines.index(line) for line in expected[2:]]
    assert order == sorted(order), (
        f"the ways out printed in the wrong order — the destructive one isn't last: {said_lines!r}"
    )


@needs_pwsh
def test_the_refusal_names_a_folder_that_is_gone_and_frees_the_registry_lock(
    tmp_path: Path,
) -> None:
    """Picking up an abandoned tab: the clue says plainly "the folder is no longer on disk".

    A pick-up and a move end the same way, so the mechanism is one. The only difference is how loud
    the clues are — and that is enough for a human to decide in a second.

    The second half: after the refusal the registry lock is released. Were the tool to leave without
    releasing it, every neighbouring tab would pay half a minute of waiting on its own first action
    for someone else's refusal.
    """
    board = tmp_path / "board.jsonl"
    gone = tmp_path / "vanished"
    tree = tmp_path / "tree"
    tree.mkdir()
    put_claim(
        registry_dir(board),
        "abandoned",
        **open_claim(str(gone), wave="wave9", stream="3", seen_at=now_minus(3)),
    )

    denied = tool(board, "-Mode", "Claim", "-Wave", "wave9", "-Stream", "3", cwd=tree)

    assert denied.returncode != 0, f"an abandoned tab's address taken silently: {denied.stdout!r}"
    expected = address_taken_refusal(
        board,
        gone,
        address="wave9/3",
        state="silent",
        disk="folder is no longer on disk",
        distinct="3k",
    )
    said_lines = said(denied.stderr)
    for line in expected:
        assert line in said_lines, (
            f"the clue about the vanished folder was rewritten or went missing: {line!r} — "
            f"{denied.stderr!r}"
        )

    started = time.monotonic()
    neighbour = claim(board, tmp_path / "neighbour", "wave9", "8")
    assert time.monotonic() - started < 20, (
        "a neighbouring tab waited on a lock left over from someone else's refusal"
    )
    assert "The claim registry lock wasn't handed over" not in neighbour, (
        f"the lock wasn't freed after the refusal — the neighbour got by without it: {neighbour!r}"
    )


@needs_pwsh
@needs_git
def test_the_take_over_key_moves_the_address_the_inbox_and_the_branch_names(
    tmp_path: Path,
) -> None:
    """The take-over key: one leading record per address, inbox and branch names move to the new folder.

    The inbox is work, not bookkeeping: moving the address without moving the inbox would be the
    same loss, only from the other side. The branch names too: a finding ALREADY SENT under the
    stream's former name must reach the folder the stream moved to.
    """
    real_worktrees(tmp_path, {"common": "branch-before-the-move", "tree": "branch-after-the-move"})
    board = tmp_path / "board.jsonl"
    common = tmp_path / "common"
    tree = tmp_path / "tree"
    claim(board, common, "wave9", "3", "-StreamName", "Move", "-Tasks", "10-13")
    mark = add(board, "wave9/3", "a finding for the address")
    by_branch = add(board, "branch-before-the-move", "a finding by the former branch name")
    lost = str(claim_of(board, common, only_open=False).fields["worktree"])

    moved = claim(board, tree, "wave9", "3", "-StreamName", "Move", "-TakeOver")

    assert address_of(board, tree) == "wave9/3", "the address didn't move"
    assert f"Address wave9/3 taken from folder {lost}" in moved, (
        f"the move of the address wasn't said out loud: {moved!r}"
    )
    # A loud warning: the rival checked in just now, so it looks like it is working.
    assert (
        "‼️ That session checked in just now — it looks like it is working. The address was taken "
        "from a working neighbour: make sure this is your move and not a dispute between two live "
        "sessions." in said(moved)
    ), f"the address was taken from a working neighbour silently: {moved!r}"

    won = str(claim_of(board, tree, only_open=True).fields["worktree"])
    listed = run_tool(board, "-Mode", "Streams")
    ghost = [line for line in shown_streams(listed) if folder_key(lost) in folder_key(line)]
    assert len(ghost) == 1 and f"handed on to {won}" in ghost[0], (
        f"the old record isn't shown as handed on, nor is it named where the address went: {listed!r}"
    )
    assert not [line for line in listed.splitlines() if line.startswith("‼️")], (
        f"the display shouts about doubling where the address moved by an explicit key: {listed!r}"
    )

    arrived = bullets(run_deliver(board, tree, "Start", "new"))
    assert any(mark in line for line in arrived), (
        f"the finding from the moved address didn't reach the new folder: {arrived!r}"
    )
    assert any(by_branch in line for line in arrived), (
        f"the former stream's branch name doesn't answer to the new claim: {arrived!r}"
    )


@needs_pwsh
@needs_git
def test_the_losing_tab_is_disarmed_the_moment_its_address_moves(tmp_path: Path) -> None:
    """The losing tab is disarmed entirely — that is the single sign "the record is closed".

    Exactly this was missing from the original design: silencing lived only in the parsed registry,
    while delivery, release, closing a finding and both liveness marks read the state straight out
    of THEIR OWN file. So the loser would go on receiving the new owner's post and silencing it for
    them — the same trouble that was being cured at the neighbour's, only mirrored.
    """
    real_worktrees(tmp_path, {"common": "loser-branch", "tree": "winner-branch"})
    board = tmp_path / "board.jsonl"
    common = tmp_path / "common"
    tree = tmp_path / "tree"
    claim(board, common, "wave9", "3", "-StreamName", "Move")
    claim(board, tree, "wave9", "3", "-StreamName", "Move", "-TakeOver")
    mark = add(board, "wave9/3", "the new owner's finding")
    loser = claim_of(board, common, only_open=False)
    before = loser.file.read_bytes()
    # We name the folder EXACTLY as the claim recorded it: the tool prints it out of the record
    # rather than assembling it from the system path, and a whole-line check doesn't forgive that.
    won = str(claim_of(board, tree, only_open=True).fields["worktree"])

    # 1. The delivery hook brings it no findings and doesn't refresh its liveness mark.
    #
    # ‼️ The assertion is narrowed deliberately: it used to demand FULL silence from the hook, and
    # that cemented the very flaw because of which the losing side went quiet. Now the hook must
    # bring it no FINDINGS — and must say why it no longer brings them.
    walked = run_deliver(board, common, "Start", "loser")
    assert not bullets(walked), (
        f"the losing tab receives the post of the address's new owner: {bullets(walked)!r}"
    )
    assert mark not in context_text(walked), (
        f"the new owner's finding reached the losing tab: {context_text(walked)!r}"
    )
    assert f"‼️ Your stream wave9/3 was taken over into {won}" in context_text(walked), (
        f"the tab was disarmed silently — it wasn't told why the hook went quiet: {walked!r}"
    )
    assert loser.file.read_bytes() == before, (
        "the hook refreshed the liveness mark of a handed-on record — any new session in the old "
        "folder would resurrect a ghost on its very first turn"
    )

    # 2. Its release says "handed on", not "already released".
    given = release(board, common)
    assert given.returncode == 0, given.stderr
    assert said(given.stdout) == [
        f"Stream wave9/3 handed on to {won} — there is nothing to release here: that session runs "
        "the address.",
        "This session is no longer addressable: findings for the address arrive there, and they "
        "can't be closed from here.",
        "This is your stream and it was moved by mistake — take the address back: "
        "pwsh scripts/wave-board.ps1 -Mode Claim -Wave wave9 -Stream 3 -TakeOver",
    ], f"the release answer was rewritten or passes a move off as a release: {given.stdout!r}"
    assert loser.file.read_bytes() == before, "release closed a handed-on record as its own"

    # 3. Its attempt to close the new owner's finding is refused.
    closing = tool(board, "-Mode", "Done", "-Id", mark, cwd=common)
    assert closing.returncode != 0, (
        f"the loser silenced the new owner's finding — closing a name-based address is SHARED, and "
        f"they would have seen it neither in delivery nor on the board: {closing.stdout!r}"
    )
    assert "is addressed to stream" in closing.stderr, (
        f"the wrong guard refused: {closing.stderr!r}"
    )
    assert any(mark in line for line in bullets(run_deliver(board, tree, "Start", "owner"))), (
        "the new owner's finding was silenced by someone else's hand"
    )


@needs_pwsh
def test_the_succession_survives_a_short_reclaim_of_the_new_owner(tmp_path: Path) -> None:
    """The succession field is inherited by a short re-announcement — the ghost doesn't rise again.

    Otherwise the new owner's very first re-announcement would erase the mark, and the silenced
    record would come back leading, together with its address and its post.
    """
    board = tmp_path / "board.jsonl"
    common = tmp_path / "common"
    tree = tmp_path / "tree"
    claim(board, common, "wave9", "3", "-StreamName", "Move", "-Tasks", "10-13")
    claim(board, tree, "wave9", "3", "-StreamName", "Move", "-TakeOver")
    taken = claim_of(board, tree, only_open=True)
    assert taken.taken_from == folder_key(common), (
        "the move wasn't written into ONE'S OWN claim — there is nothing to silence the ghost with"
    )

    out = claim_bare(board, tree)

    assert claim_of(board, tree, only_open=True).taken_from == folder_key(common), (
        f"the short re-announcement erased the succession field — the ghost rose again: {out!r}"
    )
    listed = run_tool(board, "-Mode", "Streams")
    assert not [line for line in listed.splitlines() if line.startswith("‼️")], (
        f"after the re-announcement the address is doubled again: {listed!r}"
    )


@needs_pwsh
def test_a_claim_of_the_older_version_without_the_succession_field_is_not_a_corruption(
    tmp_path: Path,
) -> None:
    """An older version's claim has no succession field — rules work on it, it isn't a corruption.

    The mechanism lives in five copies with no synchronization between them, and claims of different
    ages are the norm, not the exception. A missing field reads as "there was no move".
    """
    board = tmp_path / "board.jsonl"
    old = tmp_path / "older-version"
    tree = tmp_path / "tree"
    old.mkdir()
    tree.mkdir()
    put_claim(
        registry_dir(board),
        "claim-of-the-older-version",
        wave="wave9",
        stream="3",
        name="Older version",
        worktree=str(old),
        state="open",
        seen_at=now_minus(0.1),
    )
    assert TAKEN_FROM_FIELD not in claim_of(board, old, only_open=True).fields, (
        "the check is built wrong: the older version's claim turned out to have a succession field"
    )

    # The address rule works on it: a refusal, not silent doubling.
    denied = tool(board, "-Mode", "Claim", "-Wave", "wave9", "-Stream", "3", cwd=tree)
    assert denied.returncode != 0, (
        f"the older version's claim wasn't counted a rival — two run the address: {denied.stdout!r}"
    )
    # And the folder rule: another stream from ITS folder doesn't get through.
    other = tool(board, "-Mode", "Claim", "-Wave", "wave9", "-Stream", "8", cwd=old)
    assert other.returncode != 0, (
        f"the older version's claim didn't hold its folder — a stream would be erased silently: "
        f"{other.stdout!r}"
    )
    # And the take-over key works on it — otherwise the way out of the refusal would be a deception.
    taken = claim(board, tree, "wave9", "3", "-TakeOver")
    assert address_of(board, tree) == "wave9/3", (
        f"the take-over key didn't give the address up: {taken!r}"
    )
    assert claim_of(board, tree, only_open=True).taken_from == folder_key(old), (
        "the move wasn't recorded for the older version's claim"
    )


@needs_pwsh
def test_a_finding_for_a_released_stream_is_refused_even_after_the_address_moved(
    tmp_path: Path, registry_invariants: RegistryWatch
) -> None:
    """A regression of defect 1 from the other side: the real stream is honestly released — intake REFUSES.

    This is the defect's costliest consequence: an abandoned record kept the address alive, a
    finding for it was accepted with a cheerful report of success, the sender was reassured and set
    up no fallback for it — and it reached nobody at all.
    """
    registry_invariants.waive(
        'the invariant "an address has a leading record": the address ends here DELIBERATELY — the '
        "stream moved and in the new folder honestly released itself, while the abandoned record of "
        "the old folder stayed open. That is exactly what is checked: the address has no leading "
        "record, and a finding for it is not accepted"
    )
    board = tmp_path / "board.jsonl"
    common = tmp_path / "common"
    tree = tmp_path / "tree"
    claim(board, common, "wave9", "3", "-StreamName", "Move")
    claim(board, tree, "wave9", "3", "-StreamName", "Move", "-TakeOver")
    assert release(board, tree).returncode == 0, "releasing the real stream failed"

    denied = tool(board, "-Mode", "Add", "-To", "wave9/3", "-Title", "a late finding", cwd=common)

    assert denied.returncode != 0, (
        f"a finding for a released address was accepted — an abandoned record keeps it alive: "
        f"{denied.stdout!r}"
    )
    assert 'stream "wave9/3" was RELEASED' in denied.stderr, (
        f"the refusal doesn't speak of a release — so a ghost holds the address: {denied.stderr!r}"
    )


def older_copy(root: Path) -> Path:
    """The toolkit from main BEFORE this work — exactly the copy standing in live trees today.

    There are about twenty copies, no synchronization between them, and BOTH sides of a move meet
    the old code: the winning one at the neighbour's, the losing one at its own place. So two checks
    set this copy up, and one helper sets it up for them.
    """
    old = root / "older-copy"
    if old.is_dir():
        return old
    before_the_series = "1649e4ff"
    known = subprocess.run(
        ["git", "cat-file", "-e", f"{before_the_series}^{{commit}}"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
    )
    if known.returncode != 0:
        pytest.skip("no history before this work (shallow clone) — nowhere to get the older copy")
    inside = ".claude/skills/parallel-streams/coordination"
    # Every file the older copy is made of: the library pulls in two more of its own, and without
    # them it would fail on the very first line — that is, the check would silently measure the
    # wrong thing.
    for name in (
        "wave-board.ps1",
        "lib/wave-board-lib.ps1",
        "lib/git-env-clean.ps1",
        "lib/hook-io.ps1",
        "hooks/wave-board-deliver.ps1",
    ):
        shown = subprocess.run(
            ["git", "show", f"{before_the_series}:{inside}/{name}"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        assert shown.returncode == 0, shown.stderr
        target = old / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(shown.stdout, encoding="utf-8")
    return old


def older_deliver(
    old: Path, board: Path, cwd: Path, session: str
) -> subprocess.CompletedProcess[str]:
    """A turn of the OLD delivery hook from the named worktree folder — as at a live neighbour's today."""
    assert pwsh
    return subprocess.run(
        [
            pwsh,
            "-NoProfile",
            "-File",
            str(old / "hooks" / "wave-board-deliver.ps1"),
            "-Stage",
            "Prompt",
            "-BoardPath",
            str(board),
        ],
        input=json.dumps({"session_id": session}),
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(cwd),
        timeout=60,
    )


@needs_pwsh
@needs_git
def test_the_older_copy_of_the_tool_reads_the_new_registry_as_it_did_yesterday(
    tmp_path: Path,
) -> None:
    """An older copy of the toolkit from a neighbouring tree neither breaks nor spoils anything.

    There are about twenty of them right now, and nothing keeps them in sync. The older copy sees
    the unfamiliar succession field and quietly ignores it; the losing record it reads as open —
    that is, exactly as it read it yesterday. No new breakage, no resurrection.

    ‼️ The point here is that the older copy SURVIVES the field rather than wiping it. Its liveness
    check-in rewrites the whole claim file, and were it to lose the succession field while doing so,
    the silenced record would come back to life for everyone at once, without a single warning.
    """
    old = older_copy(tmp_path)
    real_worktrees(tmp_path, {"common": "loser-branch", "tree": "winner-branch"})
    board = tmp_path / "board.jsonl"
    common = tmp_path / "common"
    tree = tmp_path / "tree"
    claim(board, common, "wave9", "3", "-StreamName", "Move")
    claim(board, tree, "wave9", "3", "-StreamName", "Move", "-TakeOver")
    winner = claim_of(board, tree, only_open=True)
    loser_file = claim_of(board, common, only_open=False).file
    loser_before = loser_file.read_bytes()

    assert pwsh
    listed = subprocess.run(
        [
            pwsh,
            "-NoProfile",
            "-File",
            str(old / "wave-board.ps1"),
            "-Mode",
            "Streams",
            "-BoardPath",
            str(board),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(tree),
        timeout=60,
    )
    assert listed.returncode == 0, f"the older copy broke on the new registry: {listed.stderr!r}"
    assert "Stream claims: 2" in listed.stdout, (
        f"the older copy reads the new registry differently than yesterday: {listed.stdout!r}"
    )

    # Its delivery hook rewrites THIS folder's claim in full — the field has to survive that.
    walked = older_deliver(old, board, tree, "older")
    assert walked.returncode == 0, f"the older delivery hook failed: {walked.stderr!r}"
    after = read_claim_json(winner.file)
    assert after is not None and folder_key(after.get(TAKEN_FROM_FIELD)) == folder_key(common), (
        f"the older copy wiped the succession field — the silenced record would revive: {after!r}"
    )
    assert loser_file.read_bytes() == loser_before, "the older copy touched the losing claim file"


@needs_pwsh
@needs_git
def test_the_older_copy_in_the_losing_folder_still_carries_away_the_new_owners_mail(
    tmp_path: Path,
) -> None:
    """Takeover's other side: the older copy is the LOSER's — the registry holds, mail still comes.

    ‼️ The limitation is named out loud and CANNOT BE FIXED from its own folder by anything: the
    code the losing tab moves with lives in ITS worktree, and that code is old — it doesn't know
    about the takeover and cannot know until the change reaches its copy (and that takes days). So
    the test pins down exactly what we were promised and what we do hold: the registry stays intact,
    the succession field survives, the silenced record doesn't come back. And the new owner's
    finding the older hook does bring it all the same, telling it to close it — that is the price of
    copies of differing ages, named out loud.
    """
    old = older_copy(tmp_path)
    real_worktrees(tmp_path, {"common": "loser-branch", "tree": "winner-branch"})
    board = tmp_path / "board.jsonl"
    common = tmp_path / "common"
    tree = tmp_path / "tree"
    claim(board, common, "wave9", "3", "-StreamName", "Move")
    claim(board, tree, "wave9", "3", "-StreamName", "Move", "-TakeOver")
    mark = add(board, "wave9/3", "a finding for the new owner")
    winner = claim_of(board, tree, only_open=True)

    walked = older_deliver(old, board, common, "loser-with-an-older-copy")

    assert walked.returncode == 0, f"the older hook failed in the loser's folder: {walked.stderr!r}"
    assert mark in walked.stdout, (
        "the scene is assembled wrongly: the older hook brought the loser nothing — then there is "
        f"no limitation to name at all: {walked.stdout!r}"
    )
    after = read_claim_json(winner.file)
    assert after is not None and folder_key(after.get(TAKEN_FROM_FIELD)) == folder_key(common), (
        f"the older copy's turn in the loser's folder wiped the new owner's succession: {after!r}"
    )
    listed = run_tool(board, "-Mode", "Streams")
    assert not [line for line in listed.splitlines() if line.startswith("‼️")], (
        f"after the older copy's turn in the loser's folder the silenced record revived: {listed!r}"
    )


# ─────────────────────────────────────────────────────────────────────────────────────────────
# Notifying the losing tab, and releasing an orphan by address.
#
# Both changes close one hole from two sides. A tab whose address was taken has to LEARN about it:
# otherwise it works blind on an address it no longer holds, and tells its neighbours and the owner
# that it is running the stream. And a record that has not even a worktree folder left has to be
# releasable: otherwise it holds the address alive forever and accepts findings that will reach
# nobody.
#
# ‼️ Release by address is the toolkit's ONLY operation that writes into someone else's claim file,
# and its condition was chosen not by silence but by the absence of a writer: in a folder that does
# not exist the delivery hook cannot start. Silence proves exactly one thing — the tab made no move.
# ─────────────────────────────────────────────────────────────────────────────────────────────


@needs_pwsh
def test_the_losing_tab_learns_on_its_next_turn_that_its_address_was_taken(
    tmp_path: Path,
) -> None:
    """The losing tab learns of the takeover on its own next turn — a separate line from the hook.

    Without it the losing side goes quiet SILENTLY: findings stop arriving, release answers "handed
    on", an attempt to close a finding is refused — and why, the tab does not know. Its claim on
    disk still looks open (a takeover doesn't touch someone else's file by a single byte), and from
    its own file it will never learn about the takeover.
    """
    board = tmp_path / "board.jsonl"
    common = tmp_path / "common"
    tree = tmp_path / "tree"
    claim(board, common, "wave9", "3", "-StreamName", "Move")

    before = context_text(run_deliver(board, common, "Prompt", "loser"))
    assert "taken over" not in before, f"the takeover was announced before it happened: {before!r}"

    claim(board, tree, "wave9", "3", "-StreamName", "Move", "-TakeOver")
    won = str(claim_of(board, tree, only_open=True).fields["worktree"])

    after = said(context_text(run_deliver(board, common, "Prompt", "loser")))
    assert (
        f"‼️ Your stream wave9/3 was taken over into {won} — this session is no longer "
        "addressable: findings for that address arrive there, and they can't be closed from here."
    ) in after, f"the losing tab went quiet without a word: {after!r}"
    # The way out is printed as a ready-made line with the values filled in: a takeover is
    # reversible, the loser's file is untouched, and it may take the address back with the same key.
    assert (
        "This is your stream and it was taken over by mistake — take the address back: "
        "pwsh scripts/wave-board.ps1 -Mode Claim -Wave wave9 -Stream 3 -TakeOver"
    ) in after, f"the way out wasn't named as a ready-made line: {after!r}"


@needs_pwsh
def test_release_by_address_closes_an_orphan_whose_folder_is_gone(tmp_path: Path) -> None:
    """Release by address closes a record whose worktree folder is gone, and leaves a trace.

    This is the toolkit's only operation that writes into SOMEONE ELSE'S claim file. It is allowed
    because that file has no writer: a delivery hook cannot start in a folder that doesn't exist.
    The "who released it and when" trace is mandatory — without it a release by an outsider is
    indistinguishable from an honest release by the tab itself.
    """
    board = tmp_path / "board.jsonl"
    gone = tmp_path / "vanished"
    tab = tmp_path / "tab"
    tab.mkdir()
    put_claim(
        registry_dir(board),
        "orphan",
        **open_claim(str(gone), wave="wave9", stream="3", name="Orphan", seen_at=now_minus(5)),
    )

    given = release(board, tab, "-Wave", "wave9", "-Stream", "3")

    assert given.returncode == 0, given.stderr
    closed = claim_of(board, gone, only_open=False)
    assert closed.released, f"the orphan's record wasn't released: {closed.fields!r}"
    assert folder_key(closed.fields.get(RELEASED_FROM_FIELD)) == folder_key(tab), (
        'no "who released it" trace in the record — an outsider release is indistinguishable from '
        f"an honest one: {closed.fields!r}"
    )
    assert closed.fields.get("released_at"), (
        f'no "when it was released" trace in the record: {closed.fields!r}'
    )
    assert (
        f"Entry wave9/3 released by address: worktree folder {gone} is not on disk, and its "
        "claim has no writer."
    ) in said(given.stdout), f"what was done wasn't said out loud: {given.stdout!r}"

    # The address is no longer held by a ghost: a finding for it now gets a refusal, not a cheerful
    # report of success.
    denied = tool(board, "-Mode", "Add", "-To", "wave9/3", "-Title", "a late finding", cwd=tab)
    assert denied.returncode != 0, (
        f"the entry released by address still holds the address alive: {denied.stdout!r}"
    )
    assert 'stream "wave9/3" was RELEASED' in denied.stderr, (
        "the refusal doesn't talk about a release — so a ghost is holding the address: "
        f"{denied.stderr!r}"
    )


@needs_pwsh
def test_release_by_address_refuses_while_the_folder_is_still_on_disk(tmp_path: Path) -> None:
    """Folder is there — refusal, even when the record is silent for five days. No bypass switch.

    Silence proves exactly one thing: the tab made no moves. Running subagents, waiting for a build
    and an overnight pause all look the same. And where the folder exists, the claim has a second
    writer as well — that tab's delivery hook: it rewrites the whole document on every turn and
    takes no lock, so our release mark would be wiped by its next liveness check-in, AFTER we had
    been told it succeeded.
    """
    board = tmp_path / "board.jsonl"
    silent = tmp_path / "silent"
    tab = tmp_path / "tab"
    silent.mkdir()
    tab.mkdir()
    kept = put_claim(
        registry_dir(board),
        "silent-for-five-days",
        **open_claim(str(silent), wave="wave9", stream="3", name="Silent", seen_at=now_minus(5)),
    )
    before = kept.read_bytes()

    denied = release(board, tab, "-Wave", "wave9", "-Stream", "3")

    assert denied.returncode != 0, (
        f"someone else's live folder was released on silence alone: {denied.stdout!r}"
    )
    assert kept.read_bytes() == before, "someone else's claim file was touched during the refusal"
    said_lines = said(denied.stderr)
    assert (
        f"stream wave9/3's worktree folder is still there: {silent} — go into it and release the "
        "stream from there: pwsh scripts/wave-board.ps1 -Mode Release"
    ) in said_lines, f"the refusal named neither the folder nor the way out: {denied.stderr!r}"
    # ‼️ There is no bypass switch here at all: print even one switch in the refusal and the tab
    # would take the only way out it was shown, and a live neighbour's record would vanish with a
    # success code.
    offered = [line for line in said_lines if "-Force" in line or "-TakeOver" in line]
    assert not offered, f"the refusal offers a bypass switch: {offered!r}"


@needs_pwsh
def test_release_by_address_tells_an_unreachable_path_from_a_missing_folder(
    tmp_path: Path,
) -> None:
    """An unreachable path means "unknown", not "gone", and one must not pass for the other.

    A dropped drive and a vanished network share answer with the same refusal as a deleted folder.
    Let the tool take one for the other, and it would write into someone else's claim at a path
    where a tab is living and working at that very moment, and that tab's delivery hook would wipe
    our mark straight away.
    """
    board = tmp_path / "board.jsonl"
    unreachable = dead_board_path().parent / "tree"
    tab = tmp_path / "tab"
    tab.mkdir()
    kept = put_claim(
        registry_dir(board),
        "on-a-dead-path",
        **open_claim(
            str(unreachable), wave="wave9", stream="3", name="Orphan", seen_at=now_minus(5)
        ),
    )
    before = kept.read_bytes()

    denied = release(board, tab, "-Wave", "wave9", "-Stream", "3")

    assert denied.returncode != 0, (
        f"a record on an unreachable path was released: {denied.stdout!r}"
    )
    assert kept.read_bytes() == before, "someone else's claim file was touched during the refusal"
    said_lines = said(denied.stderr)
    assert (
        f"the path to stream wave9/3's worktree folder is unreachable entirely: {unreachable} — "
        "whether it is alive is unknown."
    ) in said_lines, f"the refusal didn't name the path as unreachable: {denied.stderr!r}"
    guessed = [line for line in said_lines if "not on disk" in line or "folder is gone" in line]
    assert not guessed, f'"I cannot see it" was passed off as "it is not there": {guessed!r}'


# ─────────────────────────────────────────────────────────────────────────────────────────────
# A takeover edge acts by TIME, not by topology.
#
# The way out "take the address back with the same key" is printed by the tool itself — so mutual
# takeover edges aren't an invention of the test suite but a promised scenario. While edges were
# resolved topologically, such a pair gave no record a zero waiting count: the ready queue was
# empty, NOBODY was silenced, and the address was run by two again — the same defect 1, only
# quieter than before. The first record in a chain of moves A→B→C revived in exactly the same way.
#
# The time rule closes both cases at once: the edge "i took the address from folder j" does NOT act
# only when it is proven that j's claim began later than the moment of i's takeover. Hence the third
# part of the rule: the moment of announcement isn't inherited if your own earlier record was
# silenced by a takeover. Otherwise the returning tab would look as if it had announced itself
# before its address was taken — and the two records would silence each other.
# ─────────────────────────────────────────────────────────────────────────────────────────────


def hours_ago(hours: float) -> str:
    """A past moment, in hours: the test sets the event order itself, not the machine's speed.

    Times in a claim are kept to the second, and three runs in a row fit into one second easily.
    Then the test would be checking not the rule but how fast the machine is.
    """
    return (datetime.now() - timedelta(hours=hours)).isoformat(timespec="seconds")


@needs_pwsh
@needs_git
def test_the_address_returned_by_the_same_key_leaves_exactly_one_leader(tmp_path: Path) -> None:
    """A takeover circle A↔B: the address returned by the printed command — ONE leader is left.

    The promise that a takeover is reversible rests exactly on this: the tool itself prints the
    losing tab the command to take it back. While edges were resolved topologically, the two records
    referred to each other and neither was silenced — a finding arrived at both, and whichever
    closed it first cleared it for the other.
    """
    real_worktrees(tmp_path, {"common": "first-branch", "tree": "second-branch"})
    board = tmp_path / "board.jsonl"
    common = tmp_path / "common"
    tree = tmp_path / "tree"
    claim(board, common, "wave9", "3", "-StreamName", "Circle", "-Tasks", "10-13")
    patch_claim(board, common, claimed_at=hours_ago(3))
    claim(board, tree, "wave9", "3", "-StreamName", "Circle", "-TakeOver")
    patch_claim(board, tree, claimed_at=hours_ago(2), taken_at=hours_ago(2))

    back = claim(board, common, "wave9", "3", "-TakeOver")

    assert address_of(board, common) == "wave9/3", (
        f"the tab that took its address back didn't get it: {back!r}"
    )
    listed = run_tool(board, "-Mode", "Streams")
    assert not [line for line in listed.splitlines() if line.startswith("‼️")], (
        f"after the return two run the address again — the circle wasn't untangled: {listed!r}"
    )
    won = str(claim_of(board, common, only_open=True).fields["worktree"])
    assert f"handed on to {won}" in stream_line_of(listed, tree), (
        f"the taking record wasn't silenced by the return: {listed!r}"
    )

    mark = add(board, "wave9/3", "a finding after the return")
    arrived = bullets(run_deliver(board, common, "Start", "returned"))
    assert any(mark in line for line in arrived), (
        f"the finding didn't reach the tab that took its address back: {arrived!r}"
    )
    lost = context_text(run_deliver(board, tree, "Start", "giver"))
    assert mark not in lost, f"the finding went to both sides of the circle at once: {lost!r}"
    assert (
        f"‼️ Your stream wave9/3 was taken over into {won} — this session is no longer addressable"
    ) in lost, f"the second side of the circle went quiet without a word: {lost!r}"


@needs_pwsh
def test_the_returning_tab_gets_its_stream_back_but_not_its_seniority(tmp_path: Path) -> None:
    """Taking the address back brings the stream too — name, tasks, plan. Seniority it does not.

    Everything is inherited except the moment of announcement: seniority at this address was lost
    together with the address itself. And it isn't only about fairness: an inherited moment would
    fall EARLIER than the moment the address was taken — the rival's edge would start acting again,
    and the two records would silence each other. Today the tab comes back nameless altogether, that
    is, it loses the stream entirely.
    """
    board = tmp_path / "board.jsonl"
    common = tmp_path / "common"
    tree = tmp_path / "tree"
    plan = "docs/superpowers/plans/2026-09-02-circle.md"
    claim(board, common, "wave9", "3", "-StreamName", "Circle", "-Tasks", "10-13", "-Plan", plan)
    patch_claim(board, common, claimed_at=hours_ago(3))
    claim(board, tree, "wave9", "3", "-StreamName", "Taker", "-TakeOver")
    patch_claim(board, tree, claimed_at=hours_ago(2), taken_at=hours_ago(2))

    back = claim(board, common, "wave9", "3", "-TakeOver")

    returned = claim_of(board, common, only_open=True).fields
    assert returned["name"] == "Circle" and returned["tasks"] == "10-13", (
        f"the returning tab announced itself nameless — the stream is lost with its tasks: {back!r}"
    )
    assert returned["plan"] == plan, f"the plan path was lost on the address's return: {returned!r}"
    assert str(returned["claimed_at"]) > hours_ago(1), (
        "the moment of announcement was inherited from the silenced record — the tab looks as if "
        "it announced itself before its address was taken, and that pits the two records against "
        f"each other again: {returned!r}"
    )


@needs_pwsh
def test_a_chain_of_moves_leaves_one_leader_and_no_resurrected_ghost(tmp_path: Path) -> None:
    """A chain of moves A→B→C silences A and B: only C runs it, no doubling, display is quiet.

    The rule "a takeover from an already taken-over record doesn't act" was a crutch against cycles
    and cost exactly this: on two moves in a row record A became the leader again, the address
    counted as doubled, and a human was invited to sort it out. That fork is closed — the ghost no
    longer revives.
    """
    board = tmp_path / "board.jsonl"
    first = tmp_path / "first"
    second = tmp_path / "second"
    third = tmp_path / "third"
    claim(board, first, "wave9", "3", "-StreamName", "Chain")
    patch_claim(board, first, claimed_at=hours_ago(3))
    claim(board, second, "wave9", "3", "-StreamName", "Chain", "-TakeOver")
    patch_claim(board, second, claimed_at=hours_ago(2), taken_at=hours_ago(2))

    last = claim(board, third, "wave9", "3", "-StreamName", "Chain", "-TakeOver")

    assert address_of(board, third) == "wave9/3", f"the last move didn't get the address: {last!r}"
    listed = run_tool(board, "-Mode", "Streams")
    assert not [line for line in listed.splitlines() if line.startswith("‼️")], (
        f"the chain of moves revived the first record — the address is doubled: {listed!r}"
    )
    for lost in (first, second):
        assert "handed on" in stream_line_of(listed, lost), (
            f"after the chain of moves folder {lost}'s record stayed the leader: {listed!r}"
        )


@needs_pwsh
def test_a_fresh_claim_in_the_old_folder_is_not_quenched_by_the_old_edge(tmp_path: Path) -> None:
    """The address taken, the stream moved and released honestly — the old folder claims it anew.

    The take-over key isn't needed here: the address has no open claims. And the old takeover edge,
    were it to act forever, would silence the fresh claim quietly — the folder would announce itself
    with a success code and stay invisible to neighbours and to findings alike. That is a hidden
    defect: from the outside it shows up nowhere but in the registry.
    """
    board = tmp_path / "board.jsonl"
    common = tmp_path / "common"
    tree = tmp_path / "tree"
    claim(board, common, "wave9", "3", "-StreamName", "First")
    patch_claim(board, common, claimed_at=hours_ago(3))
    claim(board, tree, "wave9", "3", "-StreamName", "First", "-TakeOver")
    patch_claim(board, tree, claimed_at=hours_ago(2), taken_at=hours_ago(2))
    assert release(board, tree).returncode == 0, "releasing the moved stream didn't go through"

    again = claim(board, common, "wave9", "3", "-StreamName", "Second")

    assert address_of(board, common) == "wave9/3", (
        f"the old folder's fresh claim was silenced by the old takeover edge: {again!r}"
    )
    listed = run_tool(board, "-Mode", "Streams")
    assert not [line for line in listed.splitlines() if line.startswith("‼️")], (
        f"the display counts the address as doubled after a lawful re-announcement: {listed!r}"
    )
    mark = add(board, "wave9/3", "a finding for the new stream")
    arrived = bullets(run_deliver(board, common, "Start", "fresh"))
    assert any(mark in line for line in arrived), (
        f"the finding didn't reach the tab that claimed the freed address: {arrived!r}"
    )


@needs_pwsh
def test_the_yield_ring_never_leaves_a_succession_of_another_address(tmp_path: Path) -> None:
    """The yield ring shifted the number — the succession field neither travels nor disappears.

    The field names the folder from which THIS VERY address was taken. Let it stay through the shift
    and the claim asserts that it took the address from a folder that never ran it: the real
    takeover edge disappears, and the silenced record comes back to life together with its inbox and
    its names.

    ‼️ Throwing it away isn't allowed either: the move DID happen, and the old folder's record is
    silenced by it. So it goes into the list of past ones TOGETHER WITH ITS OWN address — the one
    the stream ran before the shift.
    """
    board = tmp_path / "board.jsonl"
    tree = tmp_path / "tree"
    tree.mkdir()
    put_claim(
        registry_dir(board),
        "moved",
        **open_claim(
            str(tree),
            wave="wave9",
            stream="3",
            name="Moved",
            claimed_at=hours_ago(1),
            seen_at=now_minus(0),
            taken_from=str(tmp_path / "common"),
            taken_at=hours_ago(1),
        ),
    )
    put_claim(
        registry_dir(board),
        "older-neighbour",
        **open_claim(
            str(tmp_path / "neighbour"),
            wave="wave9",
            stream="3",
            claimed_at=hours_ago(3),
            seen_at=now_minus(0),
        ),
    )

    out = claim_bare(board, tree)

    assert "shifted to the next free one" in out, (
        f"the scene is assembled wrongly — the yield ring didn't shift the number: {out!r}"
    )
    moved = claim_of(board, tree, only_open=True)
    assert moved.address != "wave9/3", f"the number stayed the same: {moved.fields!r}"
    assert TAKEN_FROM_FIELD not in moved.fields and "taken_at" not in moved.fields, (
        "after the shift the claim asserts it took an address it doesn't hold — and the real "
        f"takeover edge disappeared with it: {moved.fields!r}"
    )
    remembered = moved.fields.get(PAST_TAKEOVERS_FIELD)
    assert isinstance(remembered, list) and len(remembered) == 1, (
        "the move was simply thrown away on the number shift — the record it silenced comes back: "
        f"{moved.fields!r}"
    )
    assert remembered[0]["stream"] == "3" and folder_key(
        remembered[0][TAKEN_FROM_FIELD]
    ) == folder_key(tmp_path / "common"), (
        f"the past move was recorded under the wrong address and the wrong folder: {remembered!r}"
    )


@needs_pwsh
@needs_git
def test_a_claim_of_the_older_version_from_a_subfolder_never_closes_the_new_owners_finding(
    tmp_path: Path,
) -> None:
    """Closing a finding looks for its claim by both routes — else the loser clears another's mail.

    Release and the delivery hook already got a second route to their own claim; closing a finding
    did not. A claim filed by an older version from a subfolder lies under that subfolder's key, is
    not found by the canonical key at all, and the closed-check never fires. So the tab whose
    address was TAKEN clears the new owner's finding — and closing a named address is SHARED, so he
    will see it neither in delivery nor on the board, while the author gets an "acknowledged".
    """
    real_worktrees(tmp_path, {"common": "loser-branch", "tree": "winner-branch"})
    board = tmp_path / "board.jsonl"
    common = tmp_path / "common"
    tree = tmp_path / "tree"
    deep = subfolder_of(common)
    put_claim(
        registry_dir(board),
        "claim-of-the-older-version",
        **open_claim(
            str(deep),
            wave="wave9",
            stream="3",
            name="Loser",
            branch="loser-branch",
            seen_at=now_minus(0),
        ),
    )
    claim(board, tree, "wave9", "3", "-StreamName", "Winner", "-TakeOver")
    mark = add(board, "loser-branch", "a finding for the new owner", cwd=tmp_path)

    closing = tool(board, "-Mode", "Done", "-Id", mark, cwd=deep)

    assert closing.returncode != 0, (
        f"the tab whose address was taken cleared the new owner's finding: {closing.stdout!r}"
    )
    assert "not you" in closing.stderr, f"the wrong guard refused: {closing.stderr!r}"
    assert any(mark in line for line in bullets(run_deliver(board, tree, "Start", "owner"))), (
        "the new owner's finding was cleared by someone else's hand"
    )


@needs_pwsh
def test_adding_a_finding_to_a_doubled_address_says_it_may_reach_the_wrong_tab(
    tmp_path: Path, registry_invariants: RegistryWatch
) -> None:
    """A finding for a doubled address shouts like the display — else the author is calmed in vain.

    The display speaks about doubling in a loud line, while accepting answered "a tab runs the
    stream — most likely it will get there by itself". It is accepting that reassures the author:
    after a cheerful report he gives the finding no fallback item, and it may reach the wrong tab —
    which one exactly is decided by the order of the folder listing.
    """
    registry_invariants.waive(
        'the "one leading record per address" invariant: the doubling is assembled by hand as a '
        "legacy of the defect — what's checked is that accepting a finding shouts about it too, "
        "not the display alone"
    )
    board = tmp_path / "board.jsonl"
    folder = registry_dir(board)
    first = tmp_path / "first"
    second = tmp_path / "second"
    put_claim(
        folder, "one", **open_claim(str(first), wave="wave9", stream="3", seen_at=now_minus(0))
    )
    put_claim(
        folder, "other", **open_claim(str(second), wave="wave9", stream="3", seen_at=now_minus(0))
    )

    out = run_tool(
        board, "-Mode", "Add", "-To", "wave9/3", "-Title", "a finding for a doubled address"
    )

    loud = [line for line in out.splitlines() if line.startswith("‼️")]
    assert len(loud) == 1, f"accepting the finding stayed quiet about the doubled address: {out!r}"
    assert "wave9/3" in loud[0], f"the loud line didn't name the doubled address: {loud[0]!r}"
    assert folder_key(first) in folder_key(out) and folder_key(second) in folder_key(out), (
        f"the loud line named neither folder — there is nowhere to go and sort it out: {out!r}"
    )


def test_the_stand_reads_supersessions_the_way_the_tool_does(tmp_path: Path) -> None:
    """The stand's takeover parsing drops records WITH NO address — just as the tool drops them.

    A claim of a stranger's version may have no wave and no number at all. The tool doesn't count
    such a record among takeovers (no address — nothing to take), while the stand did: two
    address-less neighbours met on an "address" made of two voids, and the stand saw an edge the
    tool doesn't have. A divergence between the stand and the tool costs more than a defect in the
    stand itself: the stand starts pinning down the wrong behaviour.
    """
    board = tmp_path / "board.jsonl"
    folder = registry_dir(board)
    put_claim(folder, "stranger-taker", state="open", worktree="d:/second", taken_from="d:/first")
    put_claim(folder, "stranger-former", state="open", worktree="d:/first")

    superseded, faults = supersessions(read_registry(folder))

    assert not superseded, "the stand silenced an address-less record — the tool sees no such edge"
    assert not faults, f"the stand found a fault where the tool sees no takeover at all: {faults}"


@needs_pwsh
def test_a_move_outlives_the_folder_taken_by_the_next_stream(
    tmp_path: Path, registry_invariants: RegistryWatch
) -> None:
    """The memory of a takeover outlives the REUSE of a folder, not just a release.

    The succession field lives in the taking folder's claim, and a folder has exactly ONE claim: the
    moment that same folder took on the next stream, its file was rewritten, the edge vanished — and
    the abandoned record of the old folder became the leader again. Silently: the display didn't
    shout, intake reported "it will get there on its own", and the delivery hook carried the finding
    to an abandoned tab. That is precisely the costliest consequence of defect 1.
    """
    registry_invariants.waive(
        "the invariant 'an address has a leading record': the address ends here DELIBERATELY — the "
        "stream moved, released and the folder was taken for the next one. What is checked is "
        "exactly that the ghost of the old folder does not become the leader"
    )
    board = tmp_path / "board.jsonl"
    common = tmp_path / "common"
    tree = tmp_path / "tree"
    claim(board, common, "wave9", "3", "-StreamName", "Move")
    patch_claim(board, common, claimed_at=hours_ago(3))
    ghost_file = claim_of(board, common, only_open=True).file
    claim(board, tree, "wave9", "3", "-StreamName", "Move", "-TakeOver")
    patch_claim(board, tree, claimed_at=hours_ago(2), taken_at=hours_ago(2))
    assert release(board, tree).returncode == 0, "releasing the moved stream failed"
    before = ghost_file.read_bytes()

    claim(board, tree, "wave9", "8", "-StreamName", "Next")

    assert ghost_file.read_bytes() == before, "someone else's claim was touched — two writers on it"
    denied = tool(board, "-Mode", "Add", "-To", "wave9/3", "-Title", "a late finding", cwd=common)
    assert denied.returncode != 0, (
        f"a finding for an abandoned address was accepted — the ghost runs the stream again: "
        f"{denied.stdout!r}"
    )
    listed = run_tool(board, "-Mode", "Streams")
    line = stream_line_of(listed, common)
    assert "took the address" in line and "wave9/8" in line, (
        f"the display passes an abandoned record off as a handover to a live tab on it: {line!r}"
    )
    loud = [text for text in listed.splitlines() if text.startswith("‼️")]
    assert any("wave9/3" in text for text in loud), (
        f"the display stayed silent about an address left with no leading record: {listed!r}"
    )


@needs_pwsh
def test_a_chain_of_moves_outlives_a_reclaim_of_its_middle_folder(tmp_path: Path) -> None:
    """The chain A→B→C outlives a reclaim of its MIDDLE folder: the ghost does not come back.

    While only a folder's current claim remembered the takeover, announcing the next stream in the
    middle folder erased its edge — and the first record came alive beside the last. Two of them ran
    the address again.
    """
    board = tmp_path / "board.jsonl"
    first = tmp_path / "first"
    second = tmp_path / "second"
    third = tmp_path / "third"
    claim(board, first, "wave9", "3", "-StreamName", "Chain")
    patch_claim(board, first, claimed_at=hours_ago(4))
    claim(board, second, "wave9", "3", "-StreamName", "Chain", "-TakeOver")
    patch_claim(board, second, claimed_at=hours_ago(3), taken_at=hours_ago(3))
    claim(board, third, "wave9", "3", "-StreamName", "Chain", "-TakeOver")
    patch_claim(board, third, claimed_at=hours_ago(2), taken_at=hours_ago(2))

    claim(board, second, "wave9", "9", "-StreamName", "Next")

    assert address_of(board, third) == "wave9/3", "the last record of the chain lost the address"
    listed = run_tool(board, "-Mode", "Streams")
    assert not [text for text in listed.splitlines() if text.startswith("‼️")], (
        f"reclaiming the middle folder resurrected the first record — address doubled: {listed!r}"
    )
    assert "handed on to" in stream_line_of(listed, first), (
        f"the first record of the chain became the leader again: {listed!r}"
    )
    mark = add(board, "wave9/3", "a finding after the middle folder was reclaimed")
    arrived = bullets(run_deliver(board, third, "Start", "last"))
    assert any(mark in text for text in arrived), f"the finding missed the leader: {arrived!r}"
    lost = context_text(run_deliver(board, first, "Start", "first"))
    assert mark not in lost, f"the finding went to the abandoned tab as well: {lost!r}"


@needs_pwsh
def test_a_claim_quenched_the_moment_it_is_written_never_reports_plain_success(
    tmp_path: Path,
) -> None:
    """Your own record came out superseded at once — announcing shouts and REFUSES, not reports.

    The claim landed in its own file, but whether it leads or is already superseded is decided by
    the registry as a whole: a neighbouring tab took the address at the very moment ours was reading
    the registry — and as written down, our claim turned out to be moved away. A zero exit code
    would be read by the tab as "announced, working", and it would go off running a stream that does
    not exist from the outside.
    """
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "mine"
    rival = tmp_path / "rival"
    mine.mkdir(parents=True, exist_ok=True)
    # ‼️ The moment of the other side's takeover is a minute AHEAD: that is what the race this scene
    # was written for looks like (the neighbour took the address while our tab was reading the
    # registry). It also makes the outcome repeatable: had we put "now", a fraction of a second
    # would decide it.
    put_claim(
        registry_dir(board),
        "rival",
        **open_claim(
            str(rival),
            wave="wave9",
            stream="3",
            claimed_at=hours_ago(3),
            seen_at=hours_ago(3),
            taken_from=str(mine),
            taken_at=hours_ago(-1 / 60),
        ),
    )

    done = tool(
        board,
        "-Mode",
        "Claim",
        "-Wave",
        "wave9",
        "-Stream",
        "3",
        "-StreamName",
        "Fresh",
        "-TakeOver",
        cwd=mine,
    )

    assert done.returncode != 0, (
        f"announcing reported success where the record was superseded at once: {done.stdout!r}"
    )
    loud = [text for text in done.stdout.splitlines() if text.startswith("‼️")]
    assert any("SUPERSEDED" in text for text in loud), (
        f"announcing stayed silent about the record being superseded at once: {done.stdout!r}"
    )
    assert "Address wave9/3 taken from folder" in done.stdout, (
        f"the report about the takeover wasn't printed at all: {done.stdout!r}"
    )
    assert folder_key(str(rival)) in folder_key(done.stdout), (
        f"the folder the address stayed with isn't named — nowhere to go and sort it out: "
        f"{done.stdout!r}"
    )
    assert "-TakeOver" in done.stdout, (
        f"a live record runs the address, yet no working way out was printed: {done.stdout!r}"
    )
    # ‼️ Whether the claim was written we ask across the CLOSED ones too: a superseded record does
    # not count as open, while the refusal says outright that the file is in place and the command
    # need not be repeated.
    assert claim_of(board, mine, only_open=False).address == "wave9/3", (
        "the claim file wasn't written, and the refusal says otherwise"
    )


@needs_pwsh
def test_an_edge_without_a_moment_no_longer_locks_the_address_forever(tmp_path: Path) -> None:
    """A takeover edge without a moment no longer silences whoever announced LATER.

    The succession field without a moment was written only by an unreleased interim version, and it
    wrote both fields at the very same instant of announcing. While such an edge held
    unconditionally, it locked the address behind the victim forever: however many times she
    announced anew, the edge silenced every fresh claim of hers, and the way out printed for her did
    not work — there was no one left to take the address from.
    """
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "mine"
    rival = tmp_path / "rival"
    put_claim(
        registry_dir(board),
        "rival",
        **open_claim(
            str(rival),
            wave="wave9",
            stream="3",
            claimed_at=hours_ago(3),
            seen_at=hours_ago(3),
            taken_from=str(mine),
        ),
    )

    out = claim(board, mine, "wave9", "3", "-StreamName", "Reclaim", "-TakeOver")

    assert "Address wave9/3 taken from folder" in out, "the takeover wasn't named at all"
    assert "SUPERSEDED" not in out, (
        f"a fresh claim was silenced by an edge known only to be older: {out!r}"
    )
    assert address_of(board, mine) == "wave9/3", "the tab that reclaimed the address didn't get it"
    mark = add(board, "wave9/3", "a finding after the address was reclaimed")
    arrived = bullets(run_deliver(board, mine, "Start", "returned"))
    assert any(mark in text for text in arrived), (
        f"the finding for the address missed the tab that reclaimed it: {arrived!r}"
    )


@needs_pwsh
def test_show_shouts_about_an_address_left_without_a_leader(
    tmp_path: Path, registry_invariants: RegistryWatch
) -> None:
    """The display shouts about the opposite trouble too: open claims on an address, no leader.

    That is what a tab that does not exist from the outside looks like: its claim file is open, it
    believes it is running the stream, yet intake will not accept a finding for the address and the
    delivery hook will not bring one. About a doubled address the display shouted; about this one it
    stayed silent.
    """
    registry_invariants.waive(
        "the watch is waived entirely: the registry is assembled by hand as exactly this scene — "
        "what is checked is that the display shouts about it"
    )
    board = tmp_path / "board.jsonl"
    folder = registry_dir(board)
    lost = tmp_path / "abandoned"
    gone = tmp_path / "moved-away"
    put_claim(
        folder, "abandoned", **open_claim(str(lost), claimed_at=hours_ago(3), seen_at=hours_ago(0))
    )
    put_claim(
        folder,
        "moved-away",
        **open_claim(
            str(gone),
            state="released",
            claimed_at=hours_ago(2),
            seen_at=hours_ago(0),
            taken_from=str(lost),
            taken_at=hours_ago(2),
        ),
    )

    listed = run_tool(board, "-Mode", "Streams")

    loud = [text for text in listed.splitlines() if text.startswith("‼️")]
    assert len(loud) == 1 and "wave9/3" in loud[0], (
        f"the display stayed silent about an address with no leading record: {listed!r}"
    )
    assert folder_key(str(lost)) in folder_key(listed), (
        f"the loud line didn't name the abandoned tab's folder: {listed!r}"
    )


def test_registry_invariants_catch_an_address_without_a_leader(
    tmp_path: Path, registry_invariants: RegistryWatch
) -> None:
    """The same question, put to the stand's watch: a leaderless registry it must call a fault.

    ‼️ This test cannot be red against the code without the fix: what is under test here is not the
    mechanism but the stand itself, and it pins down a NEW skill of its. The mechanism takes no part
    in it at all.
    """
    registry_invariants.waive("the registry is inconsistent on purpose — the watch is the subject")
    board = tmp_path / "board.jsonl"
    folder = registry_dir(board)
    put_claim(folder, "abandoned", **open_claim("d:/first", claimed_at=hours_ago(3)))
    put_claim(
        folder,
        "moved-away",
        **open_claim(
            "d:/second",
            state="released",
            claimed_at=hours_ago(2),
            taken_from="d:/first",
            taken_at=hours_ago(2),
        ),
    )

    faults = registry_faults(folder)

    assert any("has no leading record left" in fault for fault in faults), (
        f"the watch stayed silent on an address that has no leader left: {faults}"
    )


@needs_pwsh
def test_the_memory_of_past_moves_is_capped_and_drops_the_oldest(tmp_path: Path) -> None:
    """The list of past takeovers does not grow forever: the excess goes from the oldest end.

    ‼️ This test pins down a LIMIT rather than the behaviour being fixed, yet it still comes out red
    against the code without the fix: there is no list there at all.
    """
    board = tmp_path / "board.jsonl"
    here = tmp_path / "folder"
    old_moves = [
        {
            "wave": "wave9",
            "stream": str(number),
            "taken_from": f"d:/folder-{number}",
            "taken_at": hours_ago(100 - number),
        }
        for number in range(1, 26)
    ]
    put_claim(
        registry_dir(board),
        "folder",
        **open_claim(
            str(here),
            wave="wave9",
            stream="26",
            state="released",
            claimed_at=hours_ago(80),
            past_takeovers=old_moves,
        ),
    )

    claim(board, here, "wave9", "30", "-StreamName", "Next")

    kept = claim_of(board, here, only_open=True).fields["past_takeovers"]
    assert isinstance(kept, list) and len(kept) == 20, (
        f"the memory of past takeovers isn't capped at two dozen: {kept}"
    )
    numbers = [str(move["stream"]) for move in kept]
    assert "25" in numbers and "1" not in numbers, (
        f"what was dropped isn't the oldest takeovers but whichever came to hand: {numbers}"
    )


@needs_pwsh
@needs_git
def test_the_older_copy_keeps_the_memory_of_past_moves_it_does_not_understand(
    tmp_path: Path, registry_invariants: RegistryWatch
) -> None:
    """An older copy of the toolkit from a live tree doesn't understand the list — nor erase it.

    There are about twenty copies, nothing synchronizes them, and the older copy's delivery hook
    rewrites the claim file IN FULL on every turn of the tab. Were it to throw the unfamiliar field
    away, the memory of the takeover would die on the very first turn, and the abandoned record of
    the old folder would become the leader again.
    """
    registry_invariants.waive(
        "the invariant 'an address has a leading record': the stream moved, released and the "
        "folder was taken for the next one — what is checked is that an older copy's turn does "
        "not erase the memory of the takeover"
    )
    board = tmp_path / "board.jsonl"
    common = tmp_path / "common"
    tree = tmp_path / "tree"
    claim(board, common, "wave9", "3", "-StreamName", "Move")
    patch_claim(board, common, claimed_at=hours_ago(3))
    claim(board, tree, "wave9", "3", "-StreamName", "Move", "-TakeOver")
    patch_claim(board, tree, claimed_at=hours_ago(2), taken_at=hours_ago(2))
    assert release(board, tree).returncode == 0, "releasing the moved stream failed"
    claim(board, tree, "wave9", "8", "-StreamName", "Next")
    old = older_copy(tmp_path)

    walked = older_deliver(old, board, tree, "old")

    assert walked.returncode == 0, f"the old delivery hook fell over: {walked.stderr!r}"
    kept = claim_of(board, tree, only_open=True).fields.get(PAST_TAKEOVERS_FIELD)
    assert isinstance(kept, list) and kept, (
        f"the older copy erased the memory of past takeovers: {kept!r}"
    )
    denied = tool(
        board, "-Mode", "Add", "-To", "wave9/3", "-Title", "after the older copy", cwd=common
    )
    assert denied.returncode != 0, (
        f"after the older copy's turn the ghost runs the address again: {denied.stdout!r}"
    )


@needs_pwsh
def test_the_invariant_never_calls_a_lawful_move_a_circle(
    tmp_path: Path, registry_invariants: RegistryWatch
) -> None:
    """Silencing every record of an address is NOT a circle — the watch must name the scene right.

    A folder took the address and then took on the next stream: its record is about a different
    address now, and the old one is left with a single silenced record. The old condition
    ("everything is silenced") did once really mean a circle — only a neighbour on the same address
    could silence an address's last record. With the memory of takeovers a record of ANOTHER address
    silences it, and the assertion started shouting "the takeover goes in a circle" at the most
    common lawful scene, the very one the fix was made for. The fifth assertion speaks about it.
    """
    registry_invariants.waive(
        "the registry is assembled by hand: the address really does have no leader left — what is "
        "checked is exactly the name the watch gives this scene"
    )
    board = tmp_path / "board.jsonl"
    folder = registry_dir(board)
    put_claim(folder, "former", **open_claim("d:/first", wave="wave9", stream="3"))
    put_claim(
        folder,
        "taker",
        **open_claim(
            "d:/second",
            wave="wave9",
            stream="9",
            past_takeovers=[
                {
                    "wave": "wave9",
                    "stream": "3",
                    TAKEN_FROM_FIELD: "d:/first",
                    TAKEN_AT_FIELD: hours_ago(2),
                }
            ],
        ),
    )

    faults = registry_faults(folder)

    assert not [fault for fault in faults if "in a circle" in fault], (
        f"a lawful takeover was called a circle — the watch shouts at the scene it was made for: "
        f"{faults}"
    )
    assert any("has no leading record left" in fault for fault in faults), (
        f"the scene where the address was left with no leader went by in silence: {faults}"
    )


@needs_pwsh
def test_the_answer_names_the_folder_where_the_address_really_went(
    tmp_path: Path, registry_invariants: RegistryWatch
) -> None:
    """The victim is told the END of the chain of takeovers, not the middle folder.

    The chain A→B→C is lawful, and the middle folder may since have taken on the next stream. The
    answer to "where did the address go" used to break off at the very first link whose record
    changed address — that is, exactly where the memory of takeovers was needed. A human was sent to
    a folder that holds nothing about that address.
    """
    registry_invariants.waive(
        "the invariant 'an address has a leading record': the stream moved along a chain and ended "
        "there — what is checked is which folder the victim is told about"
    )
    board = tmp_path / "board.jsonl"
    first = tmp_path / "first"
    second = tmp_path / "second"
    third = tmp_path / "third"
    claim(board, first, "wave9", "3", "-StreamName", "Chain")
    patch_claim(board, first, claimed_at=hours_ago(5))
    claim(board, second, "wave9", "3", "-StreamName", "Chain", "-TakeOver")
    patch_claim(board, second, claimed_at=hours_ago(4), taken_at=hours_ago(4))
    claim(board, third, "wave9", "3", "-StreamName", "Chain", "-TakeOver")
    patch_claim(board, third, claimed_at=hours_ago(3), taken_at=hours_ago(3))
    # The middle folder took on the next stream; the last one honestly released its own.
    claim(board, second, "wave9", "9", "-StreamName", "Next")
    assert release(board, third).returncode == 0, "releasing the chain's last folder failed"

    given = release(board, first).stdout

    assert folder_key(str(third)) in folder_key(given), (
        f"the end of the chain of takeovers isn't named — nowhere to go and sort it out: {given!r}"
    )
    assert folder_key(str(second)) not in folder_key(given), (
        f"the victim is sent to the middle folder, which holds nothing about the address: {given!r}"
    )


@needs_pwsh
def test_a_dead_end_is_never_printed_as_the_way_out(
    tmp_path: Path, registry_invariants: RegistryWatch
) -> None:
    """The take-over key is advised only where it has someone to take the address from.

    A neighbouring folder took the address and finished the stream there — the address has no
    leading record left. Both release and the delivery hook used to advise the victim to take the
    address back with the take-over key, and the key answered "wasn't needed: no other folder's
    claim runs the address". The tab went round in circles carrying out the one way out printed for
    it — and a printed way out has to work.
    """
    registry_invariants.waive(
        "the invariant 'an address has a leading record': the stream moved and ended there — what "
        "is checked is exactly that the truth is told about this dead end"
    )
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "mine"
    rival = tmp_path / "rival"
    claim(board, mine, "wave9", "3", "-StreamName", "Move")
    patch_claim(board, mine, claimed_at=hours_ago(4))
    claim(board, rival, "wave9", "3", "-StreamName", "Move", "-TakeOver")
    patch_claim(board, rival, claimed_at=hours_ago(2), taken_at=hours_ago(2))
    assert release(board, rival).returncode == 0, "releasing the moved stream failed"

    given = release(board, mine).stdout
    walked = context_text(run_deliver(board, mine, "Start", "victim"))

    assert "-TakeOver" not in given, (
        f"release advises a key that has no one to take the address from: {given!r}"
    )
    assert "nothing to take the address back from" in given, (
        f"release stays silent about there being no one to take the address from: {given!r}"
    )
    assert "-TakeOver" not in walked, (
        f"the delivery hook advises a key with no one to take the address from: {walked!r}"
    )
    assert "under a free number" in walked, (
        f"the delivery hook printed no working way out for the tab: {walked!r}"
    )


@needs_pwsh
def test_a_forgotten_move_is_named_aloud_when_the_memory_overflows(tmp_path: Path) -> None:
    """A takeover forgotten to the memory limit is named ALOUD, not lost in silence.

    With every dropped edge the abandoned record of the old folder becomes the leader on that
    address again, and neither the display, nor intake, nor the delivery hook will say a word about
    it. The scene is practically unreachable (it takes a twenty-first takeover by one folder), but
    being unreachable is no reason to stay silent.
    """
    board = tmp_path / "board.jsonl"
    here = tmp_path / "folder"
    old_moves = [
        {
            "wave": "wave9",
            "stream": str(number),
            TAKEN_FROM_FIELD: f"d:/folder-{number}",
            TAKEN_AT_FIELD: hours_ago(100 - number),
        }
        for number in range(1, 26)
    ]
    put_claim(
        registry_dir(board),
        "folder",
        **open_claim(
            str(here),
            wave="wave9",
            stream="26",
            state="released",
            claimed_at=hours_ago(80),
            past_takeovers=old_moves,
        ),
    )

    out = claim(board, here, "wave9", "30", "-StreamName", "Next")

    loud = [text for text in out.splitlines() if text.startswith("‼️")]
    assert any("The takeover memory is full" in text for text in loud), (
        f"the forgotten takeover was lost in silence — nobody said a word about it: {out!r}"
    )
    assert "wave9/1" in out and "folder-1" in out, (
        f"the forgotten takeover isn't named: neither address nor the folder it left: {out!r}"
    )


# ─── The commit guard: an unannounced stream is stopped before its work lands ─────────────────────

CLAIM_GUARD = HOOKS_DIR / "guard-claim-before-publish.ps1"


def guard_call(
    board: Path,
    cwd: Path,
    command: str,
    session: str = "s-guard",
    valve: bool = False,
    agent: str = "",
) -> subprocess.CompletedProcess[str]:
    """Runs the commit guard the way the harness does: the call arrives as JSON on stdin.

    `agent` — the call comes from a subagent: the host then adds the subagent's id to the call, and
    `session` stays the id of the tab that launched it.
    """
    assert pwsh
    env = dict(os.environ)
    # ‼️ The valve is cleared explicitly, not merely left unset: set in the environment of whoever
    # runs the suite, it would silence the guard everywhere — and every check below would pass on an
    # empty answer while proving nothing at all.
    env.pop("PARALLEL_STREAMS_ALLOW_UNCLAIMED", None)
    if valve:
        env["PARALLEL_STREAMS_ALLOW_UNCLAIMED"] = "1"
    cwd.mkdir(parents=True, exist_ok=True)
    call: dict[str, object] = {
        "session_id": session,
        "cwd": str(cwd),
        "tool_input": {"command": command},
    }
    if agent:
        call["agent_id"] = agent
        call["agent_type"] = "general-purpose"
    return subprocess.run(
        [pwsh, "-NoProfile", "-File", str(CLAIM_GUARD), "-BoardPath", str(board)],
        input=json.dumps(call),
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(cwd),
        env=env,
        timeout=60,
    )


def refusal(
    board: Path,
    cwd: Path,
    command: str,
    valve: bool = False,
    session: str = "s-guard",
    agent: str = "",
) -> str:
    """The refusal text, or an empty string when the guard let the call through.

    A guard that trips must never turn into a project that cannot commit, so a non-zero exit code is
    a defect in itself — it is checked here rather than in each caller.
    """
    done = guard_call(board, cwd, command, session=session, valve=valve, agent=agent)
    assert done.returncode == 0, (
        f"the guard exited non-zero — it would break the call: {done.stderr}"
    )
    text = done.stdout.strip()
    if not text:
        return ""
    answer = json.loads(text)["hookSpecificOutput"]
    assert answer["permissionDecision"] == "deny", f"an answer that is not a refusal: {answer}"
    return str(answer["permissionDecisionReason"])


@needs_pwsh
def test_a_commit_from_an_unannounced_stream_is_refused(tmp_path: Path) -> None:
    """An unannounced stream is stopped at the commit — and handed the line that fixes it.

    Announcing is what makes a session reachable at all. Skip it, and the session is invisible: a
    neighbour has nowhere to send a finding, its tasks show as unowned, and a neighbour asking who
    owns them is told nobody does. It cannot be reminded either — there is nothing to send a
    reminder to. The commit is the first moment the omission stops being that session's private
    business.
    """
    board = tmp_path / "board.jsonl"
    silent = tmp_path / "wave9-silent"

    said = refusal(board, silent, 'git commit -m "the work"')

    assert said, (
        "the commit from an unannounced stream went through — nobody outside knows it exists"
    )
    assert "-Mode Claim" in said, (
        f"the refusal does not hand back the command that fixes it: {said!r}"
    )
    assert "PARALLEL_STREAMS_ALLOW_UNCLAIMED" in said, (
        f"the refusal does not name the deliberate way past it: {said!r}"
    )


@needs_pwsh
def test_an_announced_stream_commits_freely(tmp_path: Path) -> None:
    """The stream announced itself — the guard has nothing to say, on any publishing command.

    Silence is ambiguous here: a guard that died looks exactly the same. So the same folder is
    checked in both states — before announcing it refuses, after announcing it keeps quiet.
    """
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "wave9-announced"
    assert refusal(board, mine, "git commit -m x"), "the guard was mute before the announcement too"

    claim(board, mine, "wave9", "4", "-StreamName", "Intake")

    for command in ('git commit -m "the work"', "git push -u origin HEAD", "gh pr create --fill"):
        assert refusal(board, mine, command) == "", (
            f"an announced stream was refused the command {command!r}"
        )


@needs_pwsh
@pytest.mark.parametrize(
    "command",
    ["git status", "git log --oneline -5", "ls -la", "pytest -q", "git switch -c feat/next"],
)
def test_the_guard_minds_only_the_commands_that_publish(tmp_path: Path, command: str) -> None:
    """Everything short of publishing is none of the guard's business — it runs before every call.

    Local work is reversible and private; a refusal there would be pure noise on a hook that fires
    on every single shell command in the session.
    """
    board = tmp_path / "board.jsonl"
    silent = tmp_path / "wave9-local"

    assert refusal(board, silent, command) == "", f"the guard got in the way of {command!r}"
    assert refusal(board, silent, "git commit -m x"), (
        "the guard is mute on the commit as well — then its silence above proves nothing"
    )


@needs_pwsh
@pytest.mark.parametrize(
    "command",
    [
        "git merge --no-ff --no-commit origin/main",
        "git merge --no-commit origin/main",
        'git merge -m "fold the push notes in" origin/main',
        "git log --grep commit",
        "git -C D:/some/repo log --grep push",
        "git stash push -m x",
        "git commit-treeish",
    ],
)
def test_a_word_in_a_flag_or_an_argument_is_not_a_publishing_command(
    tmp_path: Path, command: str
) -> None:
    """`commit` and `push` publish only as the git subcommand, never as a flag or an argument.

    A merge is outside the guard on purpose (it moves work that already exists), yet
    `git merge --no-commit` was refused as a commit because the word was looked for anywhere after
    `git` on the line. `git log --grep commit` and `git stash push` failed the same way.
    """
    board = tmp_path / "board.jsonl"
    silent = tmp_path / "wave9-flags"

    assert refusal(board, silent, command) == "", f"the guard refused a non-publishing {command!r}"
    assert refusal(board, silent, "git commit -m x"), (
        "the guard is mute on the commit as well — then its silence above proves nothing"
    )


# Every shape of a publishing command the guard must refuse. The installer's tests take the same list:
# the bash check the installer puts in front of the guard has to hand every one of them to the guard.
PUBLISHING_SHAPES = [
    "git commit -m x",
    "git commit -F message.txt",
    'git -C "D:\\path with spaces" commit -F x',
    "git -C D:/some/repo commit -m x",
    'git -c user.name="A B" commit -m x',
    "git --no-pager commit -m x",
    "git --git-dir=.git --work-tree . commit -m x",
    "git --git-dir .git push",
    "git push",
    "git push -u origin feat/next",
    "git add a && git commit -m b",
    "cd x; git push",
    "git add .\ngit commit -m x",
    "git status | git push",
    'pwsh -c "git commit -m x"',
    "bash -c 'git push'",
    "sudo git push",
    '"C:\\Program Files\\Git\\bin\\git.exe" commit -m x',
    "git commit-tree abc123",
    "git -c alias.ship=push ship",
    "gh pr create --fill",
]


@needs_pwsh
@pytest.mark.parametrize("command", PUBLISHING_SHAPES)
def test_every_shape_of_a_publishing_command_is_still_refused(tmp_path: Path, command: str) -> None:
    """Tightening the match to the subcommand lets none of the old catches through.

    Global options before the subcommand, a chain of commands, a shell wrapper, the plumbing
    `commit-tree` and an alias made on the spot all stay refused, exactly as the broad match refused
    them.
    """
    board = tmp_path / "board.jsonl"
    silent = tmp_path / "wave9-shapes"

    assert refusal(board, silent, command), f"the guard let the publishing {command!r} through"


@needs_pwsh
def test_the_valve_lets_a_deliberate_commit_through(tmp_path: Path) -> None:
    """The deliberate exception works — the guard cannot tell every non-stream apart from a stream.

    Fixing the channel itself, a bulk chore: in each of those there is no stream to announce, and
    without a way past it the kit would be refusing work it has no business refusing. (The
    repository's main folder needs no valve: the guard steps aside there by itself.)
    """
    board = tmp_path / "board.jsonl"
    silent = tmp_path / "wave9-deliberate"
    assert refusal(board, silent, "git commit -m x"), "there is nothing for the valve to lift"

    assert refusal(board, silent, "git commit -m x", valve=True) == "", (
        "the deliberate exception does not work — the kit refuses work it has no business refusing"
    )


@needs_pwsh
def test_a_released_stream_is_told_its_address_leads_nowhere(tmp_path: Path) -> None:
    """A released stream gets its own refusal: from the outside it no longer exists.

    Nothing leads the address any more — a finding sent to it is refused at intake, and the tasks it
    was running show as unowned again. Committing on afterwards leaves work behind an address nobody
    can reach, so the way out has to be one that actually works: take the address back, or take a
    free number.
    """
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "wave9-finished"
    claim(board, mine, "wave9", "7", "-StreamName", "Wrapping up")
    done = release(board, mine)
    assert done.returncode == 0, done.stderr

    said = refusal(board, mine, 'git commit -m "one more thing"')

    assert said, "a commit from a released stream went through as if the stream were still running"
    assert "wave9/7" in said, f"the refusal does not name which address is gone: {said!r}"
    assert "-TakeOver" in said, f"the refusal does not offer taking the address back: {said!r}"


@needs_pwsh
def test_the_guard_stays_out_of_the_way_when_it_cannot_answer(tmp_path: Path) -> None:
    """A registry that cannot be read leaves the guard silent — never a project that cannot commit.

    The kit installs itself into someone else's project, where its own trouble may not turn into
    work that has stopped. The check goes through the same path a real failure would: the registry
    folder is replaced by a FILE, so every attempt to read claims fails outright.
    """
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "wave9-broken"
    claim(board, mine, "wave9", "9", "-StreamName", "Probe")
    registry = registry_dir(board)
    shutil.rmtree(registry)
    registry.write_text("not a folder at all\n", encoding="utf-8")

    done = guard_call(board, mine, 'git commit -m "the work"')

    assert done.returncode == 0, (
        f"the guard broke the call instead of staying out of the way: {done.stderr}"
    )
    assert done.stdout.strip() == "", (
        f"an unreadable registry turned into a refusal — the project cannot commit: {done.stdout!r}"
    )


@needs_pwsh
def test_a_subagent_commits_under_the_stream_of_the_tab_that_launched_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A subagent in a worktree of its own commits under the stream its tab announced.

    A tab hands each task to an implementation subagent, and the host may give that subagent a
    worktree of its own. Nothing was announced from that folder, and nothing should be: an
    announcement there opens a second stream that nobody runs once the subagent is done, or — with
    the stream's own address and `-TakeOver` — moves the tab's stream away from the tab. What ties
    the subagent to its stream is the session: the host names the tab's session in every call the
    subagent makes, and the tab's claim records the session it was announced from.

    Silence is ambiguous, so the same folder is checked around it: before the tab announces, and on a
    call that is not a subagent's at all, the guard still refuses. And letting the subagent through
    leaves the registry exactly as it was: the tab's claim is neither moved nor touched.
    """
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "wave9-tab"
    worker = tmp_path / "agent-a1b2c3"
    assert refusal(board, worker, "git commit -m x", session="sess-tab", agent="a1b2c3"), (
        "a subagent committed before its tab announced anything"
    )

    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-tab")
    claim(board, tab, "wave9", "4", "-StreamName", "Intake")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    before = read_registry(registry_dir(board))

    for command in ('git commit -m "the work"', "git push -u origin HEAD", "gh pr create --fill"):
        assert refusal(board, worker, command, session="sess-tab", agent="a1b2c3") == "", (
            f"a subagent of the announced tab was refused {command!r} in its own worktree"
        )
    assert read_registry(registry_dir(board)) == before, (
        "letting the subagent through changed the registry — the tab's claim must stay as announced"
    )
    assert refusal(board, worker, "git commit -m x", session="sess-tab"), (
        "the tab itself committed from a folder it never announced — only its subagents may"
    )


@needs_pwsh
def test_a_subagent_of_another_tab_is_refused_while_a_neighbour_runs_its_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the tab that launched the subagent counts — a live neighbour's stream lends it nothing.

    Two tabs work side by side, and only one of them announced. A subagent of the other may not
    commit under the neighbour's stream: its work would show as the neighbour's, and a finding about
    it would go to a tab that never saw it. The refusal tells the subagent what helps — hand the work
    back to the tab that launched it — and does not offer the lines that fix a tab: announcing, or
    taking an address over, from the subagent's folder is exactly what must not happen.
    """
    board = tmp_path / "board.jsonl"
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-neighbour")
    claim(board, tmp_path / "wave9-neighbour", "wave9", "5", "-StreamName", "Showcases")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")

    said = refusal(
        board,
        tmp_path / "agent-d4e5f6",
        'git commit -m "the work"',
        session="sess-mine",
        agent="d4e5f6",
    )

    assert said, "a subagent committed under the stream of a tab that did not launch it"
    assert "subagent" in said, f"the refusal does not tell the subagent it is the case: {said!r}"
    assert "-TakeOver" not in said, (
        f"the refusal offers a subagent to take the address over from its folder: {said!r}"
    )
    assert "PARALLEL_STREAMS_ALLOW_UNCLAIMED" in said, (
        f"the refusal does not name the deliberate way past it: {said!r}"
    )


@needs_pwsh
@pytest.mark.parametrize("how", ["released", "without a session"])
def test_a_subagent_is_refused_when_its_tab_runs_no_open_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """The tab's stream is released, or was announced without a session — its subagents stop too.

    Released, the stream has nobody leading its address: work committed under it is out of anyone's
    reach, the same as the tab's own commit would be. Announced without a session (by hand from a
    terminal, by a client that does not name it), the claim has nothing to compare a subagent's call
    with — and guessing which tab launched it is exactly the misattribution the rule exists to avoid.
    """
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "wave9-tab"
    worker = tmp_path / "agent-0f9e8d"
    if how == "released":
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-tab")
    claim(board, tab, "wave9", "7", "-StreamName", "Wrapping up")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    if how == "released":
        assert (
            refusal(board, worker, "git commit -m x", session="sess-tab", agent="0f9e8d") == ""
        ), "the subagent was refused while its tab's stream was still open"
        done = release(board, tab)
        assert done.returncode == 0, done.stderr

    said = refusal(
        board, worker, 'git commit -m "one more thing"', session="sess-tab", agent="0f9e8d"
    )

    assert said, f"a subagent committed under a tab whose stream is {how}"
    assert "subagent" in said, f"the refusal does not tell the subagent it is the case: {said!r}"


@needs_pwsh
@needs_git
@pytest.mark.parametrize("place", ["the main folder", "a subfolder of the main folder"])
def test_the_main_folder_is_no_stream_and_commits_unannounced(tmp_path: Path, place: str) -> None:
    """The repository's main folder commits without a claim — it is not a stream.

    Streams run in linked worktrees, one each; the main folder is where the person sits and many tabs
    live at once, and the rest of the kit already treats it as no stream. Refused there, a tab had
    one way out it could take mid-session — announcing a stream from the main folder only to get
    past the refusal. A subagent working in the main folder commits as the main folder does.

    Silence is ambiguous, so the linked worktree of the same repository — nested inside the main
    folder, where the kit puts its worktrees — is refused the same commit: the silence above belongs
    to the main folder, not to a mute guard.
    """
    board = tmp_path / "board.jsonl"
    home = stub_project(tmp_path, "home", profile_text())
    tree = stream_worktree(home)
    where = home if place == "the main folder" else home / "src" / "deep"

    for command in ('git commit -m "the work"', "git push -u origin HEAD", "gh pr create --fill"):
        assert refusal(board, where, command) == "", (
            f"{place} was refused {command!r} as an unannounced stream — it is not a stream"
        )
    assert refusal(board, where, "git commit -m x", session="sess-tab", agent="a1b2c3") == "", (
        f"a subagent working in {place} was refused — it commits as the main folder does"
    )

    said = refusal(board, tree, 'git commit -m "the work"')
    assert "never announced itself" in said, (
        f"a linked worktree inside the main folder committed unannounced: {said!r}"
    )


@needs_pwsh
@needs_git
def test_a_released_claim_in_the_main_folder_no_longer_blocks_its_commits(tmp_path: Path) -> None:
    """A stream announced from the main folder and released leaves the folder committing freely.

    The failure seen in a live project: a tab announced a stream from the main folder only to get
    past the guard, released it minutes later — and from then on every commit from the main folder
    was refused as a stream "no longer run", with the valve, an environment variable a session cannot
    give its own hooks mid-session, as the only way out.

    Silence is ambiguous, so a stream released in a linked worktree of the same repository is still
    refused, with its address and the way to take it back.
    """
    board = tmp_path / "board.jsonl"
    home = stub_project(tmp_path, "home", profile_text())
    tree = stream_worktree(home)
    claim(board, home, "wave9", "1", "-StreamName", "Get past the guard")
    done = release(board, home)
    assert done.returncode == 0, done.stderr

    assert refusal(board, home, 'git commit -m "the work"') == "", (
        "the main folder was refused its commit for a released stream announced from it"
    )

    claim(board, tree, "wave9", "2", "-StreamName", "Wrapping up")
    done = release(board, tree)
    assert done.returncode == 0, done.stderr
    said = refusal(board, tree, 'git commit -m "one more thing"')
    assert "wave9/2" in said and "-TakeOver" in said, (
        f"a released stream in a linked worktree committed on, or was not told its address: {said!r}"
    )


@needs_pwsh
@needs_git
def test_a_worktree_inside_the_main_folder_is_judged_by_its_own_tree(tmp_path: Path) -> None:
    """A worktree lies inside the main folder on disk, yet it is a stream — and so is every folder below it.

    The kit puts worktrees at `.claude/worktrees/<name>`, under the main folder. Judged by path,
    every one of them would count as a subfolder of the main folder, and every stream would commit
    unannounced. Each folder is judged by the tree git finds for it. Silence is ambiguous, so the
    main folder around them lets the same commit through.
    """
    board = tmp_path / "board.jsonl"
    home = stub_project(tmp_path, "home", profile_text())
    tree = stream_worktree(home)

    for where in (tree, tree / "src" / "deep"):
        said = refusal(board, where, 'git commit -m "the work"')
        assert "never announced itself" in said, (
            f"{where.relative_to(home).as_posix()} committed unannounced — a worktree inside the "
            f"main folder was taken for the main folder: {said!r}"
        )
    assert refusal(board, home, 'git commit -m "the work"') == "", (
        "the main folder around the worktree was refused — the refusals above prove nothing"
    )


# A project that takes contributions from people working in their own copy (a fork) names its home
# repository in the profile. The section is written the way a person writes it: prose around, a list
# marker, backticks, a letter case of its own.
HOME_PROFILE = (
    "# Profile\n\n"
    "## Home\n\n"
    "The repository this project lives in; contributors send pull requests from their own forks.\n\n"
    "- `Keeper/Project`\n\n"
    "## Tests\n\n"
    "`pytest`\n"
)
HOME_ORIGIN = "https://github.com/keeper/project.git"
FORK_ORIGIN = "git@github.com:someone/project.git"


def home_profile(entry: str) -> str:
    """A profile whose `## Home` holds one hand-written line."""
    return f"# Profile\n\n## Home\n\n{entry}\n\n## Tests\n\n`pytest`\n"


@pytest.fixture
def machine_git_settings_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every git call in the check sees only what the check itself set up.

    `git remote get-url` applies the machine's `url.<base>.insteadOf`: on a machine that sends
    github.com through a mirror, a clone of the home repository would read as somewhere else, and a
    check would fail — or pass — for a reason that is not in it. An empty global file and no system
    file take the machine out of it; the clone's own settings, which some checks set on purpose, stay.
    """
    empty = tmp_path / "gitconfig-empty"
    empty.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


ISOLATED_GIT = pytest.mark.usefixtures("machine_git_settings_ignored")


def clone_with_origin(
    root: Path, name: str, origin: str | None, profile: str = HOME_PROFILE
) -> Path:
    """A clone stand-in: a repository carrying the project's profile, with the given origin (or none)."""
    project = stub_project(root, name, profile)
    if origin is not None:
        git(project, "remote", "add", "origin", origin)
    return project


def clone_tree(root: Path, name: str, origin: str | None, profile: str = HOME_PROFILE) -> Path:
    """A clone stand-in as the commit guard is asked about it: from a linked worktree of the clone.

    The guard steps aside in the repository's main folder whatever its origin — the main folder is
    not a stream — so how it tells home from a fork is checked where streams run. The worktree shares
    the clone's settings: `git remote` run in it changes the clone's origin.
    """
    return stream_worktree(clone_with_origin(root, name, origin, profile))


@needs_pwsh
@ISOLATED_GIT
@pytest.mark.parametrize(
    "origin",
    [
        "https://github.com/someone/project.git",
        "git@github.com:someone/project.git",
        "ssh://git@github.com/someone/project",
    ],
)
def test_the_guard_steps_aside_in_a_clone_of_a_fork(tmp_path: Path, origin: str) -> None:
    """A clone of a contributor's fork commits without announcing — the board is not theirs.

    The wave board lives in the home repository's folders: a fork clone has none and should have
    none. Refusing every commit there leaves the contributor one answer — setting the valve by hand,
    every session. Silence is ambiguous, so the same clone is then pointed back at home: the guard
    must speak up there, or the silence above proves nothing.
    """
    board = tmp_path / "board.jsonl"
    fork = clone_tree(tmp_path, "fork-clone", origin)

    for command in ('git commit -m "the work"', "git push -u origin HEAD", "gh pr create --fill"):
        assert refusal(board, fork, command) == "", (
            f"a clone of a fork ({origin}) was refused {command!r} — the board is not theirs"
        )

    git(fork, "remote", "set-url", "origin", HOME_ORIGIN)
    assert refusal(board, fork, 'git commit -m "the work"'), (
        "the guard is mute in a clone of the home repository too — then its silence above proves nothing"
    )


@needs_pwsh
@ISOLATED_GIT
@pytest.mark.parametrize(
    "origin",
    [
        "https://github.com/Keeper/Project.git",
        "https://github.com/keeper/project/",
        "https://contributor@github.com/keeper/project",
        "git@github.com:keeper/project.git",
        "ssh://git@github.com:22/Keeper/Project.git",
    ],
)
def test_a_clone_of_the_home_repository_is_still_refused(tmp_path: Path, origin: str) -> None:
    """Home is home whichever way it is reached — https or ssh, any case, `.git` or not.

    The same repository is cloned over https by one person and over ssh by another. Let one form slip
    past the comparison, and the guard would stand aside in the very repository it exists for — a
    silence indistinguishable from "every stream announced itself".
    """
    board = tmp_path / "board.jsonl"
    home = clone_tree(tmp_path, "home-clone", origin)

    said = refusal(board, home, 'git commit -m "the work"')

    assert said, f"a clone of the home repository ({origin}) committed without announcing"
    assert "-Mode Claim" in said, f"the refusal is not the usual one: {said!r}"


@needs_pwsh
@ISOLATED_GIT
def test_a_home_address_with_an_encoded_character_still_counts(tmp_path: Path) -> None:
    """Azure DevOps writes a space in a project name as `%20`; such a home is still home.

    Let the encoded character fail the address check, and the section could never name this home:
    the line would be dropped, the clone ruled foreign, and the guard would stand aside where it is
    needed — with nothing the owner could write to bring it back.
    """
    board = tmp_path / "board.jsonl"
    address = "https://dev.azure.com/keeper/my%20project/_git/repo"
    profile = f"# Profile\n\n## Home\n\n- {address}\n"
    home = clone_tree(tmp_path, "home-clone", address, profile=profile)
    fork = clone_tree(
        tmp_path,
        "fork-clone",
        "https://dev.azure.com/someone/my%20project/_git/repo",
        profile=profile,
    )

    said = refusal(board, home, 'git commit -m "the work"')

    assert said, "a home whose address carries an encoded space committed without announcing"
    assert "-Mode Claim" in said, f"the refusal is not the usual one: {said!r}"
    # A dropped line reads as "no section", and home is refused then too; only the fork tells the two
    # apart — it is let through only when the line counted.
    assert refusal(board, fork, 'git commit -m "the work"') == "", (
        "the encoded address was dropped from the section: a clone of a fork is refused as if no home were named"
    )


@needs_pwsh
@ISOLATED_GIT
@pytest.mark.parametrize(
    "origin",
    [
        "git@github-work:keeper/project.git",
        "ssh://git@ssh.github.com:443/keeper/project.git",
        "https://www.github.com/keeper/project",
    ],
    ids=["ssh-host-alias", "ssh-over-443", "www"],
)
def test_a_home_address_with_the_host_in_front_still_meets_home_by_another_host(
    tmp_path: Path, origin: str
) -> None:
    """`github.com/keeper/project` in `## Home` is home however the host is spelt in origin.

    Someone with two GitHub accounts reaches home through an ssh host alias; behind a firewall it is
    `ssh.github.com:443`; a browser hands out `www.`. Compared by the exact host, each of those read
    as somewhere else, and the guard stood aside in the home repository. The fork beside it is let
    through, so the refusal at home comes from the section, not from a line nobody read.
    """
    board = tmp_path / "board.jsonl"
    profile = home_profile("- github.com/keeper/project")
    home = clone_tree(tmp_path, "home-clone", origin, profile)
    fork = clone_tree(tmp_path, "fork-clone", origin.replace("keeper/", "someone/"), profile)

    said = refusal(board, home, 'git commit -m "the work"')

    assert said, (
        f"home reached as {origin} committed without announcing — the host in front was compared exactly"
    )
    assert "-Mode Claim" in said, f"the refusal is not the usual one: {said!r}"
    assert refusal(board, fork, 'git commit -m "the work"') == "", (
        f"a clone of a fork reached as {origin.replace('keeper/', 'someone/')} was refused — the line did not count"
    )


@needs_pwsh
@ISOLATED_GIT
def test_a_home_section_commented_out_above_the_real_one_does_not_take_its_place(
    tmp_path: Path,
) -> None:
    """An old `## Home` kept inside `<!-- -->` above the real one is no section — the real one counts.

    The first heading found wins. Read inside the note, the old address took the real section's
    place: home's origin matched nothing on that list, and the guard stood aside in the home
    repository. The fork beside it is let through, so the real section is the one that was read.
    """
    board = tmp_path / "board.jsonl"
    profile = (
        "# Profile\n\n"
        "<!--\n## Home\n\n- keeper/old-name\n-->\n\n"
        "## Home\n\n- keeper/project\n\n"
        "## Tests\n\n`pytest`\n"
    )
    home = clone_tree(tmp_path, "home-clone", HOME_ORIGIN, profile)
    fork = clone_tree(tmp_path, "fork-clone", FORK_ORIGIN, profile)

    said = refusal(board, home, 'git commit -m "the work"')

    assert said, (
        "the home clone committed without announcing — the commented-out section was read instead"
    )
    assert "-Mode Claim" in said, f"the refusal is not the usual one: {said!r}"
    assert refusal(board, fork, 'git commit -m "the work"') == "", (
        "a clone of a fork was refused — the real section below the note was not read"
    )


@needs_pwsh
@ISOLATED_GIT
def test_a_clone_with_no_origin_counts_as_home(tmp_path: Path) -> None:
    """No origin at all is a clear answer from git, not a failure to find out — and it means home.

    A fork is cloned from the fork, and `gh repo fork --clone` names it origin too: a fork clone with
    no origin hardly exists. A home repository with none does — its main remote named `upstream`, or
    nothing pushed anywhere yet — and silence there would lift the guard where it exists. Then an
    origin pointing at a fork is added, and the guard must step aside in the same folder: otherwise
    the refusal above came from a section nobody read.
    """
    board = tmp_path / "board.jsonl"
    bare = clone_tree(tmp_path, "no-origin", None)
    git(bare, "remote", "add", "upstream", HOME_ORIGIN)

    said = refusal(board, bare, 'git commit -m "the work"')
    assert said, (
        "a clone with no origin committed without announcing — the guard stood aside at home"
    )
    assert "-Mode Claim" in said, f"the refusal is not the usual one: {said!r}"

    git(bare, "remote", "add", "origin", FORK_ORIGIN)
    assert refusal(board, bare, 'git commit -m "the work"') == "", (
        "with origin pointing at a fork the guard still refused — the refusal above proves nothing"
    )


@needs_pwsh
@ISOLATED_GIT
def test_a_clone_whose_origin_does_not_read_is_left_alone(tmp_path: Path) -> None:
    """An origin naming no repository path — the guard cannot tell, and stays out of the way.

    That is its rule for anything it cannot find out, and it is kept apart from "no origin", which
    is an answer. Then origin is pointed home, and the guard must speak up in the same folder.
    """
    board = tmp_path / "board.jsonl"
    odd = clone_tree(tmp_path, "odd-origin", "https://example.com/")

    assert refusal(board, odd, 'git commit -m "the work"') == "", (
        "an origin that names no repository was taken for an answer — the guard refused on a guess"
    )

    git(odd, "remote", "set-url", "origin", HOME_ORIGIN)
    assert refusal(board, odd, 'git commit -m "the work"'), (
        "the guard stayed mute after origin pointed home — its silence above proves nothing"
    )


@needs_pwsh
@ISOLATED_GIT
def test_a_rewritten_origin_of_the_home_repository_is_still_refused(tmp_path: Path) -> None:
    """`insteadOf` sends home through a mirror with a path of its own — it is still home.

    `git remote get-url` answers with the rewritten address, and that alone would read as somewhere
    else. The address as written in the clone's settings is compared too, and either one matching is
    enough: the error falls toward a refusal, never toward silence at home.
    """
    board = tmp_path / "board.jsonl"
    home = clone_tree(tmp_path, "mirrored-home", HOME_ORIGIN)
    git(home, "config", "url.https://mirror.example/github/.insteadOf", "https://github.com/")
    resolved = subprocess.run(
        ["git", "remote", "get-url", "origin"],
        cwd=str(home),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert "mirror.example/github/keeper/project" in resolved.stdout, (
        f"git did not rewrite the address — this case checks nothing: {resolved.stdout!r} {resolved.stderr!r}"
    )

    said = refusal(board, home, 'git commit -m "the work"')

    assert said, "the home clone behind a mirror rewrite committed without announcing"
    assert "-Mode Claim" in said, f"the refusal is not the usual one: {said!r}"


@needs_pwsh
@ISOLATED_GIT
@pytest.mark.parametrize("form", ["native-path", "posix-path", "file-url", "relative-path"])
def test_a_clone_of_a_folder_on_disk_counts_as_home(tmp_path: Path, form: str) -> None:
    """origin is a folder on this disk (`git clone <folder>`) — guarded the way it was before the section.

    A path names no hosted repository, so nothing in `## Home` could ever match it, and standing
    aside there would lift the guard in a local copy of the home repository.
    """
    board = tmp_path / "board.jsonl"
    main_copy = tmp_path / "home-main"
    origin = {
        "native-path": str(main_copy),
        "posix-path": main_copy.as_posix(),
        "file-url": main_copy.as_uri(),
        "relative-path": "../home-main",
    }[form]
    local = clone_tree(tmp_path, "local-clone", origin)

    said = refusal(board, local, 'git commit -m "the work"')

    assert said, f"a clone whose origin is a folder on disk ({origin}) committed without announcing"
    assert "-Mode Claim" in said, f"the refusal is not the usual one: {said!r}"


# The home address written the way people write things by hand. Each of these once read as an
# address that no origin would ever match, and the guard stood aside in the home repository: quotes,
# bold, brackets, a trailing comma, the host in front, a branch or a tag after the name.
HOME_AS_WRITTEN = {
    "double-quotes": '- "keeper/project"',
    "single-quotes": "- 'keeper/project'",
    "bold": "- **keeper/project**",
    "italic-stars": "- *keeper/project*",
    "italic-underscores": "- _keeper/project_",
    "square-brackets": "- [keeper/project]",
    "parentheses": "- (keeper/project)",
    "trailing-comma": "- keeper/project,",
    "trailing-period": "- keeper/project.",
    "trailing-semicolon": "- keeper/project;",
    "host-in-front": "- github.com/keeper/project",
    "branch-after": "- keeper/project#main",
    "tag-after": "- keeper/project@v1",
}


@needs_pwsh
@ISOLATED_GIT
@pytest.mark.parametrize("entry", list(HOME_AS_WRITTEN.values()), ids=list(HOME_AS_WRITTEN))
def test_the_home_clone_is_refused_however_the_address_is_written(
    tmp_path: Path, entry: str
) -> None:
    """Whatever is written around the home address, the guard still stands in the home repository.

    Either the markup comes off and the address matches home, or the line does not read as an
    address at all and the section stays empty — both end in the usual refusal. What must never
    happen is the old way: the markup kept as part of an "address" no origin matches, and the guard
    standing aside at home in silence.
    """
    board = tmp_path / "board.jsonl"
    home = clone_tree(tmp_path, "home-clone", HOME_ORIGIN, home_profile(entry))

    said = refusal(board, home, 'git commit -m "the work"')

    assert said, f"the home clone committed without announcing with `## Home` written as {entry!r}"
    assert "-Mode Claim" in said, f"the refusal is not the usual one: {said!r}"


# Lines whose address must be read through the markup — numbered list items included.
HOME_READ_THROUGH = {
    "double-quotes": '- "keeper/project"',
    "bold": "- **keeper/project**",
    "parentheses": "- (keeper/project)",
    "trailing-comma": "- keeper/project,",
    "host-in-front": "- github.com/keeper/project",
    "numbered-period": "1. keeper/project",
    "numbered-parenthesis": "2) keeper/project",
    "quotes-inside-backticks": '- `"keeper/project"` — the home repository',
}


@needs_pwsh
@ISOLATED_GIT
@pytest.mark.parametrize("entry", list(HOME_READ_THROUGH.values()), ids=list(HOME_READ_THROUGH))
def test_the_address_is_read_through_the_markup_around_it(tmp_path: Path, entry: str) -> None:
    """The address under the markup is read — or the section would quietly do nothing at all.

    Taken for a non-address, the line would leave the section empty: the guard would go on refusing
    in the fork, and the contributor would not know why. So the fork commits freely, and the same
    clone pointed home is refused — silence alone proves nothing.
    """
    board = tmp_path / "board.jsonl"
    fork = clone_tree(tmp_path, "fork-clone", FORK_ORIGIN, home_profile(entry))

    assert refusal(board, fork, 'git commit -m "the work"') == "", (
        f"`## Home` written as {entry!r} was not read as the address — the fork is still refused"
    )

    git(fork, "remote", "set-url", "origin", HOME_ORIGIN)
    assert refusal(board, fork, 'git commit -m "the work"'), (
        f"with `## Home` written as {entry!r} the guard is mute at home too — its silence proves nothing"
    )


def scaffold_profile() -> str:
    """The profile scaffold the installer drops into a new project — its `## Home` is a placeholder."""
    return (COORDINATION_DIR / "templates" / "profile.md").read_text(encoding="utf-8")


@needs_pwsh
@ISOLATED_GIT
@pytest.mark.parametrize(
    "profile",
    [
        "# Profile\n\n## Tests\n\n`pytest`\n",
        "# Profile\n\n## Home\n\nNo address picked yet — `## Home` stays empty for now.\n",
        "# Profile\n\n## Home\n\n<!-- e.g. `owner/name` -->\n<owner/name>\n",
        "# Profile\n\n## Home\n\n<!-- e.g. `example/repo`\n     or `other/repo`\n",
        "# Profile\n\n## Plans\n\nThe section looks like this:\n\n```markdown\n## Home\n\n- `ex/ample`\n```\n",
        "# Profile\n\n## Plans\n\n~~~\n## Home\n\nex/ample\n~~~\n",
        "# Profile\n\n## Home\n\n- someone/project#main\n- someone/project@v1\n",
        "# Profile\n\n<!--\n## Home\n\n- keeper/project\n-->\n\n## Tests\n\n`pytest`\n",
        "scaffold",
    ],
    ids=[
        "no-section",
        "prose-only",
        "placeholders-only",
        "unclosed-note",
        "fenced-example",
        "tilde-fenced-example",
        "branch-and-tag-only",
        "section-commented-out",
        "installer-scaffold",
    ],
)
def test_without_a_home_address_every_clone_is_guarded_as_before(
    tmp_path: Path, profile: str
) -> None:
    """No home address in the profile — a clone of a fork is refused exactly as before.

    The new section only ever lifts the refusal where it is filled in. A placeholder, a note or a line
    of prose taken for an address would be the worst kind of failure: the section would count as
    filled, no origin would ever match it, and the guard would go silent in the home repository too.
    So would an example: the docs show `## Home` in a code block, and pasted with its fence it is
    still an example; a note left open runs to the end of the profile. A section switched off by
    wrapping it whole in `<!-- -->` is switched off. The installer's own scaffold is checked as it
    ships: it is the profile most projects start from.
    """
    board = tmp_path / "board.jsonl"
    text = scaffold_profile() if profile == "scaffold" else profile
    if profile == "scaffold":
        assert re.search(r"(?mi)^## Home\s*$", text), (
            "the scaffold no longer carries a `## Home` section — this case checks nothing"
        )
    fork = clone_tree(tmp_path, "fork-clone", FORK_ORIGIN, text)

    assert refusal(board, fork, 'git commit -m "the work"'), (
        "with no home address named, a clone of a fork went unguarded — the section switched on by itself"
    )


# The words the session-start line is recognised by.
STANDS_ASIDE = "stands aside in this clone"


@needs_pwsh
@ISOLATED_GIT
def test_session_start_says_where_the_guard_stands_aside(tmp_path: Path) -> None:
    """In a fork clone the session hears at its start that the commit guard stands aside — once.

    Standing aside is silent at the guard itself, and silence is ambiguous. One line at session start
    makes it visible, never on an ordinary turn: the context is resent on every turn. Checked first
    where the guard stands guard — the same clone pointed home — so the line is not printed always.
    """
    board = tmp_path / "board.jsonl"
    clone = clone_with_origin(tmp_path, "clone", HOME_ORIGIN)

    at_home = context_text(run_deliver(board, clone, "Start", "s-aside-home"))
    assert STANDS_ASIDE not in at_home, (
        f"the session at home was told the guard stands aside: {at_home!r}"
    )

    git(clone, "remote", "set-url", "origin", FORK_ORIGIN)
    told = context_text(run_deliver(board, clone, "Start", "s-aside-fork"))
    assert STANDS_ASIDE in told, f"the guard stands aside in the fork clone in silence: {told!r}"
    assert "github.com/someone/project" in told, f"the line does not name the origin: {told!r}"
    assert "keeper/project" in told, f"the line does not name the home the section holds: {told!r}"

    turn = context_text(run_deliver(board, clone, "Prompt", "s-aside-fork"))
    assert STANDS_ASIDE not in turn, (
        f"the line came back on an ordinary turn — it is for session start: {turn!r}"
    )


@needs_pwsh
@ISOLATED_GIT
@pytest.mark.parametrize(
    "entry", ["N/A", "TODO/TBD", "- and/or"], ids=["n-a", "todo-tbd", "and-or"]
)
def test_a_home_section_that_names_no_real_address_is_heard_about_at_home(
    tmp_path: Path, entry: str
) -> None:
    """`N/A` in `## Home` reads as an address by its shape — so the departure is made visible at home.

    Nothing in the line tells it from a real `owner/name`, and no origin will ever match it: the
    guard stands aside in the home repository too. That much is the known limit; what must not
    happen is that it goes unnoticed. The first session started at home is told, and names the
    origin, so the section gets fixed.
    """
    board = tmp_path / "board.jsonl"
    home = clone_with_origin(tmp_path, "home-clone", HOME_ORIGIN, home_profile(entry))

    told = context_text(run_deliver(board, home, "Start", "s-aside-na"))

    assert STANDS_ASIDE in told, (
        f"`## Home` holding {entry!r} lifts the guard at home in silence: {told!r}"
    )
    assert "github.com/keeper/project" in told, f"the line does not name the origin: {told!r}"


@needs_pwsh
@ISOLATED_GIT
def test_session_start_points_at_git_when_the_guard_stands_aside_without_reading_origin(
    tmp_path: Path,
) -> None:
    """origin could not be read — the line sends the person to git, not to a section that is right.

    The section names home correctly here; it is origin that does not read. "Fix the section" would
    send someone to correct a correct one, and on a git older than 2.30 a home with no origin reads
    this way too. The line says to check what git answers, and that the section is not the cause.
    """
    board = tmp_path / "board.jsonl"
    home = clone_with_origin(tmp_path, "home-clone", "https://example.com/")

    told = context_text(run_deliver(board, home, "Start", "s-aside-unread"))

    assert STANDS_ASIDE in told, (
        f"the guard stands aside without reading origin, in silence: {told!r}"
    )
    assert "git remote get-url origin" in told, f"the line does not point at git: {told!r}"
    assert "fix the section" not in told, (
        f"the line sends the person to fix a correct section: {told!r}"
    )


# ─── Tab name: which tab runs a stream ───────────────────────────────────────────────────────────
#
# The owner keeps dozens of tabs and names them by hand. The board knew a stream only by folder and
# branch, and "which tab runs it" had no answer — people hunted for it through every session
# transcript. Now a claim remembers its session, the delivery hook keeps a tab registry, and the name
# comes from the session transcript — exactly two service records, nothing more.
#
# The transcripts here are artificial and live in the check's own config directory (the
# `claude_config` fixture): the suite never touches the real one.

TAB_TITLES_LIB = COORDINATION_DIR / "lib" / "tab-titles.ps1"

TITLE_STAND = """#Requires -Version 7
param([string]$Lib, [string]$Sessions, [string]$CacheDir, [long]$Chunk = 0, [long]$Ceiling = 0, [switch]$Fresh, [switch]$RetryMiss)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
. $Lib
# Chunk and ceiling sizes are the mechanism's variables, overridden AFTER loading: that way the
# mechanism itself carries no "for tests only" lever.
if ($Chunk -gt 0) { $script:TabTitleChunkBytes = $Chunk }
if ($Ceiling -gt 0) { $script:TabTitleCeilingBytes = $Ceiling }
$answers = [ordered]@{}
foreach ($session in ($Sessions -split ';')) {
    $found = Get-SessionTitle -SessionId $session -CacheDir $CacheDir -Fresh:$Fresh -RetryMiss:$RetryMiss
    $answers[$session] = [ordered]@{ title = $found.Title; kind = $found.Kind }
}
$answers | ConvertTo-Json -Compress -Depth 3
"""


def ask_titles(
    tmp_path: Path,
    sessions: list[str],
    *,
    cache: Path | None = None,
    chunk: int = 0,
    ceiling: int = 0,
    fresh: bool = False,
    retry_miss: bool = False,
) -> dict[str, dict[str, str]]:
    """Asks the mechanism for names directly — one call per session, in one shell run.

    `fresh` — the way a session start and an announcement ask: the transcript is looked for again
    rather than taken from the cache.
    `retry_miss` — the way a session's first turns ask: the memory of a miss doesn't stop the search.
    """
    assert pwsh
    stand = tmp_path / "title-stand.ps1"
    if not stand.exists():
        stand.write_text(TITLE_STAND, encoding="utf-8")
    done = subprocess.run(
        [
            pwsh,
            "-NoProfile",
            "-File",
            str(stand),
            "-Lib",
            str(TAB_TITLES_LIB),
            "-Sessions",
            ";".join(sessions),
            "-CacheDir",
            str(cache or tmp_path / "title-cache"),
            "-Chunk",
            str(chunk),
            "-Ceiling",
            str(ceiling),
            *(["-Fresh"] if fresh else []),
            *(["-RetryMiss"] if retry_miss else []),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


LIB_STAND_HEAD = """#Requires -Version 7
param([string]$Lib, [string]$Arg)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
. $Lib
"""


def ask_lib(tmp_path: Path, name: str, body: str, arg: str = "") -> object:
    """Asks a mechanism function directly: a PowerShell body prints the answer as one line of JSON.

    Needed where the input can't be passed as a process argument: a lone half of a surrogate pair can't
    be encoded into arguments, so such strings are built inside the body itself.
    """
    assert pwsh
    stand = tmp_path / f"lib-stand-{name}.ps1"
    stand.write_text(LIB_STAND_HEAD + body, encoding="utf-8")
    done = subprocess.run(
        [pwsh, "-NoProfile", "-File", str(stand), "-Lib", str(TAB_TITLES_LIB), "-Arg", arg],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def deliver_payload(board: Path, cwd: Path, stage: str, payload: dict[str, object]) -> str:
    """The delivery hook with the host's full input: session id, the tab's folder, why the session started."""
    assert pwsh
    done = subprocess.run(
        [pwsh, "-NoProfile", "-File", str(DELIVER), "-Stage", stage, "-BoardPath", str(board)],
        input=json.dumps(payload, ensure_ascii=False),
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(cwd),
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def tabs_dir(board: Path) -> Path:
    return board.parent / "tabs"


def title_cache(board: Path, session: str) -> Path:
    return tabs_dir(board) / "cache" / f"{session}.txt"


def prompt_mark(board: Path, session: str) -> Path:
    return tabs_dir(board) / f"{session}.prompt"


def age(path: Path, seconds: float) -> None:
    """Moves a file's modification time into the past — so a check "lives through" minutes without waiting."""
    when = time.time() - seconds
    os.utime(path, (when, when))


def journal_path(config: Path, session: str, project: str = "D--probe-project") -> Path:
    """A session transcript where the mechanism looks for it: in one of the config's project folders."""
    folder = config / "projects" / project
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{session}.jsonl"


def custom_title(title: str, session: str) -> str:
    """A record of the name a person gave the tab — in the shape the host writes it."""
    return json.dumps(
        {"type": "custom-title", "customTitle": title, "sessionId": session}, ensure_ascii=False
    )


def ai_title(title: str, session: str) -> str:
    """An automatic name record. The field order differs on purpose: in live transcripts it drifts."""
    return json.dumps(
        {"sessionId": session, "type": "ai-title", "aiTitle": title}, ensure_ascii=False
    )


def talk(size: int) -> str:
    """A conversation line of roughly the given size in bytes — transcript filler."""
    return json.dumps(
        {"type": "user", "message": {"role": "user", "content": "ж" * max(1, size // 2)}},
        ensure_ascii=False,
    )


def talk_exact(size: int) -> str:
    """A conversation line of EXACTLY the given size in bytes, without a newline."""
    head = '{"type":"user","message":{"content":"'
    tail = '"}}'
    assert size > len(head) + len(tail)
    return head + "x" * (size - len(head) - len(tail)) + tail


def write_journal(path: Path, lines: list[str]) -> None:
    path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))


def tab_record(board: Path, session: str) -> dict[str, object]:
    return json.loads((board.parent / "tabs" / f"{session}.json").read_text(encoding="utf-8"))


@needs_pwsh
def test_the_tab_title_is_not_fooled_by_the_same_words_inside_the_conversation(
    tmp_path: Path, claude_config: Path
) -> None:
    """A name record is only a parsed top-level object of the right kind.

    The same words sit inside the conversation too: search output over a transcript, a discussion of
    the format, a tool result parsed into a structure. A text search would take any of them for a
    rename, and the tab would be called by a string from someone else's output.
    """
    write_journal(
        journal_path(claude_config, "trap-1"),
        [
            ai_title("Made up", "trap-1"),
            custom_title("О1-3-1", "trap-1"),
            talk(300),
            # The same record inside a conversation string: the quotes are escaped.
            json.dumps(
                {"type": "user", "message": {"content": custom_title("FALSE-in-string", "trap-1")}},
                ensure_ascii=False,
            ),
            # A nested object of the same kind — a tool result parsed into a structure.
            json.dumps(
                {
                    "type": "user",
                    "toolUseResult": json.loads(custom_title("FALSE-nested", "trap-1")),
                },
                ensure_ascii=False,
            ),
            # A name field on a record of another kind — with the record-kind word in quotes next to
            # it, as another field's value: the text pick lets it through, parsing must weed it out.
            json.dumps(
                {"type": "assistant", "note": "custom-title", "customTitle": "FALSE-other-kind"},
                ensure_ascii=False,
            ),
            # A torn record — doesn't parse at all.
            '{"type":"custom-title","customTitle":"FALSE-torn"',
            talk(300),
        ],
    )
    # A name that looks like a date stays a string, and control characters don't reach the listing.
    write_journal(journal_path(claude_config, "date-1"), [custom_title("2026-09-04", "date-1")])
    write_journal(
        journal_path(claude_config, "dirty-1"), [custom_title("О1\u202e-3\n-1  ", "dirty-1")]
    )

    answers = ask_titles(tmp_path, ["trap-1", "date-1", "dirty-1"])

    assert answers["trap-1"] == {"title": "О1-3-1", "kind": "custom"}, (
        f"the name was taken from conversation text, not from a name record: {answers['trap-1']}"
    )
    assert answers["date-1"] == {"title": "2026-09-04", "kind": "custom"}, (
        f"a name that looks like a date turned into something else: {answers['date-1']}"
    )
    assert answers["dirty-1"] == {"title": "О1 -3 -1", "kind": "custom"}, (
        f"control characters from the name would reach the listing line: {answers['dirty-1']}"
    )


@needs_pwsh
def test_a_title_far_behind_the_end_is_found_and_a_line_on_a_chunk_border_is_read_whole(
    tmp_path: Path, claude_config: Path
) -> None:
    """A name further than one chunk from the end is found, and a line on a chunk border isn't torn.

    Transcripts reach a hundred megabytes, and they have to be read backwards in chunks. A name record
    cut by a border would either be lost or parsed in half — and the tab would go nameless exactly
    when its name hadn't changed for a long time.
    """
    # Real sizes: more than a megabyte between the name and the end, and one line longer than a chunk.
    write_journal(
        journal_path(claude_config, "far-1"),
        [
            custom_title("Far away", "far-1"),
            talk(600_000),
            talk(1_500_000),
            *[talk(2_000) for _ in range(300)],
        ],
    )
    assert ask_titles(tmp_path, ["far-1"], cache=tmp_path / "cache-far")["far-1"] == {
        "title": "Far away",
        "kind": "custom",
    }, "a name further than one chunk from the end wasn't found"

    # A small chunk: the name record is placed so the first chunk's border cuts it in different places —
    # in the middle, right at the newline, exactly at the start and exactly at the end of the record.
    chunk = 4096
    sessions: list[str] = []
    for number, tail_of in enumerate(("half", "newline", "start", "end", "after-end", "one-in")):
        session = f"border-{number}"
        record = custom_title(f"Border-{number}", session)
        size = len(record.encode("utf-8")) + 1
        tail = {
            "half": chunk - size // 2,
            "newline": chunk - 1,
            "start": chunk - size,
            "end": chunk,
            "after-end": chunk + 1,
            "one-in": chunk - size + 1,
        }[tail_of]
        write_journal(
            journal_path(claude_config, session),
            [talk_exact(3_000), record, talk_exact(tail - 1)],
        )
        sessions.append(session)
    # Lines longer than a chunk: one three times longer, one exactly a chunk and one a byte shorter —
    # the "no newline in the chunk" and "the only newline at the very end of the chunk" paths.
    write_journal(
        journal_path(claude_config, "giant-1"),
        [
            custom_title("Giant", "giant-1"),
            talk_exact(3 * chunk),
            talk_exact(chunk - 1),
            talk_exact(chunk),
            talk_exact(200),
        ],
    )
    sessions.append("giant-1")

    answers = ask_titles(tmp_path, sessions, cache=tmp_path / "cache-border", chunk=chunk)

    for number in range(6):
        assert answers[f"border-{number}"] == {"title": f"Border-{number}", "kind": "custom"}, (
            f"a record on a chunk border was lost or parsed in half: {answers}"
        )
    assert answers["giant-1"] == {"title": "Giant", "kind": "custom"}, (
        f"a line longer than a chunk broke the name search: {answers['giant-1']}"
    )


@needs_pwsh
def test_the_last_rename_wins_and_a_human_name_beats_an_automatic_one(
    tmp_path: Path, claude_config: Path
) -> None:
    """A rename appends a record at the end — the last one wins, and a person's name beats an automatic one.

    Otherwise a tab would carry its first name forever, and an automatic name made up later would
    override the one a person gave by hand.
    """
    session = "rename-1"
    write_journal(
        journal_path(claude_config, session),
        [
            custom_title("First", session),
            talk(500),
            ai_title("Automatic earlier", session),
            custom_title("Second", session),
            talk(500),
            ai_title("Automatic later", session),
            talk(500),
        ],
    )
    assert ask_titles(tmp_path, [session])[session] == {"title": "Second", "kind": "custom"}


@needs_pwsh
def test_an_automatic_title_is_named_as_such_and_a_missing_journal_is_just_unknown(
    tmp_path: Path, claude_config: Path
) -> None:
    """No human name — the last automatic one, marked as automatic; no transcript — nothing.

    An automatic name must not pass for one a person gave: the owner looks for a tab by HIS name and
    wouldn't recognize it. And a missing transcript (another client, the session hasn't written yet)
    is a lawful "not found", not a broken command.
    """
    write_journal(
        journal_path(claude_config, "auto-1"),
        [ai_title("First automatic", "auto-1"), talk(400), ai_title("Second automatic", "auto-1")],
    )
    write_journal(journal_path(claude_config, "silent-1"), [talk(400), talk(400)])

    answers = ask_titles(tmp_path, ["auto-1", "silent-1", "never-written", "../escape"])

    assert answers["auto-1"] == {"title": "Second automatic", "kind": "auto"}
    assert answers["silent-1"] == {"title": "", "kind": ""}
    assert answers["never-written"] == {"title": "", "kind": ""}
    assert answers["../escape"] == {"title": "", "kind": ""}, (
        "a session id with a slash was accepted — that is an escape from the transcripts folder"
    )


@needs_pwsh
def test_the_second_read_takes_only_the_new_tail_and_the_cache_keeps_nothing_but_the_titles(
    tmp_path: Path, claude_config: Path
) -> None:
    """The second call reads only the transcript's new tail — the old part isn't reread.

    The delivery hook calls this on every human message, and a transcript grows to a hundred megabytes.
    To prove the old part wasn't reread, the old name record is swapped in place for one of the same
    length: had the mechanism reread the start, it would have seen it.
    """
    session = "cache-1"
    journal = journal_path(claude_config, session)
    write_journal(journal, [talk(500), custom_title("О1-3-1", session), talk(500)])
    cache = tmp_path / "cache-tail"
    assert ask_titles(tmp_path, [session], cache=cache)[session]["title"] == "О1-3-1"

    old = journal.read_bytes()
    swapped = old.replace("О1-3-1".encode(), "Ж9-9-9".encode())
    assert len(swapped) == len(old)
    journal.write_bytes(swapped + (talk(500) + "\n").encode("utf-8"))
    assert ask_titles(tmp_path, [session], cache=cache)[session]["title"] == "О1-3-1", (
        "the second call reread the old part of the transcript — on every message that's megabytes"
    )

    with journal.open("ab") as handle:
        handle.write((custom_title("O2-1", session) + "\n").encode("utf-8"))
    assert ask_titles(tmp_path, [session], cache=cache)[session] == {
        "title": "O2-1",
        "kind": "custom",
    }, "a rename in the new tail didn't come through"

    # The cache is five lines: shape mark, transcript path, offset and two names. Nothing from the talk.
    stored = (cache / f"{session}.txt").read_text(encoding="utf-8").split("\n")
    assert stored[-1] == "" and len(stored) == 6, f"the cache isn't five lines: {stored}"
    mark, path, offset, custom, auto = stored[:5]
    assert mark.startswith("parallel-streams tab title cache"), stored
    assert folder_key(path) == folder_key(journal) and offset.isdigit(), stored
    assert (custom, auto) == ("O2-1", ""), (
        f"the cache keeps something from the transcript beyond names: {stored}"
    )


@needs_pwsh
def test_a_journal_that_got_shorter_is_read_again(tmp_path: Path, claude_config: Path) -> None:
    """The file is shorter than what was read — it was rewritten, and the old offset means nothing."""
    session = "shrink-1"
    journal = journal_path(claude_config, session)
    write_journal(journal, [custom_title("Old", session), talk(50_000)])
    cache = tmp_path / "cache-shrink"
    assert ask_titles(tmp_path, [session], cache=cache)[session]["title"] == "Old"

    write_journal(journal, [custom_title("New", session)])
    assert ask_titles(tmp_path, [session], cache=cache)[session] == {
        "title": "New",
        "kind": "custom",
    }, "a rewritten transcript wasn't reread — the tab kept its old name"


@needs_pwsh
def test_the_ceiling_gives_up_the_human_name_but_keeps_the_automatic_one(
    tmp_path: Path, claude_config: Path
) -> None:
    """No reading back past the ceiling: no human name found — the automatic one is returned, if there was one."""
    write_journal(
        journal_path(claude_config, "ceil-1"),
        [
            custom_title("Past-the-ceiling", "ceil-1"),
            talk_exact(20_000),
            ai_title("In-window", "ceil-1"),
            talk(500),
        ],
    )
    write_journal(
        journal_path(claude_config, "ceil-2"),
        [custom_title("Past-the-ceiling", "ceil-2"), talk_exact(20_000)],
    )
    write_journal(
        journal_path(claude_config, "ceil-3"),
        [talk_exact(20_000), custom_title("In-window", "ceil-3"), talk_exact(5_000)],
    )

    answers = ask_titles(tmp_path, ["ceil-1", "ceil-2", "ceil-3"], chunk=1024, ceiling=8192)

    assert answers["ceil-1"] == {"title": "In-window", "kind": "auto"}
    assert answers["ceil-2"] == {"title": "", "kind": ""}
    assert answers["ceil-3"] == {"title": "In-window", "kind": "custom"}


@needs_pwsh
def test_a_claim_remembers_its_session_and_the_tab_is_named_in_the_listing(
    tmp_path: Path, claude_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A claim writes the session from the environment, and the stream listing names the tab.

    The host puts the session id into the environment of every command a tab runs — no separate hook
    is needed. The name appears at once, not with the next human message: neighbours will ask sooner.
    """
    board = tmp_path / "board.jsonl"
    write_journal(
        journal_path(claude_config, "sess-dispatch"),
        [ai_title("Made up", "sess-dispatch"), custom_title("О1-3-1", "sess-dispatch")],
    )
    write_journal(
        journal_path(claude_config, "sess-auto"), [ai_title("Automatic only", "sess-auto")]
    )
    mine = tmp_path / "wave9-dispatch"
    other = tmp_path / "wave9-auto"

    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-dispatch")
    announced = claim(board, mine, "wave9", "3", "-StreamName", "Dispatcher")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-auto")
    claim(board, other, "wave9", "4")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")

    assert "tab О1-3-1" in announced.splitlines()[0], (
        f"the announcement didn't confirm the board recognized the tab: {announced!r}"
    )
    assert claim_of(board, mine, only_open=True).fields.get("session_id") == "sess-dispatch"
    listed = run_tool(board, "-Mode", "Streams")
    assert "live, tab О1-3-1 (" in stream_line_of(listed, mine), listed
    assert "live, unnamed tab (auto: Automatic only) (" in stream_line_of(listed, other), (
        f"an automatic name isn't marked as automatic: {listed!r}"
    )
    tab = tab_record(board, "sess-dispatch")
    assert (tab["title"], tab["title_kind"], tab["prompt_at"]) == ("О1-3-1", "custom", ""), (
        f"an announcement isn't a human message, but the tab record says otherwise: {tab}"
    )


@needs_pwsh
def test_a_claim_without_the_session_variable_works_as_before(tmp_path: Path) -> None:
    """No variable (another client, a manual run) — the claim goes through as before, lines stay clean."""
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "wave9-plain"
    announced = claim(board, mine, "wave9", "3", "-StreamName", "No session")

    assert "tab" not in announced.splitlines()[0]
    assert "session_id" not in claim_of(board, mine, only_open=True).fields
    assert " tab " not in stream_line_of(run_tool(board, "-Mode", "Streams"), mine)
    assert not (board.parent / "tabs").exists(), (
        "a tab record about nobody was created without a session"
    )


@needs_pwsh
def test_a_reopened_tab_takes_the_claim_with_its_new_session(
    tmp_path: Path, claude_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tab was reopened and announced again — the claim knows the new session; a manual run doesn't erase it."""
    board = tmp_path / "board.jsonl"
    write_journal(journal_path(claude_config, "sess-old"), [custom_title("Former", "sess-old")])
    write_journal(journal_path(claude_config, "sess-new"), [custom_title("Current", "sess-new")])
    mine = tmp_path / "wave9-reopen"

    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-old")
    claim(board, mine, "wave9", "3")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-new")
    claim(board, mine, "wave9", "3")
    assert claim_of(board, mine, only_open=True).fields.get("session_id") == "sess-new"

    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    claim(board, mine, "wave9", "3")
    assert claim_of(board, mine, only_open=True).fields.get("session_id") == "sess-new", (
        "an announcement from a terminal without the variable erased the tab that runs the stream"
    )
    assert "tab Current" in stream_line_of(run_tool(board, "-Mode", "Streams"), mine)


@needs_pwsh
def test_a_takeover_carries_the_session_of_the_new_folder(
    tmp_path: Path, claude_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A takeover — the new folder's session; "who runs it" names it first, and the old one as "was run by"."""
    board = tmp_path / "board.jsonl"
    write_journal(journal_path(claude_config, "sess-left"), [custom_title("Left", "sess-left")])
    write_journal(journal_path(claude_config, "sess-moved"), [custom_title("Moved", "sess-moved")])
    left = tmp_path / "wave9-left"
    moved = tmp_path / "wave9-moved"

    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-left")
    claim(board, left, "wave9", "3")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-moved")
    claim(board, moved, "wave9", "3", "-TakeOver")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")

    assert claim_of(board, moved, only_open=True).fields.get("session_id") == "sess-moved"
    answer = [
        line.strip() for line in run_tool(board, "-Mode", "Who", "-To", "wave9/3").splitlines()
    ]
    rows = [line for line in answer if line.startswith("wave9/3")]
    assert len(rows) == 2, answer
    assert "tab Moved" in rows[0] and "was run by" not in rows[0], (
        f"the first tab named isn't the one leading the address now: {answer}"
    )
    assert "was run by tab Left" in rows[1], answer


@needs_pwsh
@needs_git
def test_the_delivery_guard_writes_its_session_into_an_old_claim_of_its_own_worktree(
    tmp_path: Path, claude_config: Path
) -> None:
    """A claim filed without a session gets one from its worktree's tab on a human turn.

    Otherwise every claim filed before the update would stay nameless to the end of the wave. Adoption
    happens only on a human message: a session start also comes to a restored tab doing nothing right
    now. A session already recorded is not overridden by the hook — that's the announcement's right.
    """
    real_worktrees(tmp_path, {"tab-old": "feat/tab-old"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab-old"
    claim(board, tab, "wave9", "6", "-StreamName", "Old claim")
    assert "session_id" not in claim_of(board, tab, only_open=True).fields
    write_journal(journal_path(claude_config, "sess-late"), [custom_title("О1-6", "sess-late")])

    run_deliver(board, tab, "Start", "sess-late")
    assert "session_id" not in claim_of(board, tab, only_open=True).fields, (
        "the session was written in by a session start, not by a human message"
    )
    run_deliver(board, tab, "Prompt", "sess-late")
    assert claim_of(board, tab, only_open=True).fields.get("session_id") == "sess-late", (
        "the hook didn't write its session into its own worktree's claim"
    )
    assert "tab О1-6" in stream_line_of(run_tool(board, "-Mode", "Streams"), tab)

    run_deliver(board, tab, "Prompt", "sess-stranger")
    assert claim_of(board, tab, only_open=True).fields.get("session_id") == "sess-late", (
        "the hook overrode a session already recorded — only an announcement may change it"
    )


@needs_pwsh
@needs_git
def test_the_delivery_guard_never_adopts_a_claim_in_the_main_folder(tmp_path: Path) -> None:
    """The repo's main folder hosts many tabs — whichever came first would write itself into someone else's stream.

    Silence is ambiguous here, so the same turn in a separate worktree must adopt.
    """
    real_worktrees(tmp_path, {"tab-side": "feat/tab-side"})
    board = tmp_path / "board.jsonl"
    main = tmp_path / "repo"
    side = tmp_path / "tab-side"
    claim(board, main, "wave9", "7")
    claim(board, side, "wave9", "8")

    run_deliver(board, main, "Prompt", "sess-main")
    run_deliver(board, side, "Prompt", "sess-side")

    assert "session_id" not in claim_of(board, main, only_open=True).fields, (
        "a main-folder tab wrote itself into a claim any other tab there could have been running"
    )
    assert claim_of(board, side, only_open=True).fields.get("session_id") == "sess-side", (
        "no adoption in the separate worktree — so the main folder's silence proves nothing"
    )


@needs_pwsh
def test_the_delivery_guard_keeps_the_tab_record_and_follows_a_rename(
    tmp_path: Path, claude_config: Path
) -> None:
    """The tab record is kept on every turn: message time only from a person, the name — the latest."""
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "wave9-rename"
    mine.mkdir()
    journal = journal_path(claude_config, "sess-rename")
    write_journal(journal, [ai_title("Auto", "sess-rename"), talk(400)])

    run_deliver(board, mine, "Start", "sess-rename")
    started = tab_record(board, "sess-rename")
    assert (started["title"], started["title_kind"], started["prompt_at"]) == (
        "Auto",
        "auto",
        "",
    ), started
    assert folder_key(started["tree"]) == folder_key(mine), started

    run_deliver(board, mine, "Prompt", "sess-rename")
    assert tab_record(board, "sess-rename")["prompt_at"], (
        "a human turn didn't record the message time"
    )
    assert prompt_mark(board, "sess-rename").exists(), (
        "a human turn didn't create the session marker"
    )

    with journal.open("ab") as handle:
        handle.write((custom_title("О1-9", "sess-rename") + "\n").encode("utf-8"))
    # On a human turn the name is re-read at most every two minutes — live through them.
    age(title_cache(board, "sess-rename"), 180)
    run_deliver(board, mine, "Prompt", "sess-rename")
    renamed = tab_record(board, "sess-rename")
    assert (renamed["title"], renamed["title_kind"]) == ("О1-9", "custom"), (
        f"the tab rename didn't reach its record: {renamed}"
    )


@needs_pwsh
def test_the_start_of_a_session_clears_tab_records_silent_for_a_month(tmp_path: Path) -> None:
    """Records of tabs silent past the limit are removed — the tab registry doesn't pile up forever."""
    board = tmp_path / "board.jsonl"
    tabs = board.parent / "tabs"
    (tabs / "cache").mkdir(parents=True)
    old = tabs / "sess-ancient.json"
    old_cache = tabs / "cache" / "sess-ancient.txt"
    old.write_text('{"session_id": "sess-ancient"}', encoding="utf-8")
    # A cache is recognized by its mark on the first line — cleanup won't touch a stranger's file of the same name.
    old_cache.write_text("parallel-streams tab title cache 1\n\n0\n\n\n", encoding="utf-8")
    for path in (old, old_cache):
        when = time.time() - 40 * 24 * 3600
        os.utime(path, (when, when))
    recent = tabs / "sess-recent.json"
    recent.write_text('{"session_id": "sess-recent"}', encoding="utf-8")
    mine = tmp_path / "wave9-clean"
    mine.mkdir()

    run_deliver(board, mine, "Start", "sess-cleaner")

    assert not old.exists() and not old_cache.exists(), (
        "the record of a tab silent for a month stayed"
    )
    assert recent.exists(), "cleanup removed the record of a tab that wrote recently"
    assert (tabs / "sess-cleaner.json").exists(), "this session's own tab record wasn't created"


@needs_pwsh
def test_show_names_the_tab_that_leads_the_addressee(
    tmp_path: Path, claude_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The board listing names the addressee's tab — the one a person goes to when a finding is urgent."""
    board = tmp_path / "board.jsonl"
    write_journal(journal_path(claude_config, "sess-show"), [custom_title("О1-3-1", "sess-show")])
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-show")
    claim(board, tmp_path / "wave9-show", "wave9", "3")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    add(board, "wave9/3", "a finding for the dispatcher")
    add(board, "wave9/99", "stream not opened yet")

    shown = run_tool(board, "-Mode", "Show")

    assert 'to: wave9/3 (tab О1-3-1) — "a finding for the dispatcher"' in shown, shown
    assert 'to: wave9/99 — "stream not opened yet"' in shown, (
        f"an addressee with no leading entry got someone's name: {shown!r}"
    )


@needs_pwsh
def test_the_owner_learns_which_tab_ran_a_released_stream(
    tmp_path: Path, wave_repo: Path, claude_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The stuck summary and the intake refusal name the tab that ran a released stream.

    A finding got stuck at a released stream — the owner wants to ask that tab while it's still open,
    and hunting for it through transcripts takes minutes.
    """
    board = tmp_path / "board.jsonl"
    write_journal(journal_path(claude_config, "sess-gone"), [custom_title("О1-4-1", "sess-gone")])
    gone = tmp_path / "wave9-gone"
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-gone")
    claim(board, gone, "wave9", "44", "-StreamName", "Gone")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    assert release(board, gone).returncode == 0
    with board.open("a", encoding="utf-8") as handle:
        handle.write(
            board_line(id="lost0044", at=now_minus(3), to="wave9/44", title="nobody to receive it")
            + "\n"
        )

    owner = context_text(run_deliver(board, wave_repo, "Start", "s-owner-tab"))
    assert "the stream was released, was run by tab О1-4-1" in owner, owner

    denied = tool(board, "-Mode", "Add", "-To", "wave9/44", "-Title", "one more", known=True)
    assert denied.returncode != 0
    assert "was run by tab О1-4-1" in denied.stderr, denied.stderr


@needs_pwsh
def test_claim_refusals_name_the_tab_of_the_stream_they_protect(
    tmp_path: Path, claude_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both announcement refusals name the tab whose stream they protect — the first clue for a person."""
    board = tmp_path / "board.jsonl"
    write_journal(journal_path(claude_config, "sess-first"), [custom_title("О1-3-1", "sess-first")])
    first = tmp_path / "wave9-first"
    second = tmp_path / "wave9-second"
    second.mkdir()
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-first")
    claim(board, first, "wave9", "3", "-StreamName", "First")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-second")

    folder_taken = tool(board, "-Mode", "Claim", "-Wave", "wave9", "-Stream", "5", cwd=first)
    address_taken = tool(board, "-Mode", "Claim", "-Wave", "wave9", "-Stream", "3", cwd=second)

    assert folder_taken.returncode != 0 and "live, tab О1-3-1" in folder_taken.stderr, (
        folder_taken.stderr
    )
    assert address_taken.returncode != 0 and "live, tab О1-3-1" in address_taken.stderr, (
        address_taken.stderr
    )


@needs_pwsh
def test_the_overlap_warning_names_the_neighbours_tab(
    tmp_path: Path, claude_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same-files warning names the neighbour's tab — that's where to go and agree."""
    board = tmp_path / "board.jsonl"
    write_journal(
        journal_path(claude_config, "sess-near"), [custom_title("Neighbour", "sess-near")]
    )
    mine = tmp_path / "wave9-mine"
    neighbour = tmp_path / "wave9-neighbour"
    claim(board, mine, "wave9", "1", "-StreamName", "Pipe")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-near")
    claim(board, neighbour, "wave9", "5", "-StreamName", "Showcases")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    now = datetime.now().isoformat(timespec="seconds")
    patch_claim(board, mine, files=["packages/core/pipe.py"], files_at=now)
    patch_claim(board, neighbour, files=["packages/core/pipe.py"], files_at=now)

    warned = context_text(run_deliver(board, mine, "Prompt", "s-overlap-tab"))

    assert 'wave9/5 "Showcases", tab Neighbour — shared files' in warned, warned


@needs_pwsh
@needs_git
def test_who_answers_with_the_tab_the_folder_the_branch_and_the_last_message(
    tmp_path: Path, claude_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ "Who runs it" — one line per answer: address, tab, folder, branch, when a person wrote there.

    It takes the same address forms as a finding: stream number, branch and folder. An unknown tab is
    said in words here — that IS the answer, it can't be left out.
    """
    real_worktrees(tmp_path, {"wave9-who": "feat/wave9-who", "wave9-anon": "feat/wave9-anon"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "wave9-who"
    anon = tmp_path / "wave9-anon"
    write_journal(journal_path(claude_config, "sess-who"), [custom_title("О1-3-1", "sess-who")])
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-who")
    claim(board, tab, "wave9", "3", "-StreamName", "Dispatcher")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    claim(board, anon, "wave9", "4")
    run_deliver(board, tab, "Prompt", "sess-who")

    for asked in ("wave9/3", "feat/wave9-who", str(tab)):
        rows = [
            line.strip()
            for line in run_tool(board, "-Mode", "Who", "-To", asked).splitlines()
            if line.strip().startswith("wave9/")
        ]
        assert len(rows) == 1, f'not one answer line for "{asked}": {rows}'
        row = rows[0]
        assert row.startswith('wave9/3 "Dispatcher" — live, tab О1-3-1, folder '), row
        assert folder_key(tab) in row.lower(), f"the answer didn't name the folder: {row}"
        assert "branch feat/wave9-who" in row, f"the answer didn't name the branch: {row}"
        assert "last human message " in row, f"the answer didn't name the message time: {row}"

    unknown = run_tool(board, "-Mode", "Who", "-To", "wave9/4")
    assert "tab unknown — the claim was filed without a session" in unknown, unknown
    nobody = run_tool(board, "-Mode", "Who", "-To", "wave9/77")
    assert 'No claim for "wave9/77"' in nobody, nobody
    everyone = tool(board, "-Mode", "Who", "-To", "*")
    assert everyone.returncode != 0 and "-Mode Tabs" in everyone.stderr, everyone.stderr


@needs_pwsh
def test_tabs_lists_fresh_tabs_first_moves_silent_ones_to_a_tail_and_marks_twins(
    tmp_path: Path,
) -> None:
    """The tab listing: freshest first, silent over a day — in a tail, matching names marked.

    Two tabs with the same name are exactly the case where the name sends a person to the wrong
    window; so both are shown and marked. Silent ones aren't hidden: "where's that tab" is asked about
    yesterday's too.
    """
    board = tmp_path / "board.jsonl"
    tabs = board.parent / "tabs"
    tabs.mkdir()

    def put_tab(session: str, title: str, kind: str, tree: str, hours_ago: float) -> None:
        stamp = (datetime.now() - timedelta(hours=hours_ago)).isoformat(timespec="seconds")
        (tabs / f"{session}.json").write_text(
            json.dumps(
                {
                    "session_id": session,
                    "cwd": tree,
                    "tree": tree,
                    "title": title,
                    "title_kind": kind,
                    "prompt_at": stamp,
                    "seen_at": stamp,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    put_tab("sess-a", "О1-3-1", "custom", "d:/trees/first", 1)
    put_tab("sess-b", "2026-09-04", "custom", "d:/trees/second", 0.1)
    put_tab("sess-c", "О1-3-1", "custom", "d:/trees/third", 0.5)
    put_tab("sess-d", "Old window", "auto", "d:/trees/fourth", 72)
    put_claim(registry_dir(board), "second", **open_claim("d:/trees/second", session_id="sess-b"))

    lines = said(run_tool(board, "-Mode", "Tabs"))

    def where(piece: str) -> int:
        found = [number for number, line in enumerate(lines) if piece in line]
        assert len(found) == 1, f'"{piece}" isn\'t exactly one line in the listing: {lines}'
        return found[0]

    assert (
        where("folder d:/trees/second")
        < where("folder d:/trees/third")
        < where("folder d:/trees/first")
    ), f"the freshest tabs aren't on top: {lines}"
    tail = where("Long silent")
    assert where("folder d:/trees/first") < tail < where("folder d:/trees/fourth"), lines
    assert lines[where("fourth")].startswith("unnamed tab (auto: Old window)"), lines
    assert lines[where("d:/trees/second")].startswith("tab 2026-09-04 — stream wave9/3"), lines
    for folder in ("first", "third"):
        assert "‼️ another tab has the same name" in lines[where(f"folder d:/trees/{folder}")], lines
    assert "‼️" not in lines[where("folder d:/trees/second")], lines


# ─── Tab name: fixes after review (safety, which session runs a claim, the cost of a turn) ───────
#
# The tab registry, the cache and the claims live in a shared internal directory that any process of
# the same person can write to, and the delivery hook runs on every one of their messages. Hence three
# kinds of checks: only what's recognized and cleaned gets deleted and printed; only a tab entitled to
# it writes a session into a claim; a human turn costs one touch of a small file, not a transcript read.


def put_tab_record(board: Path, session: str, **fields: object) -> Path:
    """A tab record built by hand — so scenes the hook wouldn't create on its own can be set up."""
    folder = tabs_dir(board)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{session}.json"
    path.write_text(
        json.dumps({"session_id": session, **fields}, ensure_ascii=False), encoding="utf-8"
    )
    return path


def put_prompt_mark(board: Path, session: str, seconds_ago: float = 0) -> Path:
    """A session marker: its modification time is the last human message in that tab."""
    path = prompt_mark(board, session)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("parallel-streams tab state 1\n\n\n\n\n", encoding="utf-8")
    age(path, seconds_ago)
    return path


@needs_pwsh
def test_the_cleanup_removes_only_its_own_files_and_the_leftovers_of_killed_writes(
    tmp_path: Path,
) -> None:
    """Cleanup deletes only what it recognizes as its own: a stranger's old file with a plain name survives.

    Deletion is irreversible. The previous safeguard looked only at the shape of the name, and almost
    any plain name fits it — `package.json`, `notes.txt`. Leftover temporary files of a process killed
    between the write and the move, on the other hand, piled up forever. And a live tab whose record
    hasn't been rewritten in a long time (a human turn only touches the marker) isn't cleaned up.
    """
    board = tmp_path / "board.jsonl"
    tabs = tabs_dir(board)
    cache = tabs / "cache"
    cache.mkdir(parents=True)
    month = 40 * 24 * 3600

    def old(path: Path, text: str, seconds: float = month) -> Path:
        path.write_text(text, encoding="utf-8")
        age(path, seconds)
        return path

    strangers = [
        old(tabs / "package.json", '{"name": "someone else\'s project"}'),
        old(tabs / "sess-forged.json", '{"session_id": "someone-else"}'),
        old(tabs / "sess-broken.json", "not JSON at all"),
        old(cache / "notes.txt", "notes"),
        old(cache / "sess-plain.txt", "plain text with no mark"),
        old(tabs / "sess-plain.prompt", "no mark"),
        old(tabs / "foo.tmp-bar", "someone else's temporary file"),
    ]
    ours = [
        old(tabs / "sess-gone.json", '{"session_id": "sess-gone"}'),
        old(tabs / "sess-gone.prompt", "parallel-streams tab state 1\n\n\n\n\n"),
        old(cache / "sess-gone.txt", "parallel-streams tab title cache 1\n\n0\n\n\n"),
        old(tabs / "sess-gone.json.tmp-1234", "{", seconds=2 * 24 * 3600),
        old(cache / "sess-gone.txt.tmp-77", "a scrap", seconds=2 * 24 * 3600),
    ]
    fresh_leftover = old(tabs / "sess-busy.json.tmp-99", "{", seconds=60)
    # A live tab: its record hasn't been rewritten for a month, but a person just wrote in it.
    alive = old(tabs / "sess-alive.json", '{"session_id": "sess-alive"}')
    put_prompt_mark(board, "sess-alive")
    mine = tmp_path / "wave9-clean-own"
    mine.mkdir()

    run_deliver(board, mine, "Start", "sess-cleaner-2")

    for path in strangers:
        assert path.exists(), (
            f"cleanup deleted a stranger's file {path.name} — deletion is irreversible"
        )
    for path in ours:
        assert not path.exists(), f"our own old file {path.name} survived cleanup"
    assert fresh_leftover.exists(), (
        "cleanup removed a temporary file that may be being written right now"
    )
    assert alive.exists(), "cleanup removed the record of a tab where a person just wrote"


@needs_pwsh
def test_the_cleanup_never_enters_a_tabs_folder_that_is_a_link(tmp_path: Path) -> None:
    """The tabs folder turned out to be a link or a junction — no cleanup at all.

    Anything of someone else's may lie behind a link: "moved the service data to another disk" — and
    cleanup at the next session start would delete everything there it recognized as its own. Silence
    is ambiguous, so the same file in a plain folder must be deleted.
    """
    far = tmp_path / "far-away"
    far.mkdir()
    board = tmp_path / "via-link" / "board.jsonl"
    board.parent.mkdir()
    try:
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(far), str(tabs_dir(board)))
        else:
            os.symlink(far, tabs_dir(board), target_is_directory=True)
    except OSError as error:
        pytest.skip(f"can't create a folder link here: {error}")
    behind = far / "sess-far.json"
    behind.write_text('{"session_id": "sess-far"}', encoding="utf-8")
    age(behind, 40 * 24 * 3600)

    plain_board = tmp_path / "plain" / "board.jsonl"
    tabs_dir(plain_board).mkdir(parents=True)
    plain = tabs_dir(plain_board) / "sess-far.json"
    plain.write_text('{"session_id": "sess-far"}', encoding="utf-8")
    age(plain, 40 * 24 * 3600)

    mine = tmp_path / "wave9-link"
    mine.mkdir()
    run_deliver(board, mine, "Start", "sess-linked")
    run_deliver(plain_board, mine, "Start", "sess-linked")

    assert behind.exists(), (
        "cleanup went through the link and deleted a file in someone else's folder"
    )
    assert not plain.exists(), (
        "cleanup didn't work in a plain folder — silence behind the link proves nothing"
    )


@needs_pwsh
def test_a_title_cut_on_an_emoji_still_reaches_the_cache_and_the_tab_record(
    tmp_path: Path, claude_config: Path
) -> None:
    """Cutting a long name never leaves half of a surrogate pair.

    A lone half broke the file write: the cache was never written (the transcript was re-read on every
    message), and the tab record never appeared at all — no listing named the tab.
    """
    board = tmp_path / "board.jsonl"
    split = "Я" * 78 + "😀" + "ab"
    whole = "Я" * 77 + "😀" + "abc"
    write_journal(journal_path(claude_config, "sess-emoji"), [custom_title(split, "sess-emoji")])
    write_journal(journal_path(claude_config, "sess-whole"), [custom_title(whole, "sess-whole")])
    mine = tmp_path / "wave9-emoji"
    mine.mkdir()

    run_deliver(board, mine, "Start", "sess-emoji")

    cut = "Я" * 78 + "…"
    assert tab_record(board, "sess-emoji")["title"] == cut, (
        "the tab record wasn't created, or the name was cut wrong"
    )
    cached = title_cache(board, "sess-emoji").read_text(encoding="utf-8").split("\n")
    assert cached[3] == cut, f"the name cache wasn't written: {cached}"
    assert ask_titles(tmp_path, ["sess-whole"])["sess-whole"]["title"] == "Я" * 77 + "😀" + "…", (
        "an emoji that fits before the cut whole was lost"
    )


@needs_pwsh
def test_a_forged_cache_path_is_not_trusted_and_the_start_looks_for_the_journal_again(
    tmp_path: Path, claude_config: Path
) -> None:
    """A transcript path from the cache is accepted only if it's THIS session's transcript in the transcripts directory.

    Whoever can write into the internal directory would plant another session's transcript (the tab
    would be named after someone else) or a network path (the hook would wait for a foreign host on every
    message). And a session start looks for the transcript again: the session may have been resumed from
    another folder, and a transcript of the same id grew there.
    """
    write_journal(journal_path(claude_config, "sess-c"), [custom_title("Own", "sess-c")])
    other = journal_path(claude_config, "sess-d")
    write_journal(other, [custom_title("Someone else's", "sess-d")])
    planted = tmp_path / "planted" / "sess-c.jsonl"
    planted.parent.mkdir()
    write_journal(planted, [custom_title("Planted", "sess-c")])
    mark = "parallel-streams tab title cache 1"

    for number, fake in enumerate((other, planted)):
        cache = tmp_path / f"cache-forged-{number}"
        cache.mkdir()
        size = fake.stat().st_size
        (cache / "sess-c.txt").write_text(
            f"{mark}\n{fake}\n{size}\nSomeone else's\n\n", encoding="utf-8"
        )
        assert ask_titles(tmp_path, ["sess-c"], cache=cache)["sess-c"] == {
            "title": "Own",
            "kind": "custom",
        }, f"a cache with a planted path ({fake}) named the tab after someone else"

    cache = tmp_path / "cache-moved"
    write_journal(
        journal_path(claude_config, "sess-e", "D--folder-A"), [custom_title("From-A", "sess-e")]
    )
    assert ask_titles(tmp_path, ["sess-e"], cache=cache)["sess-e"]["title"] == "From-A"
    write_journal(
        journal_path(claude_config, "sess-e", "D--folder-B"),
        [talk(2_000), custom_title("From-B", "sess-e")],
    )
    assert ask_titles(tmp_path, ["sess-e"], cache=cache)["sess-e"]["title"] == "From-A", (
        "an ordinary turn looked for the transcript again — on every message that's a walk over all project folders"
    )
    assert (
        ask_titles(tmp_path, ["sess-e"], cache=cache, fresh=True)["sess-e"]["title"] == "From-B"
    ), (
        "a session start trusted the cached path and didn't find the transcript the session writes to now"
    )


@needs_pwsh
def test_a_dense_run_of_lookalike_lines_stops_at_the_budget_and_a_long_line_is_not_parsed(
    tmp_path: Path, claude_config: Path
) -> None:
    """A name read is bounded by a parse budget, and a line longer than 8 KB is never parsed.

    The record-kind word can be a string value inside a nested object, and every such line was parsed
    whole: a megabyte of them cost seconds on a human message. Once the budget is spent the read stops
    and remembers the offset: a name lying deeper isn't found, but the next rename in the new tail is
    found right away.
    """
    session = "sess-dense"
    journal = journal_path(claude_config, session)
    lookalike = json.dumps({"type": "user", "note": "custom-title"})
    write_journal(journal, [custom_title("Deep", session), *[lookalike] * 1000])
    cache = tmp_path / "cache-dense"
    assert ask_titles(tmp_path, [session], cache=cache)[session] == {"title": "", "kind": ""}, (
        "the parse budget didn't stop the read — a thousand lookalike lines were parsed whole"
    )
    with journal.open("ab") as handle:
        handle.write((custom_title("Fresh", session) + "\n").encode("utf-8"))
    assert ask_titles(tmp_path, [session], cache=cache)[session] == {
        "title": "Fresh",
        "kind": "custom",
    }, "after stopping on the budget a new rename wasn't found"

    padded = json.dumps(
        {
            "type": "custom-title",
            "customTitle": "Long-record",
            "pad": "x" * 9_000,
            "sessionId": "sess-long",
        },
        ensure_ascii=False,
    )
    write_journal(
        journal_path(claude_config, "sess-long"), [custom_title("Short", "sess-long"), padded]
    )
    assert ask_titles(tmp_path, ["sess-long"])["sess-long"]["title"] == "Short", (
        "a line longer than 8 KB was parsed as a name record"
    )


@needs_pwsh
def test_the_tab_record_is_kept_on_every_way_out_of_the_delivery_guard(
    tmp_path: Path, claude_config: Path
) -> None:
    """The tab record is kept AFTER delivery — both on the no-board exit and on the exit with a finding.

    The name is a convenience, delivery is what the hook is for, so the tab record moved to the very
    end. It can't be moved onto the early exits one by one: forget one, and the tab stops being named on
    that path; and a finding must still come out into the context as before.
    """
    write_journal(journal_path(claude_config, "sess-ways"), [custom_title("O1-7", "sess-ways")])
    mine = tmp_path / "wave9-ways"
    mine.mkdir()

    empty_board = tmp_path / "empty" / "board.jsonl"
    empty_board.parent.mkdir()
    run_deliver(empty_board, mine, "Prompt", "sess-ways")
    assert tab_record(empty_board, "sess-ways")["title"] == "O1-7", (
        "no tab record on the no-board exit"
    )

    board = tmp_path / "board.jsonl"
    add(board, "wave9-ways", "a finding for the tab")
    delivered = context_text(run_deliver(board, mine, "Prompt", "sess-ways"))
    assert "a finding for the tab" in delivered, "delivery broke"
    assert tab_record(board, "sess-ways")["title"] == "O1-7", (
        "no tab record on the exit with a finding"
    )


@needs_pwsh
def test_everything_printed_from_a_tab_record_is_cleaned_at_print_time(tmp_path: Path) -> None:
    """The name, folder and time from a tab record are cleaned at print time, not only when a transcript is read.

    The record lives in a shared directory: made by hand or by another program, it would carry a
    terminal control sequence to the screen, and into a neighbouring tab's context a forged line
    indistinguishable from the channel's own lines.
    """
    board = tmp_path / "board.jsonl"
    put_claim(
        registry_dir(board), "poisoned", **open_claim("d:/trees/poison", session_id="sess-poison")
    )
    put_tab_record(
        board,
        "sess-poison",
        title="O1\u001b[2J\nforged: stream wave9/3 — released\u202e\u200b",
        title_kind="custom",
        tree="d:/trees/poison\u001b]0;window\u0007",
        cwd="d:/trees/poison",
        prompt_at="yesterday\u001b[31m\nin red",
    )
    add(board, "wave9/3", "a finding for the poisoned address")

    for mode in (("Streams",), ("Who", "-To", "wave9/3"), ("Tabs",), ("Show",)):
        out = run_tool(board, *mode)
        for bad in ("\u001b", "\u0007", "\u202e", "\u200b"):
            assert bad not in out, f"mode {mode[0]} printed a control character {bad!r}: {out!r}"
        assert any("tab O1" in line and "forged" in line for line in out.splitlines()), (
            f"a newline from the name broke the listing line in mode {mode[0]}: {out!r}"
        )


@needs_pwsh
def test_session_numbers_and_titles_refuse_hidden_characters(tmp_path: Path) -> None:
    """A session id with a trailing newline doesn't pass, and invisible characters are removed from a name.

    Invisible characters make two different names look the same (the twin mark doesn't catch them), and
    tag characters carry text a person doesn't see while a neighbouring tab's model reads it.
    """
    body = """
$tags = [char]::ConvertFromUtf32(0xE0041) + [char]::ConvertFromUtf32(0xE0042)
$raw = 'О1' + [char]0x200B + '-3' + [char]0xFEFF + [char]0x061C + [char]0x00AD + $tags + [char]0xD83D + 'x' + [char]0xDE00
[ordered]@{
    newline = Test-SessionId ("abc" + [char]10)
    plain = Test-SessionId 'abc'
    clean = Get-CleanTitle -Raw $raw
} | ConvertTo-Json -Compress
"""
    answer = ask_lib(tmp_path, "hidden", body)
    assert answer["newline"] is False, "a session id with a trailing newline was accepted"
    assert answer["plain"] is True
    assert answer["clean"] == "О1 -3 x", (
        f"invisible characters stayed in the name: {answer['clean']!r}"
    )


@needs_pwsh
@needs_git
def test_only_a_real_linked_worktree_counts_as_one(tmp_path: Path) -> None:
    """A linked worktree is recognized by its `commondir` file, not by the shape of a path.

    The previous sign fired falsely on a submodule living at `worktrees/<name>` and on a main folder with
    its git directory moved out — and many tabs live there, so adopting a claim there isn't allowed.
    """
    real_worktrees(tmp_path, {"linked-tree": "feat/linked"})
    submodule = tmp_path / "submodule"
    submodule.mkdir()
    modules = tmp_path / "superproject" / ".git" / "modules" / "worktrees" / "foo"
    modules.mkdir(parents=True)
    (submodule / ".git").write_text(f"gitdir: {modules.as_posix()}\n", encoding="utf-8")
    separate = tmp_path / "separate-git-dir"
    separate.mkdir()
    store = tmp_path / "store" / "worktrees" / "main"
    store.mkdir(parents=True)
    (separate / ".git").write_text(f"gitdir: {store.as_posix()}\n", encoding="utf-8")
    relative = tmp_path / "relative"
    relative.mkdir()
    linked_store = tmp_path / "store-2" / "worktrees" / "x"
    linked_store.mkdir(parents=True)
    (linked_store / "commondir").write_text("../..\n", encoding="utf-8")
    (relative / ".git").write_bytes(b"gitdir: ../store-2/worktrees/x\r\n")

    places = {
        "linked": tmp_path / "linked-tree",
        "main": tmp_path / "repo",
        "submodule": submodule,
        "separate": separate,
        "relative": relative,
    }
    body = """
$answers = [ordered]@{}
foreach ($pair in ($Arg -split ';')) {
    $name, $path = $pair -split '=', 2
    $answers[$name] = Test-LinkedWorktree -TreePath $path
}
$answers | ConvertTo-Json -Compress
"""
    answer = ask_lib(tmp_path, "linked", body, ";".join(f"{k}={v}" for k, v in places.items()))
    assert answer == {
        "linked": True,
        "main": False,
        "submodule": False,
        "separate": False,
        "relative": True,
    }, answer


@needs_pwsh
def test_who_marks_a_twin_title_and_says_where_the_session_came_from(tmp_path: Path) -> None:
    """ "Who runs it" marks a twin with the start of the session id and says where the board got the session.

    The name is a hint, not proof. Two tabs with one name are exactly the case where a person confidently
    goes to the wrong window; and an id written in by the hook is its guess, which has to be said in the
    same line.
    """
    board = tmp_path / "board.jsonl"
    put_tab_record(board, "sess-one", title="O1-3", title_kind="custom", tree="d:/trees/one")
    put_tab_record(board, "sess-two", title="o1-3", title_kind="custom", tree="d:/trees/two")
    put_claim(
        registry_dir(board), "one", **open_claim("d:/trees/one", stream="3", session_id="sess-one")
    )
    put_claim(
        registry_dir(board),
        "two",
        **open_claim("d:/trees/two", stream="4", session_id="sess-two", session_adopted=True),
    )

    announced = [
        line
        for line in said(run_tool(board, "-Mode", "Who", "-To", "wave9/3"))
        if line.startswith("wave9/3")
    ]
    adopted = [
        line
        for line in said(run_tool(board, "-Mode", "Who", "-To", "wave9/4"))
        if line.startswith("wave9/4")
    ]

    assert len(announced) == 1 and "tab O1-3 (session sess-one" in announced[0], announced
    assert "another tab has the same name" in announced[0], announced
    assert announced[0].endswith("session named by the announcement"), announced
    assert len(adopted) == 1 and "session written in by the delivery hook" in adopted[0], adopted


@needs_pwsh
@needs_git
def test_the_tab_folder_and_tree_come_from_the_hook_input_and_disagreeing_trees_adopt_nothing(
    tmp_path: Path,
) -> None:
    """The tab's folder and worktree come from the hook's input, not from its process folder.

    The hook process may have started outside the session's folder: then the tab record got one
    worktree's folder and another's root, and adoption was decided by the wrong worktree. If the
    worktrees differ, the hook writes no session into the claim; if they agree, it does (otherwise the
    silence would prove nothing).
    """
    # Both worktrees are linked: otherwise the worktree sign would refuse adoption, and differing
    # worktrees would test nothing here.
    real_worktrees(tmp_path, {"tab-input": "feat/tab-input", "tab-elsewhere": "feat/tab-elsewhere"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab-input"
    elsewhere = tmp_path / "tab-elsewhere"
    claim(board, tab, "wave9", "11")

    # The hook process is in the worktree with the claim, while the session, by the input, is in another worktree.
    deliver_payload(board, tab, "Prompt", {"session_id": "sess-input", "cwd": str(elsewhere)})
    record = tab_record(board, "sess-input")
    assert folder_key(record["cwd"]) == folder_key(elsewhere) and folder_key(
        record["tree"]
    ) == folder_key(elsewhere), (
        f"the tab record took its folder or worktree from somewhere other than the hook's input: {record}"
    )
    assert "session_id" not in claim_of(board, tab, only_open=True).fields, (
        "another worktree's session was written into the claim of the worktree the hook process happened to start in"
    )

    deliver_payload(board, tab, "Prompt", {"session_id": "sess-input", "cwd": str(tab)})
    assert claim_of(board, tab, only_open=True).fields.get("session_id") == "sess-input"


@needs_pwsh
@needs_git
def test_the_start_writes_the_starting_tree_and_a_compaction_keeps_it(tmp_path: Path) -> None:
    """A session start writes the starting worktree; a context compaction doesn't overwrite it, a resume does.

    The starting worktree is the main clue for adoption: a tab started in the main folder that wandered
    into someone else's worktree doesn't take their stream. A compaction also arrives as a session start
    — and if it wrote the current worktree as the start, the clue would be wiped exactly for the tab that
    went to look.
    """
    real_worktrees(tmp_path, {"tab-start": "feat/tab-start"})
    board = tmp_path / "board.jsonl"
    main = tmp_path / "repo"
    tab = tmp_path / "tab-start"

    deliver_payload(
        board, main, "Start", {"session_id": "sess-start", "cwd": str(main), "source": "startup"}
    )
    assert folder_key(tab_record(board, "sess-start")["start_tree"]) == folder_key(main)
    deliver_payload(
        board, tab, "Start", {"session_id": "sess-start", "cwd": str(tab), "source": "compact"}
    )
    after = tab_record(board, "sess-start")
    assert folder_key(after["start_tree"]) == folder_key(main) and folder_key(
        after["tree"]
    ) == folder_key(tab), after
    deliver_payload(
        board, tab, "Start", {"session_id": "sess-start", "cwd": str(tab), "source": "resume"}
    )
    assert folder_key(tab_record(board, "sess-start")["start_tree"]) == folder_key(tab)


@needs_pwsh
@needs_git
def test_a_claim_without_a_session_is_adopted_only_by_a_tab_that_started_in_its_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Adoption only by a tab started in this worktree; marked as a guess and cleared by an announcement.

    A main-folder tab that wandered into a neighbour's worktree to look would, on the person's very first
    message, write itself into their claim for good, and "who runs it" would confidently name the wrong
    tab.
    """
    # Two worktrees, not one: the visiting tab, once it writes in a worktree, becomes that worktree's
    # second tab itself, and adoption there would rightly step back for a different reason.
    real_worktrees(tmp_path, {"tab-peek": "feat/tab-peek", "tab-own": "feat/tab-own"})
    board = tmp_path / "board.jsonl"
    main = tmp_path / "repo"
    peek = tmp_path / "tab-peek"
    tab = tmp_path / "tab-own"
    claim(board, peek, "wave9", "12")
    claim(board, tab, "wave9", "17")

    deliver_payload(board, main, "Start", {"session_id": "sess-visitor", "cwd": str(main)})
    deliver_payload(board, peek, "Prompt", {"session_id": "sess-visitor", "cwd": str(peek)})
    assert "session_id" not in claim_of(board, peek, only_open=True).fields, (
        "a tab started in the main folder wrote itself into another worktree's claim"
    )

    deliver_payload(board, tab, "Start", {"session_id": "sess-owner", "cwd": str(tab)})
    deliver_payload(board, tab, "Prompt", {"session_id": "sess-owner", "cwd": str(tab)})
    fields = claim_of(board, tab, only_open=True).fields
    assert fields.get("session_id") == "sess-owner" and fields.get("session_adopted") is True, (
        fields
    )

    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-owner")
    claim(board, tab, "wave9", "17")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    fields = claim_of(board, tab, only_open=True).fields
    assert fields.get("session_id") == "sess-owner" and "session_adopted" not in fields, (
        f"an announcement didn't clear the hook's guess mark: {fields}"
    )


@needs_pwsh
@needs_git
def test_adoption_steps_back_for_another_tab_of_the_tree_and_for_a_closed_claim(
    tmp_path: Path,
) -> None:
    """No adoption if another tab wrote in the worktree today, and none for a released or moved claim.

    Two tabs in a worktree are an ambiguity: choosing for the person isn't allowed. A released or moved
    claim isn't run by this folder any more — a session written into it would name a ghost's tab.
    """
    real_worktrees(
        tmp_path,
        {
            "tab-rival": "feat/tab-rival",
            "tab-done": "feat/tab-done",
            "tab-left": "feat/tab-left",
            "tab-new": "feat/tab-new",
        },
    )
    board = tmp_path / "board.jsonl"
    rival = tmp_path / "tab-rival"
    claim(board, rival, "wave9", "13")
    put_tab_record(
        board, "sess-other", title="Other", title_kind="custom", tree=str(rival).replace("\\", "/")
    )
    mark = put_prompt_mark(board, "sess-other", seconds_ago=3600)

    run_deliver(board, rival, "Prompt", "sess-late")
    assert "session_id" not in claim_of(board, rival, only_open=True).fields, (
        "a session was written in although another tab wrote in the same worktree an hour ago"
    )
    age(mark, 2 * 24 * 3600)
    # The refusal is remembered for two minutes so the tab registry isn't walked on every turn — live them through.
    age_adoption_refusal(board, "sess-late", 180)
    run_deliver(board, rival, "Prompt", "sess-late")
    assert claim_of(board, rival, only_open=True).fields.get("session_id") == "sess-late", (
        "the other tab has been silent for two days, and adoption still didn't happen"
    )

    done = tmp_path / "tab-done"
    claim(board, done, "wave9", "14")
    assert release(board, done).returncode == 0
    run_deliver(board, done, "Prompt", "sess-done")
    assert "session_id" not in claim_of(board, done, only_open=False).fields, (
        "a released claim got a session"
    )

    left = tmp_path / "tab-left"
    claim(board, left, "wave9", "15")
    claim(board, tmp_path / "tab-new", "wave9", "15", "-TakeOver")
    run_deliver(board, left, "Prompt", "sess-left")
    assert "session_id" not in claim_of(board, left, only_open=False).fields, (
        "a moved claim got a session"
    )


@needs_pwsh
@needs_git
def test_a_cleared_context_moves_the_claim_to_the_new_number_of_the_same_tab(
    tmp_path: Path, claude_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Clearing the context gives the tab a new session id — the claim moves to it if the name is the same.

    A clear carries over the name a person gave, but not the id: without the hand-over, "who runs it"
    would print the frozen time of the old id, and the tab listing would call the live tab "no stream
    claimed". Tabs with another name, or with none, don't take the claim — otherwise two tabs in one
    worktree would pull it back and forth on every message.
    """
    real_worktrees(tmp_path, {"tab-clear": "feat/tab-clear"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab-clear"
    write_journal(journal_path(claude_config, "sess-before"), [custom_title("O1-3", "sess-before")])
    write_journal(journal_path(claude_config, "sess-after"), [custom_title("o1-3", "sess-after")])
    write_journal(
        journal_path(claude_config, "sess-stranger"), [custom_title("Other", "sess-stranger")]
    )
    write_journal(journal_path(claude_config, "sess-auto"), [ai_title("O1-3", "sess-auto")])
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-before")
    claim(board, tab, "wave9", "16")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")

    deliver_payload(
        board, tab, "Start", {"session_id": "sess-after", "cwd": str(tab), "source": "clear"}
    )
    assert claim_of(board, tab, only_open=True).fields.get("session_id") == "sess-after", (
        "after a context clear the claim stayed on the same tab's old id"
    )

    for other in ("sess-stranger", "sess-auto", "sess-nameless"):
        deliver_payload(board, tab, "Prompt", {"session_id": other, "cwd": str(tab)})
        assert claim_of(board, tab, only_open=True).fields.get("session_id") == "sess-after", (
            f"tab {other}, with another name or none, took the claim"
        )
    rows = [
        line
        for line in said(run_tool(board, "-Mode", "Who", "-To", "wave9/16"))
        if line.startswith("wave9/16")
    ]
    assert len(rows) == 1 and "session written in by the delivery hook" in rows[0], rows


@needs_pwsh
def test_the_title_is_reread_at_most_every_two_minutes_and_the_record_is_not_rewritten_for_nothing(
    tmp_path: Path, claude_config: Path
) -> None:
    """A human turn costs one touch of the marker: the transcript at most every two minutes, the record only when needed.

    The delivery hook runs on every human message. The message time is the modification time of a small
    marker; the tab record is rewritten only when the folder, worktree or name changed; and a rename
    reaches the listings within two minutes. Listings take the time from the marker.
    """
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "wave9-cheap"
    mine.mkdir()
    session = "sess-cheap"
    journal = journal_path(claude_config, session)
    write_journal(journal, [custom_title("First", session)])

    run_deliver(board, mine, "Prompt", session)
    record_file = tabs_dir(board) / f"{session}.json"
    before = record_file.read_text(encoding="utf-8")
    age(record_file, 3600)
    aged = record_file.stat().st_mtime
    age(prompt_mark(board, session), 3600)

    run_deliver(board, mine, "Prompt", session)
    assert (
        record_file.stat().st_mtime == aged and record_file.read_text(encoding="utf-8") == before
    ), "the tab record was rewritten although nothing in it changed"
    assert time.time() - prompt_mark(board, session).stat().st_mtime < 600, (
        "a human turn didn't touch the marker"
    )

    with journal.open("ab") as handle:
        handle.write((custom_title("Second", session) + "\n").encode("utf-8"))
    run_deliver(board, mine, "Prompt", session)
    assert tab_record(board, session)["title"] == "First", (
        "the transcript was re-read before two minutes passed"
    )
    age(title_cache(board, session), 180)
    run_deliver(board, mine, "Prompt", session)
    assert tab_record(board, session)["title"] == "Second", (
        "the rename didn't arrive even after two minutes"
    )

    stamp = datetime(2026, 1, 2, 3, 4).timestamp()
    os.utime(prompt_mark(board, session), (stamp, stamp))
    assert "last human message 2026-01-02 03:04" in run_tool(board, "-Mode", "Tabs"), (
        "the tab listing didn't take the time from the session marker"
    )


@needs_pwsh
def test_a_missing_journal_is_looked_for_again_only_after_a_pause(
    tmp_path: Path, claude_config: Path
) -> None:
    """No transcript — the cache remembers the miss, and the walk over project folders isn't repeated every turn.

    Some project folders are junctions onto network shares: without a memory of the miss an unreachable
    host would cost a timeout on every message. A session start always looks.
    """
    write_journal(journal_path(claude_config, "sess-exists"), [talk(100)])
    cache = tmp_path / "cache-missing"
    assert (
        ask_titles(tmp_path, ["sess-late-journal"], cache=cache)["sess-late-journal"]["title"] == ""
    )
    remembered = (cache / "sess-late-journal.txt").read_text(encoding="utf-8").split("\n")
    assert remembered[1] == "" and remembered[0].startswith("parallel-streams tab title cache"), (
        remembered
    )

    write_journal(
        journal_path(claude_config, "sess-late-journal"),
        [custom_title("Found", "sess-late-journal")],
    )
    assert (
        ask_titles(tmp_path, ["sess-late-journal"], cache=cache)["sess-late-journal"]["title"] == ""
    ), "the miss wasn't remembered — project folders are walked on every turn"
    assert (
        ask_titles(tmp_path, ["sess-late-journal"], cache=cache, fresh=True)["sess-late-journal"][
            "title"
        ]
        == "Found"
    )

    second = tmp_path / "cache-missing-2"
    assert ask_titles(tmp_path, ["sess-later"], cache=second)["sess-later"]["title"] == ""
    write_journal(journal_path(claude_config, "sess-later"), [custom_title("Later", "sess-later")])
    age(second / "sess-later.txt", 180)
    assert ask_titles(tmp_path, ["sess-later"], cache=second)["sess-later"]["title"] == "Later", (
        "a transcript that appeared after the miss wasn't found even after the pause"
    )


@needs_pwsh
def test_the_short_path_never_passes_a_last_line_that_is_still_being_written(
    tmp_path: Path, claude_config: Path
) -> None:
    """A cut-off last line doesn't move the offset: the next call finishes it.

    The short path of the common case accepts a tail only if it ends with a newline. Otherwise the offset
    would land mid-line, and a rename appended in that same line would never be found.
    """
    session = "sess-torn"
    journal = journal_path(claude_config, session)
    write_journal(journal, [custom_title("One", session), talk(300)])
    cache = tmp_path / "cache-torn"
    assert ask_titles(tmp_path, [session], cache=cache)[session]["title"] == "One"
    whole = journal.stat().st_size

    with journal.open("ab") as handle:
        handle.write(b'{"type":"user","message":{"content":"')
    assert ask_titles(tmp_path, [session], cache=cache)[session]["title"] == "One"
    offset = int((cache / f"{session}.txt").read_text(encoding="utf-8").split("\n")[2])
    assert offset == whole, f"the offset went past the cut-off line: {offset} vs {whole}"

    with journal.open("ab") as handle:
        handle.write(('more"}}\n' + custom_title("Two", session) + "\n").encode("utf-8"))
    assert ask_titles(tmp_path, [session], cache=cache)[session] == {
        "title": "Two",
        "kind": "custom",
    }


# ─── Tab name: finishing touches after the re-review ──────────────────────────────────────────────
#
# One tab under two session ids (a context clear) is one tab in the listings too; a new session's first
# turns find a transcript that appeared after it started; an erased name gives the automatic one with a
# cache as well; costly checks on a human turn remember their answer; an unreadable tab record isn't
# rewritten.


def age_adoption_refusal(board: Path, session: str, seconds: float) -> None:
    """Moves the time of an adoption refusal in the tab record back — so a check "lives through" the memory of it."""
    path = tabs_dir(board) / f"{session}.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record.get("adopt_refused_at"), (
        f"the adoption refusal wasn't remembered in the tab record: {record}"
    )
    record["adopt_refused_at"] = (datetime.now() - timedelta(seconds=seconds)).isoformat(
        timespec="seconds"
    )
    path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")


@needs_pwsh
@needs_git
def test_the_previous_number_of_the_same_tab_is_neither_a_twin_nor_a_second_line(
    tmp_path: Path, claude_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a context clear a tab has two session ids — listings see one tab, and mark a namesake in another worktree.

    The same worktree and the same human-given name are one tab: that's the sign the hook hands a claim
    over by. If a listing counted such records as two, "who runs it" would cry about a second window with
    the same name that doesn't exist, and the tab listing would show the previous id as a line of its own
    with "no stream claimed". Silence is ambiguous here, so a tab with the same name in ANOTHER worktree
    must stay marked.
    """
    real_worktrees(tmp_path, {"tab-once": "feat/tab-once"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab-once"
    write_journal(journal_path(claude_config, "sess-before"), [custom_title("O1-3", "sess-before")])
    write_journal(journal_path(claude_config, "sess-after"), [custom_title("O1-3", "sess-after")])
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-before")
    claim(board, tab, "wave9", "19")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    deliver_payload(board, tab, "Prompt", {"session_id": "sess-before", "cwd": str(tab)})
    deliver_payload(
        board, tab, "Start", {"session_id": "sess-after", "cwd": str(tab), "source": "clear"}
    )
    deliver_payload(board, tab, "Prompt", {"session_id": "sess-after", "cwd": str(tab)})
    assert claim_of(board, tab, only_open=True).fields.get("session_id") == "sess-after"

    rows = [
        line
        for line in said(run_tool(board, "-Mode", "Who", "-To", "wave9/19"))
        if line.startswith("wave9/19")
    ]
    assert len(rows) == 1 and "tab O1-3" in rows[0], rows
    assert "another tab has the same name" not in rows[0], (
        f"the same tab's previous id was called a twin: {rows[0]}"
    )
    listed = said(run_tool(board, "-Mode", "Tabs"))
    named = [line for line in listed if "O1-3" in line]
    assert len(named) == 1, f"one tab stands in the listing as more than one line: {listed}"
    assert "stream wave9/19" in named[0] and "‼️" not in named[0], named
    assert not any("no stream claimed" in line for line in listed), listed

    now = datetime.now().isoformat(timespec="seconds")
    put_tab_record(
        board,
        "sess-namesake",
        title="o1-3",
        title_kind="custom",
        tree="d:/trees/another",
        prompt_at=now,
        seen_at=now,
    )
    rows = [
        line
        for line in said(run_tool(board, "-Mode", "Who", "-To", "wave9/19"))
        if line.startswith("wave9/19")
    ]
    assert len(rows) == 1 and "another tab has the same name" in rows[0], (
        f"a tab with the same name in another worktree isn't marked: {rows}"
    )
    named = [
        line for line in said(run_tool(board, "-Mode", "Tabs")) if "O1-3" in line or "o1-3" in line
    ]
    assert len(named) == 2 and all("‼️ another tab has the same name" in line for line in named), (
        named
    )


@needs_pwsh
@needs_git
def test_a_journal_that_appears_after_the_start_moves_the_claim_on_the_very_next_message(
    tmp_path: Path, claude_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A new session's transcript appeared after it started — the claim moves on the very first message, not after two minutes.

    At a session start after a context clear there is no transcript yet, and the miss is remembered. If
    that memory applied on the first turns too, the claim would stay on the old id until a message came
    more than two minutes later — and the person who gave the task may have left for hours. A transcript
    that appears only after the first message is found on the second one.
    """
    real_worktrees(tmp_path, {"tab-late": "feat/tab-late", "tab-later": "feat/tab-later"})
    board = tmp_path / "board.jsonl"

    late = tmp_path / "tab-late"
    write_journal(journal_path(claude_config, "sess-old"), [custom_title("O2-1", "sess-old")])
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-old")
    claim(board, late, "wave9", "21")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    deliver_payload(
        board, late, "Start", {"session_id": "sess-new", "cwd": str(late), "source": "clear"}
    )
    assert claim_of(board, late, only_open=True).fields.get("session_id") == "sess-old"
    write_journal(journal_path(claude_config, "sess-new"), [custom_title("O2-1", "sess-new")])
    deliver_payload(board, late, "Prompt", {"session_id": "sess-new", "cwd": str(late)})
    assert claim_of(board, late, only_open=True).fields.get("session_id") == "sess-new", (
        "the transcript appeared after the session started, and the claim didn't move on the first message"
    )

    later = tmp_path / "tab-later"
    write_journal(journal_path(claude_config, "sess-first"), [custom_title("O2-2", "sess-first")])
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-first")
    claim(board, later, "wave9", "22")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    deliver_payload(
        board, later, "Start", {"session_id": "sess-second", "cwd": str(later), "source": "clear"}
    )
    deliver_payload(board, later, "Prompt", {"session_id": "sess-second", "cwd": str(later)})
    assert claim_of(board, later, only_open=True).fields.get("session_id") == "sess-first"
    write_journal(journal_path(claude_config, "sess-second"), [custom_title("O2-2", "sess-second")])
    deliver_payload(board, later, "Prompt", {"session_id": "sess-second", "cwd": str(later)})
    assert claim_of(board, later, only_open=True).fields.get("session_id") == "sess-second", (
        "the transcript appeared after the first message, and the second message didn't find it"
    )


@needs_pwsh
def test_the_first_turns_look_past_a_remembered_miss_only_a_few_times(
    tmp_path: Path, claude_config: Path
) -> None:
    """The first turns look for the transcript past the memory of a miss — but not forever.

    A transcript that will never be found (another client, a different config directory) would otherwise
    cost a walk of every project folder on every message — exactly what the memory of a miss is for.
    """
    session = "sess-never"
    cache = tmp_path / "cache-never"
    for _ in range(5):
        assert ask_titles(tmp_path, [session], cache=cache, retry_miss=True)[session]["title"] == ""
    write_journal(journal_path(claude_config, session), [custom_title("Late", session)])
    assert ask_titles(tmp_path, [session], cache=cache, retry_miss=True)[session]["title"] == "", (
        "after five misses in a row the first turns still walk the project folders on every message"
    )
    assert ask_titles(tmp_path, [session], cache=cache, fresh=True)[session]["title"] == "Late"

    soon = "sess-soon"
    early = tmp_path / "cache-soon"
    assert ask_titles(tmp_path, [soon], cache=early)[soon]["title"] == ""
    write_journal(journal_path(claude_config, soon), [custom_title("InTime", soon)])
    assert ask_titles(tmp_path, [soon], cache=early)[soon]["title"] == "", (
        "the miss wasn't remembered"
    )
    assert ask_titles(tmp_path, [soon], cache=early, retry_miss=True)[soon]["title"] == "InTime", (
        "a session's first turn didn't find a transcript that appeared after the miss"
    )


@needs_pwsh
def test_an_erased_human_name_gives_the_automatic_one_with_or_without_the_cache(
    tmp_path: Path, claude_config: Path
) -> None:
    """A human-given name was erased — the automatic one applies, and the cache gives the same answer as no cache.

    The first read stops at the human-given name and never learns the automatic one lying earlier. A cache
    with that gap would answer "not found", and the tab record would put back the previous, erased name —
    the listing would call the tab what the person gave up.
    """
    session = "sess-erased"
    journal = journal_path(claude_config, session)
    write_journal(
        journal, [ai_title("Auto-earlier", session), talk(3000), custom_title("Name", session)]
    )
    cache = tmp_path / "cache-erased"
    assert ask_titles(tmp_path, [session], cache=cache, chunk=1024)[session] == {
        "title": "Name",
        "kind": "custom",
    }

    with journal.open("ab") as handle:
        handle.write((custom_title("", session) + "\n").encode("utf-8"))
    warm = ask_titles(tmp_path, [session], cache=cache, chunk=1024)[session]
    cold = ask_titles(tmp_path, [session], cache=tmp_path / "cache-cold", chunk=1024)[session]
    assert cold == {"title": "Auto-earlier", "kind": "auto"}, cold
    assert warm == cold, (
        f"with a cache the erased name gave something other than without one: {warm} vs {cold}"
    )


@needs_pwsh
@needs_git
def test_a_refused_adoption_is_remembered_so_the_next_turns_do_not_scan_the_tabs_again(
    tmp_path: Path,
) -> None:
    """An adoption that stepped back for another tab of the worktree remembers it for two minutes — the tab registry isn't walked on every turn.

    The check walks the whole tab registry (hundreds of records — tenths of a second) and runs before the
    findings are delivered. Without a memory of the refusal both tabs of the worktree would pay that on
    every message until the claim is announced again. The walk shows in the outcome: the neighbouring tab
    goes silent for two days, and a new walk would adopt the claim.
    """
    real_worktrees(tmp_path, {"tab-memo": "feat/tab-memo"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab-memo"
    claim(board, tab, "wave9", "18")
    put_tab_record(
        board,
        "sess-neighbour",
        title="Neighbour",
        title_kind="custom",
        tree=str(tab).replace("\\", "/"),
    )
    mark = put_prompt_mark(board, "sess-neighbour", seconds_ago=600)

    run_deliver(board, tab, "Prompt", "sess-memo")
    assert "session_id" not in claim_of(board, tab, only_open=True).fields
    assert tab_record(board, "sess-memo").get("adopt_refused_at"), (
        "the adoption refusal wasn't remembered"
    )

    age(mark, 2 * 24 * 3600)
    run_deliver(board, tab, "Prompt", "sess-memo")
    assert "session_id" not in claim_of(board, tab, only_open=True).fields, (
        "the second turn in a row walked the tab registry again — the adoption refusal wasn't remembered"
    )

    age_adoption_refusal(board, "sess-memo", 180)
    run_deliver(board, tab, "Prompt", "sess-memo")
    assert claim_of(board, tab, only_open=True).fields.get("session_id") == "sess-memo", (
        "the memory of the refusal didn't let go even after two minutes"
    )


@needs_pwsh
@needs_git
def test_a_nameless_tab_under_a_named_claim_rereads_its_title_at_most_every_two_minutes(
    tmp_path: Path, claude_config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A nameless tab in a worktree with someone else's named claim doesn't read its transcript tail on every turn.

    The claim hand-over decision asks for this tab's own name on every message of such a tab. An empty
    name kind is no reason to read the transcript tail each time: as with the tab record, at most once in
    two minutes.
    """
    real_worktrees(tmp_path, {"tab-anon": "feat/tab-anon"})
    board = tmp_path / "board.jsonl"
    tab = tmp_path / "tab-anon"
    write_journal(
        journal_path(claude_config, "sess-holder"), [custom_title("Holder", "sess-holder")]
    )
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-holder")
    claim(board, tab, "wave9", "23")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID")
    journal = journal_path(claude_config, "sess-anon")
    write_journal(journal, [talk(200)])

    run_deliver(board, tab, "Prompt", "sess-anon")
    assert tab_record(board, "sess-anon")["title_kind"] == "", tab_record(board, "sess-anon")
    with journal.open("ab") as handle:
        handle.write((ai_title("MadeUp", "sess-anon") + "\n").encode("utf-8"))
    run_deliver(board, tab, "Prompt", "sess-anon")
    assert tab_record(board, "sess-anon")["title"] == "", (
        "a nameless tab read its transcript tail before two minutes were up"
    )

    age(title_cache(board, "sess-anon"), 180)
    run_deliver(board, tab, "Prompt", "sess-anon")
    assert tab_record(board, "sess-anon")["title"] == "MadeUp", (
        "the name didn't arrive even after two minutes"
    )
    assert claim_of(board, tab, only_open=True).fields.get("session_id") == "sess-holder"


def deny_reading(path: Path) -> None:
    """Forbids reading a file — that's how a tab record looks when it couldn't be read for a moment."""
    if os.name == "nt":
        subprocess.run(
            ["icacls", str(path), "/deny", "*S-1-1-0:(RD)"], check=True, capture_output=True
        )
    else:
        path.chmod(0)


def allow_reading(path: Path) -> None:
    if not path.exists():
        return
    if os.name == "nt":
        subprocess.run(["icacls", str(path), "/reset"], check=True, capture_output=True)
    else:
        path.chmod(0o644)


@needs_pwsh
def test_a_tab_record_that_exists_but_cannot_be_read_is_not_rewritten(
    tmp_path: Path, claude_config: Path
) -> None:
    """A tab record exists but couldn't be read — it isn't rewritten on this turn.

    A record rewritten blind would lose its starting tree, and an empty starting tree means "a session from
    before the update": this session's guard against a tab that wandered into someone else's worktree would
    silently switch off. Unreadability here is a read permission denied: an antivirus or a busy file give
    the same refusal, but they can't be reproduced reliably.
    """
    board = tmp_path / "board.jsonl"
    mine = tmp_path / "wave9-locked"
    mine.mkdir()
    write_journal(
        journal_path(claude_config, "sess-locked"), [custom_title("Locked", "sess-locked")]
    )
    run_deliver(board, mine, "Start", "sess-locked")
    record_file = tabs_dir(board) / "sess-locked.json"
    started = tab_record(board, "sess-locked")
    assert started["start_tree"], started

    deny_reading(record_file)
    try:
        try:
            record_file.read_bytes()
            readable = True
        except OSError:
            readable = False
        if readable:
            pytest.skip(
                "the file couldn't be made unreadable — denying permissions doesn't work here"
            )
        run_deliver(board, mine, "Prompt", "sess-locked")
    finally:
        allow_reading(record_file)
    assert tab_record(board, "sess-locked")["start_tree"] == started["start_tree"], (
        "an unreadable tab record was rewritten blind — the starting tree is lost"
    )
    assert not prompt_mark(board, "sess-locked").exists(), (
        "a turn that didn't rewrite the record created the marker"
    )

    run_deliver(board, mine, "Prompt", "sess-locked")
    after = tab_record(board, "sess-locked")
    assert after["start_tree"] == started["start_tree"] and after["prompt_at"], after
    assert prompt_mark(board, "sess-locked").exists()


# Reads a registry with the library and counts every path normalization on the way: all of them go
# through one function, and the stand wraps it with a counter; a second one counts the computations
# of a claim's carried names, which must be one per claim. The worktree list comes from the stand,
# not from git — the count is what is under test, and dozens of real worktrees would cost a minute.
REGISTRY_COST_STAND = r"""param([string]$Lib, [string]$Dir, [int]$Trees)
$ErrorActionPreference = 'Stop'
. $Lib
$script:StandTrees = @(1..$Trees | ForEach-Object {
        [pscustomobject]@{ path = "C:/stand/trees/t$_"; branch = "feat/t$_"; live = $false }
    })
function Get-Worktrees { return $script:StandTrees }
$script:FolderKeys = 0
$script:RealFolderKey = ${function:Get-FolderKey}
function Get-FolderKey {
    param([string]$Path)
    $script:FolderKeys++
    return (& $script:RealFolderKey -Path $Path)
}
$script:CarriedNames = 0
$script:RealCarriedNames = ${function:Get-ClaimCurrentNames}
function Get-ClaimCurrentNames {
    param($Claim)
    $script:CarriedNames++
    return (& $script:RealCarriedNames -Claim $Claim)
}
$claims = @(Get-Claims -Dir $Dir)
"claims=$($claims.Count)"
"superseded=$(@($claims | Where-Object { $_.Superseded }).Count)"
"folder_keys=$($script:FolderKeys)"
"carried_names=$($script:CarriedNames)"
"""


def registry_cost(tmp_path: Path, name: str, claims: int, trees: int) -> dict[str, int]:
    """Reads a registry of `claims` claims beside `trees` worktrees; returns what the stand counted.

    The claims come in pairs on one address, the second taking it over from the first: the second
    pass of the reader then has an edge to draw for every pair, and half the registry ends up
    superseded. The folders of the first `trees` claims are worktrees too, so names are looked up both
    for a folder that has a worktree and for one that doesn't.
    """
    assert pwsh
    folder = tmp_path / name / "streams"
    for pair in range(claims // 2):
        first = f"C:/stand/trees/t{2 * pair + 1}"
        second = f"C:/stand/trees/t{2 * pair + 2}"
        put_claim(
            folder,
            f"first-{pair}",
            **open_claim(
                first,
                stream=str(pair + 1),
                branch=f"feat/t{2 * pair + 1}",
                claimed_at="2026-01-01T10:00:00",
            ),
        )
        put_claim(
            folder,
            f"second-{pair}",
            **open_claim(
                second,
                stream=str(pair + 1),
                branch=f"feat/t{2 * pair + 2}",
                claimed_at="2026-01-01T11:00:00",
                **{TAKEN_FROM_FIELD: first, TAKEN_AT_FIELD: "2026-01-01T11:00:00"},
            ),
        )
    stand = tmp_path / name / "registry-cost-stand.ps1"
    stand.write_text(REGISTRY_COST_STAND, encoding="utf-8")
    done = subprocess.run(
        [
            pwsh,
            "-NoProfile",
            "-File",
            str(stand),
            "-Lib",
            str(COORDINATION_DIR / "lib" / "wave-board-lib.ps1"),
            "-Dir",
            str(folder),
            "-Trees",
            str(trees),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(tmp_path),
        timeout=300,
    )
    assert done.returncode == 0, done.stderr
    counted = dict(line.split("=", 1) for line in done.stdout.split() if "=" in line)
    return {key: int(value) for key, value in counted.items()}


@needs_pwsh
def test_reading_the_registry_costs_the_same_per_claim_however_big_it_grows(
    tmp_path: Path,
) -> None:
    """Reading the registry costs a fixed amount of work PER CLAIM, whatever the registry's size.

    The registry only grows — every released claim stays in it for good — and the delivery hook reads
    all of it on every turn, the commit guard on every commit, under time limits of 15-20 seconds. A
    hook cut off at its limit does nothing at all: no delivery, no liveness mark, no guard, and that
    looks exactly like "the neighbour has nothing to say". The reader used to walk every worktree for
    every claim and every claim for every takeover, normalizing the same paths again each time; with
    hundreds of claims beside dozens of worktrees one read ate most of the hooks' time limit, and
    under load they timed out.

    Work is counted, not timed: the machines this runs on are often fully loaded, and a timing bound
    either fails at random or is too loose to catch anything. A registry four times bigger, beside
    eight times more worktrees, must not cost more normalizations per claim. Nor may a claim's
    carried names be computed more than once: the remembered names used to ask for them again, and
    every record paid for them twice — a constant per claim that a bound on growth can't see, so it
    is counted on its own.
    """
    small = registry_cost(tmp_path, "small", claims=20, trees=5)
    large = registry_cost(tmp_path, "large", claims=80, trees=40)

    assert (small["claims"], large["claims"]) == (20, 80), (
        f"the stand's registry wasn't read whole: {small}, {large}"
    )
    assert (small["superseded"], large["superseded"]) == (10, 40), (
        "the stand's takeovers didn't take — the reader's second pass went unexercised, and the "
        f"count says nothing about it: {small}, {large}"
    )
    per_small = small["folder_keys"] / small["claims"]
    per_large = large["folder_keys"] / large["claims"]
    assert per_large <= per_small + 1, (
        "reading the registry costs more per claim as the registry and the worktree list grow — "
        f"{per_small:.1f} path normalizations per claim at 20 claims and 5 worktrees, "
        f"{per_large:.1f} at 80 claims and 40 worktrees. Every released claim stays in the registry "
        "for good, so this cost only grows, until the hooks reading it run past their time limits "
        "and silently do nothing"
    )
    carried = (small["carried_names"], large["carried_names"])
    assert carried == (small["claims"], large["claims"]), (
        "a claim's carried names are computed more than once per claim — "
        f"{carried[0]} times for 20 claims, {carried[1]} for 80. The loader computes them for the "
        "record anyway and must hand them to the remembered names; let those ask again and every "
        "record pays for its carried names twice"
    )


# ─── The claim cache: reading doesn't open what hasn't changed ───────────────────────────────────
#
# A claim stays in the registry for good, and reading used to open every one of them on every turn of
# a tab and on every commit: at a thousand claims the hooks are cut off at their time limit and
# silently do nothing. So a derived cache lies beside the registry —
# `streams-cache/claims-<recipe>.txt`. Which claims exist is still decided by the folder listing, and
# a cache entry is good only while the claim's file is the same one.
#
# ‼️ A mistake of the cache is not a slow answer but a wrong one, or one silently lost: the hooks end
# on "any surprise — exit with zero". So the checks compare a reading with the cache and one without
# it field by field, types included, and how much work was done they count by the claims OPENED, not
# by time.
#
# One function of the library is checked — `Get-Claims`. Starting the shell on a loaded machine is
# the most expensive thing in the whole suite, so there is one for the whole section: it reads the
# registry at a check's request. The library is loaded anew for every reading and in a clean scope,
# so it has no memory of the previous one — like a new hook process. Separate processes are started
# only where there is no doing without them: a reading gets killed, or several read at once.

CLAIM_CACHE_MARK = "parallel-streams claim cache"

# The cache's numbers live in the library as small functions, so a stand can replace them and not wait.
CLAIM_CACHE_NUMBERS = {
    # How often a long reading puts aside what it has done, seconds.
    "Get-ClaimCacheSaveSeconds": 2,
    # How many re-read claims are not yet a reason to rewrite the file.
    "Get-ClaimCacheRewriteCount": 32,
    # The margin: a claim written later than that is read but not remembered, seconds.
    "Get-ClaimCacheSettleSeconds": 10,
    # How long a cache nobody uses lives, days.
    "Get-ClaimCacheKeepDays": 30,
}

CLAIM_READING_STAND = r"""#Requires -Version 7
param($Ask)
$ErrorActionPreference = 'Stop'
. $Ask.lib
# The library file is changed under already loaded code — that's how an update looks mid-hook.
if ($Ask.swap) { [System.IO.File]::Copy($Ask.swap, $Ask.lib, $true) }

$numbers = [ordered]@{}
foreach ($name in @($Ask.number_names)) {
    $numbers[$name] = if (Test-Path -LiteralPath "function:$name") { & $name } else { $null }
}
if ($null -ne $Ask.save_seconds) { function Get-ClaimCacheSaveSeconds { return $script:Ask.save_seconds } }
if ($null -ne $Ask.rewrite_after) { function Get-ClaimCacheRewriteCount { return $script:Ask.rewrite_after } }
if ($null -ne $Ask.settle_seconds) { function Get-ClaimCacheSettleSeconds { return $script:Ask.settle_seconds } }
if ($null -ne $Ask.alive_hours) { function Get-AliveHours { return $script:Ask.alive_hours } }
if ($null -ne $Ask.patience_ms) {
    function Get-ClaimReadTimeoutMs { param([switch]$Strict) return $script:Ask.patience_ms }
}
# The check, not git, names the worktrees and the tab's place: what's under check is registry reading.
function Get-Worktrees {
    foreach ($tree in @($script:Ask.trees)) {
        [pscustomobject]@{ path = $tree.path; branch = $tree.branch; live = $false }
    }
}
function Get-TreeRoot { param([switch]$Strict) return $script:Ask.root }
function Get-CurrentKeys { return @($script:Ask.own_names) }

$script:CacheDir = [System.IO.Path]::Combine([System.IO.Path]::GetDirectoryName($Ask.dir), 'streams-cache')
function Get-StandCacheHead {
    # The cache file's first line; empty — no file. Share the file for everything: the stand has no
    # right to get in the way of a replacement.
    if (-not [System.IO.Directory]::Exists($script:CacheDir)) { return '' }
    foreach ($file in [System.IO.Directory]::GetFiles($script:CacheDir, 'claims-*.txt')) {
        $reader = [System.IO.StreamReader]::new([System.IO.File]::Open($file, 'Open', 'Read', 'ReadWrite, Delete'))
        try { return $reader.ReadLine() } finally { $reader.Dispose() }
    }
    return ''
}

$script:Opened = [System.Collections.Generic.List[string]]::new()
$script:OnDisk = [System.Collections.Generic.List[int]]::new()
$script:RealRead = ${function:Read-ClaimRecord}
function Read-ClaimRecord {
    param([string]$Path, [switch]$Strict)
    $script:Opened.Add([System.IO.Path]::GetFileNameWithoutExtension($Path))
    if ($script:Opened.Count -eq $script:Ask.at) {
        if ($script:Ask.deed -eq 'kill') {
            # Kill, exactly: neither `finally` nor `catch` runs — that's how the host cuts a hook off.
            [System.Diagnostics.Process]::GetCurrentProcess().Kill()
            Start-Sleep -Seconds 600
        } elseif ($script:Ask.deed -eq 'snapshot') {
            # What would be left on disk had the reading broken off at this claim.
            $null = [System.IO.Directory]::CreateDirectory($script:Ask.aside)
            if ([System.IO.Directory]::Exists($script:CacheDir)) {
                foreach ($file in [System.IO.Directory]::GetFiles($script:CacheDir)) {
                    [System.IO.File]::Copy($file, [System.IO.Path]::Combine($script:Ask.aside, [System.IO.Path]::GetFileName($file)))
                }
            }
        } elseif ($script:Ask.deed -eq 'neighbour') {
            # At this very moment a neighbour finished its reading and put its own file.
            $null = [System.IO.Directory]::CreateDirectory($script:CacheDir)
            [System.IO.File]::Copy($script:Ask.aside, $script:Ask.cache, $true)
        }
    }
    if ($script:Ask.watch) {
        $head = Get-StandCacheHead
        $script:OnDisk.Add($(if ($head) { [int]($head -split ' ')[5] } else { -1 }))
    }
    return (& $script:RealRead @PSBoundParameters @args)
}
$script:Carried = 0
$script:RealCarried = ${function:Get-ClaimCurrentNames}
function Get-ClaimCurrentNames {
    param($Claim)
    $script:Carried++
    return (& $script:RealCarried -Claim $Claim)
}
$script:Recipes = 0
$script:RealRecipe = ${function:Get-ClaimCacheRecipe}
function Get-ClaimCacheRecipe {
    $script:Recipes++
    return (& $script:RealRecipe)
}
if ($Ask.stumble) {
    # The very first request for a state fails: in a reading with the cache it falls on the cache
    # writing.
    $script:Stumbled = $false
    $script:RealState = ${function:Get-ClaimState}
    function Get-ClaimState {
        param($Claim)
        if (-not $script:Stumbled) { $script:Stumbled = $true; throw 'the stand fails mid-read' }
        return (& $script:RealState -Claim $Claim)
    }
}

function Format-StandValue {
    param($Value)
    # The value with its type: "5" as a string and 5 as a number, one item and a list of one are
    # different things.
    if ($null -eq $Value) { return 'empty' }
    $kind = $Value.GetType().Name
    if ($Value -is [string]) { return "$kind «$Value»" }
    if ($Value -is [datetime]) { return "$kind $($Value.ToString('o')) $($Value.Kind)" }
    if ($kind -eq 'PSCustomObject') {
        $fields = foreach ($field in $Value.PSObject.Properties) {
            "$($field.Name)=$(Format-StandValue -Value $field.Value)"
        }
        return "{$($fields -join '; ')}"
    }
    if ($Value -is [System.Collections.IEnumerable]) {
        $items = foreach ($item in $Value) { Format-StandValue -Value $item }
        return "${kind}[$($items -join ', ')]"
    }
    return "$kind $([string]$Value)"
}
function Get-StandPicture {
    param($Claims)
    foreach ($entry in $Claims) {
        $fields = [ordered]@{ claim = [System.IO.Path]::GetFileNameWithoutExtension($entry.File) }
        foreach ($field in $entry.PSObject.Properties) {
            $value = $field.Value
            if ($field.Name -ne 'Record' -and $null -ne $value -and $value.GetType().Name -eq 'PSCustomObject') {
                # A link to a record of this same list: the deciding places compare it with the
                # record, and a double won't do.
                $same = @($Claims | Where-Object { [object]::ReferenceEquals($_, $value) }).Count
                $fields[$field.Name] = "$(if ($same -eq 1) { 'record' } else { 'DOUBLE' }) $([System.IO.Path]::GetFileNameWithoutExtension($value.File))"
            } else {
                $fields[$field.Name] = Format-StandValue -Value $value
            }
        }
        $fields['display line'] = Format-ClaimLine -Claim $entry
        $fields
    }
}

$readings = foreach ($round in @($Ask.rounds)) {
    if ($round.put) { [System.IO.File]::Copy($round.put, $Ask.cache, $true) }
    if ($round.drop) {
        try { [System.IO.File]::Delete($Ask.cache) } catch { $null = $_ }
    }
    $script:Opened.Clear()
    $script:OnDisk.Clear()
    $script:Carried = 0
    $script:Recipes = 0
    $claims = @()
    $refusal = ''
    try {
        $claims = @(Get-Claims -Dir $Ask.dir -Strict:([bool]$Ask.strict))
    } catch {
        $refusal = $_.Exception.Message
    }
    [ordered]@{
        opened  = @($script:Opened)
        on_disk = @($script:OnDisk)
        carried = $script:Carried
        recipes = $script:Recipes
        refusal = $refusal
        picture = @(Get-StandPicture -Claims $claims)
        head    = if ($round.put) { Get-StandCacheHead } else { '' }
    }
}
return [ordered]@{ numbers = $numbers; readings = @($readings) }
"""

# Lives while the section's checks run: a line on input is a request, a line on output is the answer.
# Both lines are made of ASCII characters only, so the console encoding doesn't affect them.
CLAIM_READER_STAND = r"""#Requires -Version 7
param([string]$Reading)
$ErrorActionPreference = 'Stop'
$held = [System.Collections.Generic.List[object]]::new()
while ($null -ne ($line = [Console]::In.ReadLine())) {
    $answer = @{}
    try {
        $ask = $line | ConvertFrom-Json
        if ($ask.verb -eq 'read') {
            $answer = & $Reading $ask
        } elseif ($ask.verb -eq 'date') {
            foreach ($path in @($ask.paths)) {
                if ($null -ne $ask.created) {
                    [System.IO.File]::SetCreationTimeUtc($path, [datetime]::UnixEpoch.AddSeconds($ask.created))
                }
                [System.IO.File]::SetLastWriteTimeUtc($path, [datetime]::UnixEpoch.AddSeconds($ask.written))
            }
        } elseif ($ask.verb -eq 'stamp') {
            $info = [System.IO.FileInfo]::new($ask.path)
            $answer = @{
                length  = $info.Length
                written = ($info.LastWriteTimeUtc - [datetime]::UnixEpoch).TotalSeconds
                created = ($info.CreationTimeUtc - [datetime]::UnixEpoch).TotalSeconds
            }
        } elseif ($ask.verb -eq 'hold') {
            foreach ($path in @($ask.paths)) {
                $held.Add([System.IO.File]::Open($path, 'Open', 'Read', 'None'))
            }
        } elseif ($ask.verb -eq 'free') {
            foreach ($stream in $held) { $stream.Dispose() }
            $held.Clear()
        }
    } catch {
        $answer = @{ failure = "$($_.Exception.Message) $($_.ScriptStackTrace)" }
    }
    [Console]::Out.WriteLine((ConvertTo-Json -InputObject $answer -Compress -Depth 8 -EscapeHandling EscapeNonAscii))
    [Console]::Out.Flush()
}
"""


@dataclass
class Reading:
    """What came out of one reading of the registry."""

    opened: list[str]  # which claims were opened, in order: file names without the extension
    on_disk: list[int]  # how many entries the cache file promised at each opening; -1 — no file
    carried: int  # how many times a claim's carried names were computed
    recipes: int  # how many times the cache recipe was computed
    refusal: str  # what the strict reader refused with; empty — it didn't refuse
    picture: list[dict[str, str]]  # the list of claims: field → value with its type
    head: str  # the cache file's first line after the reading, if a file was planted before it

    @property
    def names(self) -> list[str]:
        return sorted(entry["claim"] for entry in self.picture)

    def of(self, claim: str) -> dict[str, str]:
        """The list's record by the name of its claim's file."""
        found = [entry for entry in self.picture if entry["claim"] == claim]
        assert len(found) == 1, f"the claim '{claim}' is in the list this many times: {len(found)}"
        return found[0]


class ClaimReader:
    """One shell for many readings of the registry. Killed mid-reading, it comes up again by itself."""

    # How long we wait for an answer before deeming the shell hung. With a wide margin: on a machine
    # busy to the limit, merely bringing the shell up takes minutes.
    PATIENCE = 1800

    def __init__(self, home: Path) -> None:
        self.home = home
        self.process: subprocess.Popen[str] | None = None

    def start(self) -> None:
        assert pwsh
        self.home.mkdir(parents=True, exist_ok=True)
        reading = self.home / "claim-reading-stand.ps1"
        reading.write_text(CLAIM_READING_STAND, encoding="utf-8")
        stand = self.home / "claim-reader-stand.ps1"
        stand.write_text(CLAIM_READER_STAND, encoding="utf-8")
        env = dict(os.environ)
        env.pop("CLAUDE_CODE_SESSION_ID", None)
        env["CLAUDE_CONFIG_DIR"] = str(self.home / "claude-config")
        with (self.home / "stderr.txt").open("ab") as errors:
            self.process = subprocess.Popen(
                [pwsh, "-NoProfile", "-File", str(stand), "-Reading", str(reading)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=errors,
                text=True,
                encoding="utf-8",
                cwd=str(self.home),
                env=env,
            )

    def close(self) -> None:
        if self.process is None:
            return
        process, self.process = self.process, None
        try:
            process.communicate(timeout=60)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            process.kill()
            process.wait()

    def send(self, verb: str, **ask: object) -> None:
        if self.process is None:
            self.start()
        assert self.process is not None and self.process.stdin is not None
        self.process.stdin.write(json.dumps({"verb": verb, **ask}) + "\n")
        self.process.stdin.flush()

    def answer(self) -> dict[str, Any] | None:
        """The answer to a request; None — the shell was gone before it answered."""
        assert self.process is not None and self.process.stdout is not None
        watchdog = threading.Timer(self.PATIENCE, self.process.kill)
        watchdog.start()
        try:
            line = self.process.stdout.readline()
        finally:
            watchdog.cancel()
        if not line:
            self.close()
            return None
        said = json.loads(line)
        assert "failure" not in said, f"the stand itself broke down: {said['failure']}"
        return said

    def ask(self, verb: str, **ask: object) -> dict[str, Any]:
        self.send(verb, **ask)
        said = self.answer()
        assert said is not None, "the stand's shell didn't answer: " + (
            self.home / "stderr.txt"
        ).read_text(encoding="utf-8", errors="replace")
        return said

    def reading(self, registry: Path, **stand: object) -> dict[str, object]:
        """A request to read the registry: where it is, what's around it and what to replace."""
        return {
            "lib": str(COORDINATION_DIR / "lib" / "wave-board-lib.ps1"),
            "dir": str(registry),
            "number_names": list(CLAIM_CACHE_NUMBERS),
            "trees": [],
            "root": stand_tree("elsewhere"),
            "own_names": ["elsewhere"],
            "rounds": [{}],
            **stand,
        }

    def read_rounds(self, registry: Path, **stand: object) -> list[Reading]:
        said = self.ask("read", **self.reading(registry, **stand))
        return [Reading(**one) for one in said["readings"]]

    def read(self, registry: Path, **stand: object) -> Reading:
        return self.read_rounds(registry, **stand)[0]

    def date(self, paths: list[Path], written: float, created: float | None = None) -> None:
        """Sets the write time and, if named, the creation time too, where the system can."""
        self.ask("date", paths=[str(path) for path in paths], written=written, created=created)

    def settle(self, registry: Path, *names: str, days: float = 3) -> None:
        """Makes claims long written: the cache remembers only such ones. No names — all at once."""
        paths = [registry / f"{name}.json" for name in names] or sorted(registry.glob("*.json"))
        when = float(int(time.time() - days * 24 * 3600))
        self.date(paths, written=when, created=when)


@pytest.fixture(scope="module")
def claim_reader(tmp_path_factory: pytest.TempPathFactory) -> Iterator[ClaimReader]:
    reader = ClaimReader(tmp_path_factory.mktemp("claim-reader"))
    yield reader
    reader.close()


def stand_tree(name: str) -> str:
    return f"C:/stand/trees/{name}"


def lay_claim(registry: Path, name: str, text: str) -> Path:
    """Puts a claim the way any version of the kit writes it: a side file and a move into place.

    Such a write knows nothing about the cache — exactly like a copy of the kit released before it.
    """
    registry.mkdir(parents=True, exist_ok=True)
    path = registry / f"{name}.json"
    side = registry / f"{name}.tmp-1"
    side.write_bytes(text.encode("utf-8"))
    os.replace(side, path)
    return path


def plain_claim(number: int, **extra: object) -> str:
    """An unremarkable claim at its own address; every third one is released."""
    fields = open_claim(
        stand_tree(f"c{number:02}"),
        stream=str(number),
        branch=f"feat/c{number:02}",
        former_branches=[f"feat/c{number:02}-old"],
        claimed_at="2026-01-10T10:00:00",
        seen_at="2026-01-10T12:00:00",
    )
    if number % 3 == 0:
        fields["state"] = "released"
    return json.dumps({**fields, **extra}, ensure_ascii=False, indent=2)


def lay_plain_claims(reader: ClaimReader, registry: Path, count: int, first: int = 1) -> list[str]:
    """Long written unremarkable claims `c01`, `c02`, …; returns their names."""
    names = [f"c{number:02}" for number in range(first, first + count)]
    for number, name in enumerate(names, start=first):
        lay_claim(registry, name, plain_claim(number))
    reader.settle(registry, *names)
    return names


def cache_dir(registry: Path) -> Path:
    return registry.parent / "streams-cache"


@dataclass
class ClaimCache:
    """The cache file, taken apart by the agreed shape."""

    path: Path
    recipe: str
    lines: list[str]

    @property
    def entries(self) -> list[tuple[str, dict[str, Any]]]:
        """Whose claim → its entry. The claim's file name is told by the value's look, not the field."""
        found = []
        for line in self.lines:
            try:
                entry = json.loads(line)
            except ValueError:
                raise AssertionError(f"a cache line is not strict JSON: {line}") from None
            files = [text for text in entry.values() if str(text).endswith(".json")]
            assert len(files) == 1, f"the claim's file name can't be told in a cache entry: {line}"
            found.append((files[0][: -len(".json")], entry))
        return found

    @property
    def names(self) -> list[str]:
        return sorted(name for name, _ in self.entries)

    def text(self, lines: list[str], entries: int | None = None) -> bytes:
        """A file of these lines with a RIGHT first one: mark, recipe and digest don't give it away."""
        body = "\n".join(lines).encode("utf-8")
        count = len(lines) if entries is None else entries
        head = f"{CLAIM_CACHE_MARK} 1 {self.recipe} {count} {hashlib.sha256(body).hexdigest()}\n"
        return head.encode("utf-8") + body


def claim_cache(registry: Path) -> ClaimCache:
    """The only cache file beside the registry — and a check that its shape is the agreed one.

    The first line: mark, recipe, number of entries, digest of the rest. Then an entry per line.
    """
    folder = cache_dir(registry)
    files = sorted(folder.iterdir()) if folder.exists() else []
    assert files, (
        "no claim cache: reading the registry left no streams-cache/claims-*.txt beside it"
    )
    assert len(files) == 1, f"the cache folder holds extras: {[file.name for file in files]}"
    head, _, body = files[0].read_bytes().partition(b"\n")
    found = re.fullmatch(
        re.escape(CLAIM_CACHE_MARK) + r" 1 ([0-9a-f]{16}) ([0-9]+) ([0-9a-f]{64})",
        head.decode("utf-8", errors="replace"),
    )
    assert found, f"the cache's first line has the wrong shape: {head!r}"
    assert files[0].name == f"claims-{found[1]}.txt", (
        f"{files[0].name}, but the recipe is {found[1]}"
    )
    assert hashlib.sha256(body).hexdigest() == found[3], (
        "the digest in the first line is not of this text"
    )
    lines = body.decode("utf-8").split("\n")
    assert len(lines) == int(found[2]), f"entries promised: {found[2]}, lines there: {len(lines)}"
    return ClaimCache(path=files[0], recipe=found[1], lines=lines)


def read_without_cache(reader: ClaimReader, registry: Path, **stand: object) -> Reading:
    """The full reading to compare with: the cache is put aside and no new one is to be started."""
    folder = cache_dir(registry)
    aside = folder.with_name("streams-cache-aside")
    if folder.exists():
        folder.rename(aside)
    got = reader.read(registry, **{**stand, "rewrite_after": 10**6})
    assert not folder.exists(), "a cache was started though less was re-read than a write is worth"
    if aside.exists():
        aside.rename(folder)
    return got


def assert_same_reading(got: Reading, full: Reading, scene: str) -> None:
    """A reading with the cache gave exactly what a full one does: fields, types, order, refusal."""
    assert got.refusal == full.refusal, f"{scene}: a different refusal — {got.refusal!r}"
    order = [entry["claim"] for entry in got.picture]
    assert order == [entry["claim"] for entry in full.picture], f"{scene}: a different claim list"
    differences = [
        f"{theirs['claim']}, {name}: {mine.get(name)} instead of {theirs.get(name)}"
        for mine, theirs in zip_longest(got.picture, full.picture)
        for name in {**theirs, **mine}
        if mine.get(name) != theirs.get(name)
    ]
    assert not differences, f"{scene}: the reading parted with the full one\n" + "\n".join(
        differences
    )


def every_kind_of_claim() -> dict[str, str]:
    """A claim of every kind a registry ever holds: file name → text."""

    def at(hour: int) -> str:
        return f"2026-01-10T{hour}:00:00"

    def move(tree: str, hour: int) -> dict[str, object]:
        return {TAKEN_FROM_FIELD: tree, TAKEN_AT_FIELD: at(hour)}

    old: dict[str, object] = {"claimed_at": at(10), "seen_at": at(12)}
    fields: dict[str, dict[str, object]] = {
        "live": open_claim(
            stand_tree("live"),
            stream="1",
            branch="feat/live",
            former_branches=["feat/live-now", "feat/live-old"],
            claimed_at=at(10),
            seen_at=hours_ago(1),
        ),
        "own": open_claim(
            stand_tree("own"),
            stream="2",
            branch="feat/own",
            former_branches=["feat/shared-old"],
            claimed_at=at(10),
            seen_at=hours_ago(2),
        ),
        # The stream's name looks like a time: JSON parsing turns such a string into a date.
        "silent": open_claim(
            stand_tree("silent"),
            stream="3",
            branch="feat/silent",
            former_branches=["feat/shared-old", "feat/silent-old"],
            name="2026-08-24T10:00:00",
            tasks="1-3",
            **old,
        ),
        "released": open_claim(
            stand_tree("done"),
            wave="wave8",
            stream="1",
            state="released",
            branch="feat/done",
            former_branches=["2026-09-04T01:02:03", "feat/done-old"],
            released_at="2026-01-11T10:00:00Z",
            **old,
        ),
        # The address was taken; the taker named the former folder with other slashes and letter case.
        "former": open_claim(stand_tree("a"), wave="wave7", stream="1", branch="feat/a", **old),
        "taker": open_claim(
            stand_tree("b"),
            wave="wave7",
            stream="1",
            branch="feat/b",
            **{**old, "claimed_at": at(11), **move("c:\\Stand\\Trees\\A\\", 11)},
        ),
        # A chain of takeovers.
        "chain-1": open_claim(stand_tree("c1"), wave="wave7", stream="2", branch="feat/c1", **old),
        "chain-2": open_claim(
            stand_tree("c2"),
            wave="wave7",
            stream="2",
            branch="feat/c2",
            **{**old, "claimed_at": at(11), **move(stand_tree("c1"), 11)},
        ),
        "chain-3": open_claim(
            stand_tree("c3"),
            wave="wave7",
            stream="2",
            branch="feat/c3",
            **{**old, "claimed_at": at(12), **move(stand_tree("c2"), 12)},
        ),
        # A past takeover: `e` took the address from `d` and moved to another stream, and `f` took
        # the address.
        "abandoned": open_claim(stand_tree("d"), wave="wave7", stream="3", branch="feat/d", **old),
        "moved-on": open_claim(
            stand_tree("e"),
            wave="wave7",
            stream="4",
            branch="feat/e",
            **{**old, "claimed_at": at(12)},
            **{
                PAST_TAKEOVERS_FIELD: [
                    {"wave": "wave7", "stream": "3", **move(stand_tree("d"), 11)},
                ]
            },
        ),
        "latest": open_claim(
            stand_tree("f"),
            wave="wave7",
            stream="3",
            branch="feat/f",
            **{**old, "claimed_at": at(13), **move(stand_tree("e"), 13)},
        ),
        # Wave and stream names people actually write.
        "sprint": open_claim(stand_tree("s1"), wave="Sprint Alpha!", stream="S3", **old),
        "date": {**open_claim(stand_tree("s2"), wave="2026-08-24", **old), "stream": 5},
        "plan": open_claim(stand_tree("s3"), wave="plans/2026-01-01-wave12-x.md", stream="3B"),
        # Fields of every sort and the characters a careless one-line write breaks on.
        "motley": open_claim(
            stand_tree("s4"),
            stream="9",
            state="released",
            name='a quote " and a backslash \\ and a line\n\t end, }\n{ and a \u2028 break',
            files=["a.py"],
            nothing=None,
            no_items=[],
            yes=True,
            share=0.5,
            big=12345678901,
            inside={"when": "2026-01-10T10:00:00+05:00", "deeper": [{"n": 1}, []]},
            **old,
        ),
    }
    texts = {name: json.dumps(body, ensure_ascii=False) for name, body in fields.items()}
    # The kit writes a claim with indents and its system's line breaks, and people edit it by hand too.
    for name in ("live", "moved-on"):
        texts[name] = json.dumps(fields[name], ensure_ascii=False, indent=2)
    texts["motley"] = json.dumps(fields["motley"], ensure_ascii=False, indent=2).replace(
        "\n", "\r\n"
    )
    texts["date"] = "\ufeff" + texts["date"]
    return texts


def in_short(entry: dict[str, str]) -> str:
    """A record's deciding fields in one line, without types: that's how the eye checks them too."""

    def said(field: str) -> str:
        texts = re.findall("«([^»]*)»", entry[field])
        return ", ".join(texts) if texts else entry[field].partition(" ")[2]

    parts = [f"{said('WaveKey')}/{said('StreamKey')}", said("State")]
    if said("Closed") == "True":
        parts.append("closed")
    for title, field in (
        ("carries", "Current"),
        ("remembers", "Remembered"),
        ("answers to", "Keys"),
        ("silenced", "Silenced"),
        ("taken by", "TakenBy"),
        ("address led by", "AddressLedBy"),
        ("chain end", "AddressChainEnd"),
    ):
        if said(field):
            parts.append(f"{title}: {said(field)}")
    return "; ".join(parts)


# What every claim of the scene must become with a live tree `live` around and the tab in `own`.
KINDS_OF_CLAIM_AS_READ = {
    "live": "wave9/1; live; carries: live, live-now; remembers: live-old; "
    "answers to: live, live-now, live-old",
    "own": "wave9/2; live; carries: own, own-now; remembers: shared-old; answers to: own, own-now; "
    "silenced: shared-old",
    "silent": "wave9/3; silent; carries: silent; remembers: shared-old, silent-old; "
    "answers to: silent, silent-old; silenced: shared-old",
    "released": "wave8/1; released; closed; carries: done; remembers: 2026 01:02:03, done-old; "
    "silenced: done, 2026 01:02:03, done-old",
    "former": "wave7/1; superseded; closed; carries: a; silenced: a; taken by: taker; "
    "address led by: taker; chain end: taker",
    "taker": "wave7/1; silent; carries: b; answers to: b",
    "chain-1": "wave7/2; superseded; closed; carries: c1; silenced: c1; taken by: chain-2; "
    "address led by: chain-3; chain end: chain-3",
    "chain-2": "wave7/2; superseded; closed; carries: c2; silenced: c2; taken by: chain-3; "
    "address led by: chain-3; chain end: chain-3",
    "chain-3": "wave7/2; silent; carries: c3; answers to: c3",
    "abandoned": "wave7/3; superseded; closed; carries: d; silenced: d; taken by: moved-on; "
    "address led by: latest; chain end: latest",
    "moved-on": "wave7/4; silent; carries: e; answers to: e",
    "latest": "wave7/3; silent; carries: f; answers to: f",
    "sprint": "sprint-alpha/3; silent; carries: s1; answers to: s1",
    "date": "2026-08-24/5; silent; carries: s2; answers to: s2",
    "plan": "wave12/3b; silent; carries: s3; answers to: s3",
    "motley": "wave9/9; released; closed; carries: s4; silenced: s4",
}


@needs_pwsh
def test_the_cached_reading_of_the_registry_equals_the_full_one(
    tmp_path: Path, claim_reader: ClaimReader
) -> None:
    """A reading with the cache can't be told from a full one: every field with its type, the order
    of records and the display line.

    The registry holds a claim of every kind. It is read without the cache, with an empty one (that
    reading is what starts it) and with a ready one; tolerantly and strictly. Everything rests on this
    equality: the kit's deciding places are untouched and get the same list as before. Comparing
    readings only with each other is not enough — an equally wrong answer would pass — so the deciding
    fields are also written out by name.
    """
    registry = tmp_path / "streams"
    texts = every_kind_of_claim()
    for name, text in texts.items():
        lay_claim(registry, name, text)
    claim_reader.settle(registry)
    world = {
        "trees": [
            {"path": stand_tree("live"), "branch": "feat/live-now"},
            {"path": stand_tree("own"), "branch": "feat/own"},
        ],
        "root": stand_tree("own"),
        "own_names": ["own-now", "own"],
    }

    full = read_without_cache(claim_reader, registry, **world)
    assert sorted(full.opened) == sorted(texts), "the full reading didn't open every claim"
    assert full.names == sorted(texts), "the full reading lost a claim"
    assert {entry["claim"]: in_short(entry) for entry in full.picture} == KINDS_OF_CLAIM_AS_READ

    cold = claim_reader.read(registry, rewrite_after=0, **world)
    assert_same_reading(cold, full, "no cache yet")
    assert claim_cache(registry).names == sorted(texts), "not every claim was remembered"
    for strict in (False, True):
        warm = claim_reader.read(registry, rewrite_after=0, strict=strict, **world)
        assert_same_reading(warm, full, f"the cache is ready, strict reading: {strict}")
        assert warm.opened == [], f"claims unchanged, yet they were opened: {warm.opened}"


@needs_pwsh
def test_a_changed_an_added_and_a_deleted_claim_are_seen_through_the_cache(
    tmp_path: Path, claim_reader: ClaimReader
) -> None:
    """An edit, a new claim and a deletion are seen by the very next reading, though the cache is
    ready and knows nothing of them.

    They are written by a side file and a move — that's how any released version of the kit writes,
    and it doesn't touch the cache at that. Copies of earlier versions work beside the new one for
    months, and nothing can make them report a write: the reading itself must see it, by the folder
    listing.
    """
    registry = tmp_path / "streams"
    names = lay_plain_claims(claim_reader, registry, 5)
    claim_reader.read(registry, rewrite_after=0)
    assert claim_cache(registry).names == names

    lay_claim(registry, "c01", plain_claim(1, state="released", name="released"))
    lay_claim(registry, "c06", plain_claim(6))
    (registry / "c02.json").unlink()
    full = read_without_cache(claim_reader, registry)
    assert full.names == ["c01", "c03", "c04", "c05", "c06"]
    assert full.of("c01")["Closed"] == "Boolean True", full.of("c01")

    warm = claim_reader.read(registry, rewrite_after=0)
    assert_same_reading(warm, full, "after an edit, an addition and a deletion")
    assert sorted(warm.opened) == ["c01", "c06"], (
        f"only the edited and the new one were to be opened, yet these were: {warm.opened}"
    )

    # Once settled, they are remembered too. The edited claim's former entry and the deleted one's
    # entry go away: left in place, the first would argue with the new one, the second live for ever.
    claim_reader.settle(registry, "c01", "c06")
    claim_reader.read(registry, rewrite_after=0)
    assert claim_cache(registry).names == full.names, (
        "entries of the former kind stayed in the cache"
    )
    again = claim_reader.read(registry, rewrite_after=0)
    assert_same_reading(again, full, "the edited and the new one are remembered")
    assert again.opened == []


@needs_pwsh
def test_a_claim_rewritten_with_the_same_length_and_time_is_seen(
    tmp_path: Path, claim_reader: ClaimReader
) -> None:
    """A new text of the same length and with the same write time is still a new text.

    Rewrites within one clock tick do happen, and a write time may even go back: a claim was taken
    out of a copy. So the length, the write time and the creation time are compared, and compared for
    EQUALITY, not for "isn't it newer".
    """
    registry = tmp_path / "streams"
    lay_plain_claims(claim_reader, registry, 3)
    written = float(int(time.time() - 5 * 24 * 3600))
    path = lay_claim(registry, "c01", plain_claim(1, name="name A"))
    claim_reader.date([path], written=written, created=written)
    claim_reader.read(registry, rewrite_after=0)
    kept = claim_reader.ask("stamp", path=str(path))
    assert claim_cache(registry).names == ["c01", "c02", "c03"]

    def rewritten(name: str, written: float, created: float) -> dict[str, Any]:
        """Rewrites the claim, sets its times and checks the reading saw the new name."""
        lay_claim(registry, "c01", plain_claim(1, name=name))
        claim_reader.date([path], written=written, created=created)
        stamp = claim_reader.ask("stamp", path=str(path))
        if stamp != kept:
            # The cache isn't rewritten: every next edit is checked against the same remembered entry.
            # So the threshold isn't zero — yet below the claim count: at or under it, no cache is read.
            got = claim_reader.read(registry, rewrite_after=1)
            assert got.of("c01")["Record"].count(f"name=String «{name}»") == 1, (
                f"the edit went unnoticed: was {kept}, became {stamp}, read {got.of('c01')}"
            )
            assert got.opened == ["c01"]
        return stamp

    longer = rewritten("name Bb", written, written)
    assert longer["written"] == kept["written"] and longer["length"] != kept["length"]
    older = rewritten("name C", written - 1, written)
    assert older["length"] == kept["length"] and older["written"] < kept["written"]
    twin = rewritten("name D", written, written + 24 * 3600)
    assert (twin["length"], twin["written"]) == (kept["length"], kept["written"])
    if twin == kept:
        pytest.skip(
            "the creation time is not its own here (on Linux .NET gives the write time instead): a "
            "file of the same length and write time can't be told from the former one by anything"
        )


@needs_pwsh
def test_a_claim_written_a_moment_ago_is_read_but_not_kept(
    tmp_path: Path, claim_reader: ClaimReader
) -> None:
    """A claim written a moment ago is read but not remembered — neither by its write time nor by its
    creation time.

    It may be rewritten once more within the same clock tick with the same length, and then the
    remembered former text would look right for ever. The margin is checked by replacing it: ten days
    instead of ten seconds — and five days ago becomes "just now". There is nothing to wait for, and a
    slow machine doesn't affect the outcome.
    """
    registry = tmp_path / "streams"
    lay_plain_claims(claim_reader, registry, 4)
    now, day = float(int(time.time())), 24 * 3600
    old, ahead = now - 20 * day, now + 5 * day
    times = {
        "c01": (old, old),
        "c02": (ahead, old),
        "c03": (old, ahead),
        "c04": (now - 5 * day, old),
    }
    for name, (written, created) in times.items():
        claim_reader.date([registry / f"{name}.json"], written=written, created=created)
    # Where a creation time can't be set, "created just now" is simply a long written claim.
    stamps = {
        name: claim_reader.ask("stamp", path=str(registry / f"{name}.json")) for name in times
    }

    def settled(margin: float) -> list[str]:
        return [
            name
            for name, stamp in stamps.items()
            if max(stamp["written"], stamp["created"]) <= now - margin
        ]

    full = read_without_cache(claim_reader, registry)
    cold = claim_reader.read(registry, rewrite_after=0)
    assert_same_reading(cold, full, "some claims were written just now")
    assert claim_cache(registry).names == settled(10), "the wrong claims were remembered"
    assert "c04" in settled(10) and "c02" not in settled(10), "the scene is built wrong"

    warm = claim_reader.read(registry, rewrite_after=0)
    assert_same_reading(warm, full, "claims written just now are read anew")
    assert sorted(warm.opened) == sorted(set(times) - set(settled(10)))

    shutil.rmtree(cache_dir(registry))
    claim_reader.read(registry, rewrite_after=0, settle_seconds=10 * day)
    assert claim_cache(registry).names == settled(10 * day), (
        "the margin doesn't work: a claim younger than it was remembered"
    )
    assert "c04" not in settled(10 * day), "the scene is built wrong"


def one_byte_changed(good: bytes) -> bytes:
    """One letter inside a branch name: the file still parses, and the answer from it is wrong."""
    at = good.index(b"feat/c01-old") + len(b"feat/c01-")
    return good[:at] + bytes([good[at] ^ 1]) + good[at + 1 :]


# Damage → what the cache file becomes. None — not damage of the file's text, the check arranges it.
CLAIM_CACHE_DAMAGE: dict[str, Any] = {
    "no file": None,
    "a folder instead of the file": None,
    "the file is held": None,
    "a failure mid-read": None,
    "an empty file": lambda cache, good: b"",
    "cut off halfway": lambda cache, good: good[: len(good) // 2],
    "one byte replaced": lambda cache, good: one_byte_changed(good),
    "a foreign mark": lambda cache, good: good.replace(b"claim cache 1 ", b"claim cache 0 ", 1),
    "a foreign recipe": lambda cache, good: good.replace(cache.recipe.encode(), b"0" * 16, 1),
    "not as many entries as promised": lambda cache, good: cache.text(
        cache.lines, len(cache.lines) - 1
    ),
    "a right digest but unparsable": lambda cache, good: cache.text(
        [*cache.lines[:-1], cache.lines[-1][:-3]]
    ),
    "a right digest but not entries": lambda cache, good: cache.text(["null", "7", '"x"', "[]"]),
}


@needs_pwsh
@pytest.mark.parametrize("damage", CLAIM_CACHE_DAMAGE)
def test_a_damaged_cache_is_no_cache(
    tmp_path: Path, claim_reader: ClaimReader, damage: str
) -> None:
    """Whatever happens to the cache file, the reading answers right, doesn't break down and starts
    the file anew.

    ‼️ An exception that leaves the registry reading is swallowed by the hooks, and they exit with
    zero: a spoiled cache would silently switch off the guard in every tab. So any trouble with the
    cache, mid-work with an already accepted entry included, means one thing: there is no cache, read
    everything.
    """
    registry = tmp_path / "streams"
    names = lay_plain_claims(claim_reader, registry, 4)
    full = read_without_cache(claim_reader, registry, strict=True)
    claim_reader.read(registry, rewrite_after=0)
    cache = claim_cache(registry)
    good = cache.path.read_bytes()

    if damage == "no file":
        cache.path.unlink()
    elif damage == "a folder instead of the file":
        cache.path.unlink()
        cache.path.mkdir()
    elif damage == "the file is held":
        claim_reader.ask("hold", paths=[str(cache.path)])
    elif damage != "a failure mid-read":
        broken = CLAIM_CACHE_DAMAGE[damage](cache, good)
        assert broken != good, "the scene is built wrong: the file stayed as it was"
        cache.path.write_bytes(broken)

    try:
        got = claim_reader.read(
            registry, rewrite_after=0, strict=True, stumble=damage == "a failure mid-read"
        )
    finally:
        claim_reader.ask("free")
    assert_same_reading(got, full, damage)
    assert set(got.opened) == set(names), f"a spoiled cache was trusted: opened {got.opened}"

    if damage == "a folder instead of the file":
        # While the folder is there, there's no place for the file; the reading works all the same.
        cache.path.rmdir()
        claim_reader.read(registry, rewrite_after=0)
    assert claim_cache(registry).names == names, "the cache wasn't started anew"
    assert claim_reader.read(registry, rewrite_after=0).opened == []


def stored_fields(
    entry: dict[str, Any], own_text: dict[str, Any], above: tuple[str, ...] = ()
) -> Iterator[tuple[tuple[str, ...], Any]]:
    """Every stored field of a cache entry: path and value. The claim's own text is not entered."""
    for name, value in entry.items():
        yield (*above, name), value
        if isinstance(value, dict) and value != own_text:
            yield from stored_fields(value, own_text, (*above, name))


def values_of_another_type(value: object) -> list[object]:
    """What to put in a field so its kind becomes foreign: string, string list, flag, object."""
    if isinstance(value, bool):
        return [None, "yes"]
    if isinstance(value, str):
        return [None, 7, ["x"]]
    if isinstance(value, list):
        return [None, "x", [7]]
    if isinstance(value, dict):
        return [None, "x", ["x"]]
    return [7]


def with_field(entry: dict[str, Any], path: tuple[str, ...], change: Any) -> dict[str, Any]:
    """A copy of the entry where field `path` is replaced by what `change(name, value)` returns."""
    here, deeper = path[0], path[1:]
    changed: dict[str, Any] = {}
    for name, value in entry.items():
        if name != here:
            changed[name] = value
        elif deeper:
            changed[name] = with_field(value, deeper, change)
        else:
            changed.update(change(name, value))
    return changed


def entries_of_another_shape(entry: dict[str, Any], own_text: dict[str, Any]) -> dict[str, Any]:
    """All spoiled shapes of one cache entry: how it is spoiled → the entry itself.

    Field names are taken from the entry: which they are is the library's call, and a new field gets
    here by itself.
    """
    shapes: dict[str, Any] = {"an extra field in the entry": {**entry, "Extra": "x"}}
    for path, value in stored_fields(entry, own_text):
        name = ".".join(path)
        shapes[f"{name}: no field"] = with_field(entry, path, lambda key, _: {})
        shapes[f"{name}: the field is named otherwise"] = with_field(
            entry, path, lambda key, old: {f"{key}2": old}
        )
        for other in values_of_another_type(value):
            said = json.dumps(other, ensure_ascii=False)
            shapes[f"{name}: instead of the value {said}"] = with_field(
                entry, path, lambda key, _, other=other: {key: other}
            )
        if isinstance(value, dict) and value != own_text:
            shapes[f"{name}: an extra field inside"] = with_field(
                entry, path, lambda key, old: {key: {**old, "Extra": "x"}}
            )
    return shapes


@needs_pwsh
def test_a_cached_entry_of_another_shape_is_no_cache(
    tmp_path: Path, claim_reader: ClaimReader
) -> None:
    """An entry with a missing, extra or renamed field, or a value of a foreign kind — no cache.

    ‼️ The quietest of the cache's troubles. Mark, recipe and digest are right, and the shell doesn't
    break on a missing field — it answers with emptiness: a released claim without its closedness flag
    read as open, a claim without a wave took no number. There was no error in either case, there was
    a wrong answer. There is nothing to catch here, so an entry's shape is checked before it is
    believed, and EVERY entry's: the one spoiled here is the last.
    """
    registry = tmp_path / "streams"
    names = lay_plain_claims(claim_reader, registry, 2, first=2)
    full = read_without_cache(claim_reader, registry)
    assert full.of("c03")["Closed"] == "Boolean True", "the scene is built wrong: c03 not released"
    claim_reader.read(registry, rewrite_after=0)
    cache = claim_cache(registry)
    entries = dict(cache.entries)

    # First we plant a file reassembled without harm: it must be believed. Otherwise refusing all the
    # rest would speak not of an entry's shape but of the stand being unable to assemble a good file.
    files = {
        "no harm": cache.text([json.dumps(one, ensure_ascii=False) for one in entries.values()])
    }
    seen: set[frozenset[tuple[str, ...]]] = set()
    for name in reversed(names):
        own_text = json.loads((registry / f"{name}.json").read_text(encoding="utf-8"))
        fields = frozenset(path for path, _ in stored_fields(entries[name], own_text))
        if fields in seen:
            continue
        seen.add(fields)
        for harm, broken in entries_of_another_shape(entries[name], own_text).items():
            whole = [one for other, one in entries.items() if other != name]
            files[f"{name}, {harm}"] = cache.text(
                [json.dumps(one, ensure_ascii=False) for one in [*whole, broken]]
            )
    rounds = []
    for number, content in enumerate(files.values()):
        file = tmp_path / f"cache-{number:03}.txt"
        file.write_bytes(content)
        rounds.append({"put": str(file)})
    readings = claim_reader.read_rounds(
        registry, rewrite_after=0, cache=str(cache.path), rounds=rounds
    )

    untouched, *damaged = readings
    assert_same_reading(untouched, full, "no harm")
    assert untouched.opened == [], "a good file wasn't believed — the rest says nothing about harm"
    assert len(damaged) > 10, f"suspiciously few stored fields: {list(files)}"
    faults = []
    for (harm, put), got in zip_longest(list(files.items())[1:], damaged):
        if got.refusal or got.picture != full.picture:
            faults.append(f"{harm}: A DIFFERENT ANSWER {got.refusal}")
        elif sorted(got.opened) != names:
            faults.append(f"{harm}: the entry was believed, opened only {got.opened}")
        elif got.head.encode("ascii") == put.partition(b"\n")[0]:
            faults.append(f"{harm}: the spoiled file stayed in place")
    assert not faults, "a cache of a foreign shape was believed:\n" + "\n".join(faults)


def library_with_a_note_in(text: str, function: str) -> str:
    """The library's text with one extra comment line at the end of the named function."""
    start = text.index(f"function {function} {{")
    end = text.index("\n}", start)
    return text[:end] + "\n    # a stand's edit" + text[end:]


@needs_pwsh
def test_any_edit_of_the_library_starts_its_own_cache(
    tmp_path: Path, claim_reader: ClaimReader
) -> None:
    """Any edit of the library, even of a comment, starts its own cache file, and the former one is
    not believed.

    Were there a list of "functions the stored data depends on" to edit, one day it would be
    forgotten: a new version refuses a claim the former one accepted, and the former one's cache says
    "accepted". So the recipe is a digest of the whole LOADED text. Not of the path: every worktree
    has its own copy of the kit, and identical ones must share one cache. And not of the file on disk:
    an update replaces it under a hook already at work, and that one would put entries of the former
    kind under the new one's name.
    """
    registry = tmp_path / "streams"
    names = lay_plain_claims(claim_reader, registry, 3)
    ours, twin = tmp_path / "kit" / "lib", tmp_path / "copy-of-kit" / "lib"
    for folder in (ours, twin):
        shutil.copytree(COORDINATION_DIR / "lib", folder)
    library = twin / "wave-board-lib.ps1"
    text = library.read_bytes().decode("utf-8")

    def files() -> set[str]:
        return {path.name for path in cache_dir(registry).glob("*")}

    claim_reader.read(registry, rewrite_after=0, lib=str(ours / library.name))
    assert claim_cache(registry).names == names
    same = claim_reader.read(registry, rewrite_after=0, lib=str(library))
    assert same.opened == [], (
        "the same library in another folder didn't know the cache — the recipe depends on the path"
    )

    known = files()
    for function in ("Read-ClaimRecord", "Get-ClaimState", "Format-ClaimLine"):
        library.write_bytes(library_with_a_note_in(text, function).encode("utf-8"))
        got = claim_reader.read(registry, rewrite_after=0, lib=str(library))
        assert sorted(got.opened) == names, (
            f"after an edit of {function} the former library's cache was believed: {got.opened}"
        )
        assert len(files() - known) == 1, f"an edit of {function} gave no cache file of its own"
        known = files()

    other = text + "\nfunction Get-WaveKey { param([string]$Raw) return 'another-wave' }\n"
    library.write_bytes(other.encode("utf-8"))
    got = claim_reader.read(registry, rewrite_after=0, lib=str(library))
    assert {entry["WaveKey"] for entry in got.picture} == {"String «another-wave»"}, (
        "the new library answered with keys the former one had computed"
    )

    # The library file was changed when the old text is already loaded: the cache is still its own.
    known = files()
    update = tmp_path / "update.ps1"
    update.write_bytes((text + "\n# the next version\n").encode("utf-8"))
    caught = claim_reader.read(
        registry, rewrite_after=0, lib=str(ours / library.name), swap=str(update)
    )
    assert caught.opened == [], "the recipe was taken from disk, not from the loaded code"
    assert files() == known, "the loaded old code started a cache under the new library's name"


def thaw(registry: Path, snapshot: Path) -> None:
    """Returns the cache folder to what lay on disk at the moment of the snapshot."""
    shutil.rmtree(cache_dir(registry), ignore_errors=True)
    shutil.copytree(snapshot, cache_dir(registry))


@needs_pwsh
def test_a_killed_reading_leaves_a_cache_and_the_next_opens_only_the_rest(
    tmp_path: Path, claim_reader: ClaimReader
) -> None:
    """A reading killed halfway is not lost: the next one opens only the rest, and the chain closes.

    A full reading costs more than a hook's time limit — that's what the cache is for. Were it saved
    only at the end, a cut off reading would leave nothing, the next one would be cut off at the same
    place, and so on until the first quiet minute: the hooks are silent exactly when needed.

    The first reading is killed for real, at the seventh claim. The second "breaks off" by a snapshot
    of the cache folder at the same moment: the same lies on disk, with no extra start of the shell.
    """
    registry = tmp_path / "streams"
    names = lay_plain_claims(claim_reader, registry, 16)
    full = read_without_cache(claim_reader, registry)
    pace = {"rewrite_after": 2, "save_seconds": 0}

    claim_reader.send("read", **claim_reader.reading(registry, at=7, deed="kill", **pace))
    assert claim_reader.answer() is None, "the reading wasn't killed — the rest says nothing"
    first = claim_cache(registry).names
    assert 3 <= len(first) <= 6, f"of the six read, {len(first)} were put aside: {first}"

    snapshot = tmp_path / "snapshot"
    second = claim_reader.read(registry, at=7, deed="snapshot", aside=str(snapshot), **pace)
    assert_same_reading(second, full, "a reading on top of what was put aside")
    assert sorted(second.opened) == sorted(set(names) - set(first)), (
        f"put aside {first}, yet opened {second.opened}"
    )
    thaw(registry, snapshot)
    saved = claim_cache(registry).names
    assert set(first) < set(saved), f"the second reading lost what the first put: {first} → {saved}"
    assert len(saved) >= len(first) + 3, f"the second reading put aside little: {first} → {saved}"

    third, last = claim_reader.read_rounds(registry, rounds=[{}, {}], **pace)
    assert_same_reading(third, full, "a reading that got to the end")
    assert sorted(third.opened) == sorted(set(names) - set(saved))
    assert_same_reading(last, full, "after a chain of cut off readings")
    assert len(last.opened) <= 2, f"the chain didn't close into a full cache: opened {last.opened}"


@needs_pwsh
def test_progress_is_saved_by_the_clock_and_never_over_a_fuller_file(
    tmp_path: Path, claim_reader: ClaimReader
) -> None:
    """Putting aside what is done doesn't mean writing the file over and over, nor wiping out a
    neighbour's work.

    The time since the last save isn't up — there is no file at all until the reading ends. It is up,
    and meanwhile a neighbour has put a file fuller than ours — it is left alone to the end of the
    reading. A poorer one — ours is put over it.
    """
    registry = tmp_path / "streams"
    names = lay_plain_claims(claim_reader, registry, 12)
    pace = {"rewrite_after": 2, "save_seconds": 0, "watch": True}

    patient = claim_reader.read(registry, **{**pace, "save_seconds": 3600})
    cache = claim_cache(registry)
    assert cache.names == names, "a reading that got to the end didn't save everything"
    assert patient.on_disk == [-1] * 12, (
        f"the time wasn't up, yet the cache file was written mid-read: {patient.on_disk}"
    )

    fuller, poorer = tmp_path / "fuller.txt", tmp_path / "poorer.txt"
    fuller.write_bytes(cache.path.read_bytes())
    poorer.write_bytes(cache.text(cache.lines[-1:]))

    def with_a_neighbour(file: Path) -> list[int]:
        """How many entries lay on disk at each opening from the second on: planted right then."""
        shutil.rmtree(cache_dir(registry))
        got = claim_reader.read(
            registry, at=2, deed="neighbour", aside=str(file), cache=str(cache.path), **pace
        )
        assert len(got.opened) == 12, (
            f"no cache at the start of the reading, yet opened {got.opened}"
        )
        # A tail shorter than the threshold may stay unsaved.
        assert len(claim_cache(registry).names) >= 10, "a finished reading didn't save everything"
        return got.on_disk[1:]

    beside_fuller = with_a_neighbour(fuller)
    assert set(beside_fuller) == {12}, (
        f"what was put aside lay over a neighbour's fuller file: {beside_fuller}"
    )
    beside_poorer = with_a_neighbour(poorer)
    assert beside_poorer[0] == 1, "the scene is built wrong: the neighbour's file didn't land"
    assert beside_poorer[-1] >= 8, (
        f"the neighbour's file is poorer than ours, yet the work wasn't put aside: {beside_poorer}"
    )


@needs_pwsh
@pytest.mark.parametrize("changed", ["all", "every second one"])
def test_a_stale_cache_neither_blocks_the_progress_nor_loses_what_is_still_valid(
    tmp_path: Path, claim_reader: ClaimReader, changed: str
) -> None:
    """A cache gone stale all at once is no hindrance to a reading, and what is still good in it
    isn't wiped out by work half done.

    The claims' times changed — the registry was moved or taken out of a copy. The stale file holds
    more entries than a cut off reading managed to read; were it to give way to "the fuller one",
    nothing would ever be put aside. And if half went stale, the other half is still good, even the
    part the reading hadn't reached: wipe it — and the next one would open what hadn't changed.
    """
    registry = tmp_path / "streams"
    names = lay_plain_claims(claim_reader, registry, 16)
    pace = {"rewrite_after": 2, "save_seconds": 0}
    full = claim_reader.read(registry, rewrite_after=0)
    assert claim_cache(registry).names == names
    stale = names if changed == "all" else names[::2]
    claim_reader.settle(registry, *stale, days=2)

    snapshot = tmp_path / "snapshot"
    broken_off = claim_reader.read(registry, at=7, deed="snapshot", aside=str(snapshot), **pace)
    assert_same_reading(broken_off, full, "the cache is stale")
    assert sorted(broken_off.opened) == stale, f"opened {broken_off.opened}"
    read_by_then = broken_off.opened[:6]

    thaw(registry, snapshot)
    after = claim_reader.read(registry, **pace)
    assert_same_reading(after, full, "after a cut off reading")
    assert set(after.opened) <= set(stale), (
        f"work half done wiped out good entries: {sorted(set(after.opened) - set(stale))}"
    )
    done = set(read_by_then) - set(after.opened)
    assert len(done) >= 3, f"read before the break: {read_by_then}, opened anew: {after.opened}"


@needs_pwsh
def test_a_broken_empty_or_busy_claim_refuses_the_strict_reader_through_the_cache(
    tmp_path: Path, claim_reader: ClaimReader
) -> None:
    """The strict reader refuses over an unread claim in the same words, though the cache is ready.

    By a registry without such a claim a taken number would get picked — that's why the refusal
    exists. The cache has no right to swallow it along with its own failures, nor to answer with the
    former text of a claim spoiled since. The tolerant reader goes on without it, as before.
    """
    registry = tmp_path / "streams"
    names = lay_plain_claims(claim_reader, registry, 3)
    claim_reader.read(registry, rewrite_after=0)
    assert claim_cache(registry).names == names

    scenes = {
        "a fragment": ("c07", '{"wave": "wave9", '),
        "empty": ("c07", ""),
        "busy": ("c07", plain_claim(7)),
        "the cached one is spoiled": ("c01", '{"wave": "wave9", '),
    }
    for scene, (name, text) in scenes.items():
        path = lay_claim(registry, name, text)
        claim_reader.settle(registry, name, days=1)
        if scene == "busy":
            claim_reader.ask("hold", paths=[str(path)])
        try:
            for strict in (True, False):
                asked = {"strict": strict, "patience_ms": 0}
                full = read_without_cache(claim_reader, registry, **asked)
                got = claim_reader.read(registry, rewrite_after=0, **asked)
                assert_same_reading(got, full, f"{scene}, strict reading: {strict}")
                assert got.opened == [name], f"{scene}: opened {got.opened}"
                if strict:
                    assert str(path) in got.refusal, f"{scene}: the refusal didn't name the file"
                else:
                    assert got.refusal == "" and got.names == sorted(set(names) - {name})
        finally:
            claim_reader.ask("free")
        path.unlink()


@needs_pwsh
def test_a_claim_only_the_shell_can_parse_is_never_kept(
    tmp_path: Path, claim_reader: ClaimReader
) -> None:
    """A claim with a comment, an extra comma and other liberties is read but not remembered.

    The shell's parsing forgives more than JSON allows, and in the cache file a claim's text lies on
    one line: a comment "to the end of the line" would eat everything after it. Such a claim — edited
    by hand — is opened every time. So is a claim that is a link: the folder listing speaks of the
    link itself, and an edit of the file it leads to can't be seen from the listing.
    """
    registry = tmp_path / "streams"
    plain = lay_plain_claims(claim_reader, registry, 1)
    strict_text = {number: plain_claim(number) for number in range(2, 7)}
    loose = {
        "c02": strict_text[2].replace("\n", "\n  // edited by hand\n", 1),
        "c03": strict_text[3][:-2] + ",\n}",
        "c04": f"[{strict_text[4]}]",
        "c05": strict_text[5].replace('"feat/c05"', "'feat/c05'"),
    }
    for name, text in loose.items():
        lay_claim(registry, name, text)
    claim_reader.settle(registry)
    # A link can't be given an old time on every system, so the margin is pushed into the future here:
    # by time any claim is fit, and all that's left is that it is a link.
    pace = {"rewrite_after": 0, "settle_seconds": -3600}
    behind = tmp_path / "behind-the-link.json"
    behind.write_text(strict_text[6], encoding="utf-8")
    try:
        (registry / "c06.json").symlink_to(behind)
        linked = ["c06"]
    except OSError:
        linked = []  # Without the right to make links the rest remains; on Linux it is always there.

    full = read_without_cache(claim_reader, registry)
    assert full.names == sorted([*plain, *loose, *linked]), "the shell didn't parse every claim"
    cold = claim_reader.read(registry, **pace)
    assert_same_reading(cold, full, "JSON liberties, no cache")
    assert claim_cache(registry).names == plain, (
        "a claim whose text isn't strict JSON was remembered"
    )
    before = claim_cache(registry).path.stat().st_mtime_ns

    if linked:
        behind.write_text(plain_claim(6, name="behind the link"), encoding="utf-8")
        full = read_without_cache(claim_reader, registry)
        assert "behind the link" in full.of("c06")["Record"], "the scene is built wrong"
    warm = claim_reader.read(registry, **pace)
    assert_same_reading(warm, full, "JSON liberties, the cache is ready")
    assert sorted(warm.opened) == sorted([*loose, *linked])
    assert claim_cache(registry).path.stat().st_mtime_ns == before, (
        "the file was rewritten though there was nothing to remember — and so on every reading"
    )


@needs_pwsh
def test_white_space_around_a_claim_does_not_switch_the_cache_off(
    tmp_path: Path, claim_reader: ClaimReader
) -> None:
    """Spaces and line breaks outside a claim's braces are no hindrance to the cache.

    That's what a hand edit leaves: the editor appends a line break at the end. The claim stays strict
    JSON and gets remembered, while a line with such edges would fail the shape check — and because of
    that one the cache would be disbelieved whole, on every reading.
    """
    registry = tmp_path / "streams"
    names = lay_plain_claims(claim_reader, registry, 3)
    lay_claim(registry, "c02", plain_claim(2) + "\n")
    lay_claim(registry, "c03", "  " + plain_claim(3))
    claim_reader.settle(registry, "c02", "c03")

    full = read_without_cache(claim_reader, registry)
    cold = claim_reader.read(registry, rewrite_after=0)
    assert_same_reading(cold, full, "spaces at the edges, no cache")
    assert claim_cache(registry).names == names
    warm = claim_reader.read(registry, rewrite_after=0)
    assert_same_reading(warm, full, "spaces at the edges, the cache is ready")
    assert warm.opened == [], f"the cache wasn't believed, opened anew: {warm.opened}"


@needs_pwsh
def test_several_processes_read_and_rewrite_the_cache_at_once(
    tmp_path: Path, claim_reader: ClaimReader
) -> None:
    """Several tabs read and rewrite the cache at once — each gets a full and right list.

    The cache has no lock on purpose: one writes beside and moves into place, so a reader sees the
    former file or the new one, but not half. Here are three processes with six readings in a row
    each; before every second one the cache is deleted, so writing goes on all the time. After them
    nothing but the cache itself must remain in the folder.
    """
    registry = tmp_path / "streams"
    names = lay_plain_claims(claim_reader, registry, 8)
    full = read_without_cache(claim_reader, registry)
    claim_reader.read(registry, rewrite_after=0)
    cache = claim_cache(registry)

    others = [ClaimReader(tmp_path / f"reader-{number}") for number in (1, 2)]
    try:
        # First bring the shells up, then ask all at once: otherwise the first finishes while the
        # second is starting, and nobody gets in anybody's way.
        for reader in others:
            reader.ask("free")
        crowd = [claim_reader, *others]
        for reader in crowd:
            asked = reader.reading(
                registry,
                strict=True,
                rewrite_after=0,
                save_seconds=0,
                cache=str(cache.path),
                rounds=[{"drop": number % 2 == 0} for number in range(6)],
            )
            reader.send("read", **asked)
        answers = [reader.answer() for reader in crowd]
    finally:
        for reader in others:
            reader.close()

    readings = [Reading(**one) for said in answers if said for one in said["readings"]]
    assert len(readings) == 18, "one of the shells didn't get to the end"
    for got in readings:
        assert_same_reading(got, full, "a reading in a race")
    assert any(len(got.opened) < len(names) for got in readings), (
        "nobody made use of the cache — the scene says nothing about reading in a race"
    )
    left = {path.name for path in cache_dir(registry).iterdir()}
    assert left <= {cache.path.name}, f"after the reading in a race these remained: {left}"
    claim_reader.read(registry, rewrite_after=0)
    assert claim_reader.read(registry, rewrite_after=0).opened == []


@needs_pwsh
def test_the_clock_and_the_worktrees_are_never_taken_from_the_cache(
    tmp_path: Path, claim_reader: ClaimReader
) -> None:
    """The claim hasn't changed, yet the answer about it must: time goes by, worktrees are made and
    removed.

    An open claim falls silent by itself, without a single write into the file, and a worktree's
    current branch is the stream's name findings are sent to it by. Were the cache to remember them, a
    closed tab would be listed as live, and a name gone with its tree would take findings away from
    whoever carries it now. The cache is started here by a reading with trees PRESENT: the names from
    git were at its hand.
    """
    registry = tmp_path / "streams"
    for number, name in enumerate(("clock", "tree", "own", "bare"), start=1):
        fields = open_claim(
            stand_tree(name),
            stream=str(number),
            branch=f"feat/{name}",
            former_branches=[f"feat/{name}-now", f"feat/{name}-old"],
            claimed_at=hours_ago(48),
            seen_at=hours_ago(6),
        )
        lay_claim(registry, name, json.dumps(fields))
    claim_reader.settle(registry)

    def world(**trees: str) -> dict[str, object]:
        return {
            "trees": [
                {"path": stand_tree(name), "branch": branch} for name, branch in trees.items()
            ]
        }

    here = {"root": stand_tree("own"), "own_names": ["own", "own-from-git"]}
    with_trees = {**world(tree="feat/tree-now", bare="feat/bare-from-git"), **here}
    cold = claim_reader.read(registry, rewrite_after=0, **with_trees)
    assert cold.of("tree")["Remembered"] == "Object[][String «tree-old»]", cold.of("tree")
    assert "bare-from-git" in cold.of("bare")["Current"], cold.of("bare")
    assert "own-from-git" in cold.of("own")["Current"], cold.of("own")
    text = claim_cache(registry).path.read_text(encoding="utf-8")
    for name in ("bare-from-git", "own-from-git"):
        assert name not in text, f"a name that came from git got into the cache: {name}"

    scenes: dict[str, dict[str, object]] = {
        "trees in place": with_trees,
        "trees gone": world(),
        "a tree on another branch": world(tree="feat/tree-later"),
        "time has passed": {**world(), "alive_hours": 3},
    }
    seen = {}
    for scene, stand in scenes.items():
        full = read_without_cache(claim_reader, registry, **stand)
        got = claim_reader.read(registry, rewrite_after=0, **stand)
        assert_same_reading(got, full, scene)
        assert got.opened == [], f"{scene}: claims unchanged, yet opened {got.opened}"
        seen[scene] = got
    # The scenes really differ — otherwise the equality above says nothing.
    gone = seen["trees gone"]
    assert gone.of("tree")["Current"] == "Object[][String «tree»]"
    assert gone.of("tree")["Remembered"] == "Object[][String «tree-now», String «tree-old»]"
    assert "tree-later" in seen["a tree on another branch"].of("tree")["Current"]
    assert gone.of("clock")["State"] == "String «live»"
    assert seen["time has passed"].of("clock")["State"] == "String «silent»"


@needs_pwsh
def test_a_small_registry_has_no_cache_and_deleting_it_changes_nothing(
    tmp_path: Path, claim_reader: ClaimReader
) -> None:
    """Up to thirty-two claims there is no cache at all, and it can be deleted at any time — the
    answer is the same.

    The numbers here are the real ones, with no replacements. A registry that gets no cache doesn't
    pay for it either: the recipe is a digest of the library's whole text, and it would be computed for
    nothing on every turn and every commit.

    The thirty-third doesn't count while it can't be remembered: otherwise a registry with one claim
    edited by hand would rewrite the file in vain. And a small edit doesn't rewrite the file: opening
    the claim once more is cheaper than writing everything anew on every turn of every tab.
    """
    registry = tmp_path / "streams"
    names = lay_plain_claims(claim_reader, registry, 32)
    tiny = claim_reader.read(registry)
    assert tiny.names == names
    assert tiny.recipes == 0, "such a registry never has a cache, yet a recipe was computed for it"

    lay_claim(registry, "by-hand", "// edited by hand\n" + plain_claim(40))
    claim_reader.settle(registry, "by-hand")
    small = claim_reader.read(registry)
    assert small.names == sorted([*names, "by-hand"])
    assert not cache_dir(registry).exists(), "a cache was started for a registry that needs none"

    names += lay_plain_claims(claim_reader, registry, 1, first=33)
    full = claim_reader.read(registry)
    assert claim_cache(registry).names == names
    assert full.recipes == 1, "the recipe counter is idle — the zero above said nothing"
    before = claim_cache(registry).path.read_bytes()

    lay_claim(registry, "c01", plain_claim(1))
    claim_reader.settle(registry, "c01", days=2)
    warm = claim_reader.read(registry)
    assert_same_reading(warm, full, "the cache is ready")
    assert sorted(warm.opened) == ["by-hand", "c01"]
    assert claim_cache(registry).path.read_bytes() == before, "the file was rewritten for one claim"

    shutil.rmtree(cache_dir(registry))
    again = claim_reader.read(registry)
    assert_same_reading(again, full, "the cache folder was deleted")
    assert claim_cache(registry).names == names


@needs_pwsh
def test_unchanged_claims_are_not_opened_at_all(tmp_path: Path, claim_reader: ClaimReader) -> None:
    """With a ready cache unchanged claims aren't opened at all — let someone else hold every one.

    Opening is the price: on a thousand files it eats a hook's time limit, and with an antivirus many
    times over. The counter sees only reading through `Read-ClaimRecord`, so all the registry's files
    are also held tight: by whatever route they were opened, the strict reader would refuse. A busy
    neighbour used to stop the picking of a number or drop off the list — unchanged, it now honestly
    answers from the cache.

    The registry is pairs of takeovers, five claims have live trees: the reading's costly passes are
    at work too.
    """
    registry = tmp_path / "streams"

    def paired_claim(number: int, **extra: object) -> str:
        """Claims come in pairs on one address: the even one took it from the odd one."""
        if number % 2 == 0:
            extra[TAKEN_FROM_FIELD] = stand_tree(f"c{number - 1:02}")
            extra[TAKEN_AT_FIELD] = "2026-01-10T11:00:00"
        return plain_claim(number, stream=str((number + 1) // 2), state="open", **extra)

    names = [f"c{number:02}" for number in range(1, 21)]
    for number, name in enumerate(names, start=1):
        lay_claim(registry, name, paired_claim(number))
    claim_reader.settle(registry)
    world = {
        "trees": [{"path": stand_tree(name), "branch": f"feat/{name}-now"} for name in names[:5]],
        "strict": True,
        "patience_ms": 0,
        "rewrite_after": 0,
    }
    cold = claim_reader.read(registry, **world)
    assert sorted(cold.opened) == names
    assert cold.of("c01")["TakenBy"] == "record c02", "the scene is built wrong: no takeover"
    assert cold.carried == len(names), (
        f"carried names computed {cold.carried} times for {len(names)} claims read"
    )
    assert claim_cache(registry).names == names

    claim_reader.ask("hold", paths=[str(registry / f"{name}.json") for name in names])
    try:
        warm = claim_reader.read(registry, **world)
    finally:
        claim_reader.ask("free")
    assert_same_reading(warm, cold, "all claims held, the cache is ready")
    assert warm.opened == [], f"claims unchanged, yet they were opened: {warm.opened}"
    assert warm.carried <= 5, (
        f"names from git are needed for five claims with a live tree, computed: {warm.carried}"
    )

    lay_claim(registry, "c20", paired_claim(20, name="edited"))
    changed = claim_reader.read(registry, **world)
    assert changed.opened == ["c20"], f"one claim was edited, yet opened {changed.opened}"


def put_cache_file(folder: Path, name: str, text: str, days: float) -> Path:
    """A file in the cache folder nobody has touched for so many days."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(text, encoding="utf-8")
    age(path, days * 24 * 3600)
    return path


def unused_cache(recipe: str) -> str:
    """The cache of another library version: no entries, but a genuine first line."""
    return f"{CLAIM_CACHE_MARK} 1 {recipe} 0 {hashlib.sha256(b'').hexdigest()}\n"


@needs_pwsh
def test_the_cache_cleanup_removes_only_its_own_old_files(
    tmp_path: Path, claim_reader: ClaimReader
) -> None:
    """A cache unused for a month is removed; a stranger's, a fresh one and the registry itself are
    left alone.

    Deletion is irreversible, and the README promises for this folder: only what is recognized by its
    content gets deleted. So a similar name is not enough — the first line must be the mark. The
    leftover of a write cut off between "wrote beside" and "moved" carries no mark and is recognized by
    the exact look of its name. The claims here are over a year old: age is no reason to delete one.
    """
    registry = tmp_path / "streams"
    names = lay_plain_claims(claim_reader, registry, 3)
    claim_reader.settle(registry, days=400)
    folder = cache_dir(registry)
    old = "00112233aabbccdd"
    doomed = [
        put_cache_file(folder, f"claims-{old}.txt", unused_cache(old), days=40),
        put_cache_file(folder, f"claims-{old}.txt.tmp-4321", "a fragment", days=40),
    ]
    spared = [
        put_cache_file(folder, "claims-44556677.txt", "another program's list", days=400),
        put_cache_file(folder, "claims-ffeeddccbbaa0099.txt", "our name, no mark", days=400),
        put_cache_file(folder, "claims-notes.tmp-old", "a stranger's temporary", days=400),
        put_cache_file(folder, "notes.txt", "notes", days=400),
        # A copy of the kit of another version is using its own cache right now too.
        put_cache_file(folder, "claims-8899aabbccddeeff.txt", unused_cache("8899aabbccddeeff"), 20),
        # Possibly being written right now.
        put_cache_file(folder, f"claims-{old}.txt.tmp-99", "a fragment", days=0.001),
    ]
    claims = every_entry(registry)

    got = claim_reader.read(registry, rewrite_after=0)
    assert got.names == names, "the cache folder's content got into the claim list"
    fresh = set(folder.iterdir()) - set(doomed) - set(spared)
    assert len(fresh) == 1, f"no claim cache: the reading left {fresh} in its folder"
    for path in spared:
        assert path.exists(), f"the cleanup deleted {path.name} — deletion is irreversible"
    for path in doomed:
        assert not path.exists(), f"its own old file {path.name} stayed after the cleanup"
    assert every_entry(registry) == claims, "the reading changed the registry itself"


@needs_pwsh
def test_the_cache_cleanup_never_enters_a_folder_that_is_a_link(
    tmp_path: Path, claim_reader: ClaimReader
) -> None:
    """The cache folder turned out to be a link or a folder junction — there is no cleanup at all.

    Anything may lie behind a link. That the same file in an ordinary folder does get deleted is said
    by the check above: without it the silence here would mean nothing.
    """
    registry = tmp_path / "behind-a-link" / "streams"
    names = lay_plain_claims(claim_reader, registry, 3)
    far = tmp_path / "somewhere-far"
    recipe = "00112233aabbccdd"
    behind = put_cache_file(far, f"claims-{recipe}.txt", unused_cache(recipe), days=40)
    try:
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(far), str(cache_dir(registry)))
        else:
            os.symlink(far, cache_dir(registry), target_is_directory=True)
    except OSError as error:
        pytest.skip(f"a folder link can't be made here: {error}")

    got = claim_reader.read(registry, rewrite_after=0)
    assert got.names == names and got.refusal == ""
    assert behind.exists(), (
        "the cleanup went behind the link and deleted a file in a foreign folder"
    )


@needs_pwsh
def test_the_numbers_of_the_cache_are_the_agreed_ones(
    tmp_path: Path, claim_reader: ClaimReader
) -> None:
    """The cache's numbers are the agreed ones, and each lives in its own function: the checks above
    replace them.

    Were a function gone or renamed, the replacement would silently stop working, and the checks
    standing on it would speak of something else.
    """
    said = claim_reader.ask("read", **claim_reader.reading(tmp_path / "streams"))
    assert said["numbers"] == CLAIM_CACHE_NUMBERS


# From here on the hooks themselves are run. Everything above asks `Get-Claims`, but the guard is not
# lost in it: an exception that leaves it is swallowed by the hook, which exits with zero, and from
# outside that can't be told from "nothing to say". So a hook is put where it MUST speak up, and what
# it said is compared: a hook gone mute has the very same return code.


def lay_claims_the_hooks_judge_by(reader: ClaimReader, registry: Path) -> str:
    """A long written registry that gets a cache; returns the claim deciding both scenes.

    A released claim decides: nobody runs the stream, and its branch is free. Read it as open — and
    both hooks answer differently. Beside it a live neighbour with the same file, the rest for number.

    ‼️ There is exactly one claim more than the threshold. A reading that drags on puts aside what it
    has done as soon as the threshold is crossed, and a remainder under the threshold is no longer
    written out: with more claims, on a busy machine the cache would come out incomplete.
    """
    count = CLAIM_CACHE_NUMBERS["Get-ClaimCacheRewriteCount"] + 1
    neighbour, released = f"c{count - 1:02}", f"c{count:02}"
    lay_plain_claims(reader, registry, count - 2)
    busy = {"state": "open", "seen_at": hours_ago(1), "files": ["src/pipe.py"]}
    lay_claim(registry, neighbour, plain_claim(count - 1, name="Storefronts", **busy))
    gone = {"state": "released", "session_id": "sess-tab", "branch": "feat/search"}
    lay_claim(registry, released, plain_claim(count, **gone))
    reader.settle(registry, neighbour, released)
    return released


def without_the_closed_mark(cache: ClaimCache, registry: Path, claim: str) -> bytes:
    """A cache with a right digest where this claim's entry lacks the field saying it is closed.

    The field is told by its value, not its name: field names are the library's call.
    """
    entries = dict(cache.entries)
    own_text = json.loads((registry / f"{claim}.json").read_text(encoding="utf-8"))
    marks = [path for path, value in stored_fields(entries[claim], own_text) if value is True]
    assert marks, (
        f"the scene is built wrong: the entry doesn't show it's released: {entries[claim]}"
    )
    for path in marks:
        entries[claim] = with_field(entries[claim], path, lambda key, _: {})
    return cache.text([json.dumps(one, ensure_ascii=False) for one in entries.values()])


def assert_the_hook_speaks_with_any_cache(
    reader: ClaimReader, registry: Path, decisive: str, speak: Callable[[], str], *expected: str
) -> None:
    """A hook says one and the same word for word: no cache yet, the cache ready, the cache spoiled.

    That the cache is really at work is seen every time. The first run started it. On the second all
    remembered claims are held tight: had the hook read them from files, it would have kept silent or
    not said everything. After a harm the file is started anew — so it was opened and disbelieved.

    There are two harms, both with a right digest: it doesn't give the forgery away, and things get to
    the dangerous places. On the first the parsing breaks. On the second nothing breaks at all — a
    released claim simply reads as open.
    """
    cold = speak()
    for words in expected:
        assert words in cold, f"no cache yet, and the hook didn't say '{words}': {cold!r}"
    cache = claim_cache(registry)
    count = CLAIM_CACHE_NUMBERS["Get-ClaimCacheRewriteCount"] + 1
    assert cache.names == [f"c{number:02}" for number in range(1, count + 1)]
    unparsable = CLAIM_CACHE_DAMAGE["a right digest but unparsable"]
    damaged = {
        "unparsable": unparsable(cache, cache.path.read_bytes()),
        "no closedness flag": without_the_closed_mark(cache, registry, decisive),
    }

    reader.ask("hold", paths=[str(registry / f"{name}.json") for name in cache.names])
    try:
        warm = speak()
    finally:
        reader.ask("free")
    assert warm == cold, f"the cache is ready, and the hook said something else: {warm!r}"

    for harm, broken in damaged.items():
        cache.path.write_bytes(broken)
        said = speak()
        assert said == cold, f"the cache is spoiled ({harm}), and the hook said otherwise: {said!r}"
        assert claim_cache(registry).path.read_bytes() != broken, (
            f"the cache is spoiled ({harm}), yet the file stayed in place — it was believed"
        )


@needs_pwsh
@needs_git
def test_the_commit_guard_refuses_whatever_the_cache_is(
    tmp_path: Path, claim_reader: ClaimReader
) -> None:
    """The commit guard refuses with any cache: its breakage is a commit that went through unasked.

    A subagent commits work, and its tab's stream is released. Such a commit can get through two
    ways, both silent: reading the registry broke down — the guard steps out of the way; the released
    claim was read as open — the tab "has a stream", and a subagent under it is let through.
    """
    home = stub_project(tmp_path, "home", profile_text())
    tree = stream_worktree(home, "agent-a1b2c3")
    registry = home / ".git" / "wave-board" / "streams"
    released = lay_claims_the_hooks_judge_by(claim_reader, registry)
    commit = {
        "session_id": "sess-tab",
        "agent_id": "a1b2c3",
        "agent_type": "general-purpose",
        "cwd": str(tree),
        "tool_input": {"command": 'git commit -m "x"'},
    }

    def speak() -> str:
        done = run_hook(CLAIM_GUARD, tree, commit, home)
        assert done.returncode == 0, done.stderr
        if not done.stdout.strip():
            return ""
        # Parse rather than compare as a string: every process has its own field order in the answer.
        answer = json.loads(done.stdout)["hookSpecificOutput"]
        return f"{answer['permissionDecision']}: {answer['permissionDecisionReason']}"

    assert_the_hook_speaks_with_any_cache(
        claim_reader, registry, released, speak, "deny: ", "this call comes from a subagent"
    )


@needs_pwsh
@needs_git
def test_the_delivery_hook_delivers_whatever_the_cache_is(
    tmp_path: Path, claim_reader: ClaimReader
) -> None:
    """The delivery hook brings a finding with any cache: its breakage looks like "nothing to say".

    The finding is addressed by a branch the tab remembers as its former one. A stream now released
    ran the same branch: read it as open — the name would stay with it, and the finding would reach
    nobody. The second answer — about the neighbour editing the same file — is taken wholly from its
    claim: were it to drop off the list, there would be not a word about the neighbour.
    """
    home = stub_project(tmp_path, "home", profile_text())
    tree = stream_worktree(home)
    registry = home / ".git" / "wave-board" / "streams"
    released = lay_claims_the_hooks_judge_by(claim_reader, registry)
    board = registry.with_name("board.jsonl")
    board.write_text(board_line(to="feat/search", title="search moved") + "\n", encoding="utf-8")
    own = open_claim(
        str(tree),
        stream="40",
        branch="feat/wave9-tree",
        former_branches=["feat/search"],
        session_id="sess-own",
        claimed_at=hours_ago(2),
        seen_at=hours_ago(1),
        files=["src/pipe.py"],
        # A time ahead: the list of touched files won't be recomputed, however long the check runs.
        files_at=hours_ago(-24),
    )
    # The hook rewrites its own claim on every turn, and it has no place in the cache. So that the
    # first run doesn't remember it either, it is written "in the future": else speed would decide.
    path = lay_claim(registry, "own", json.dumps(own, ensure_ascii=False))
    claim_reader.date([path], written=time.time() + 24 * 3600)

    def speak() -> str:
        # What was shown isn't shown again, so every run is the first turn of a new session.
        shutil.rmtree(tree / ".claude" / ".cache", ignore_errors=True)
        turn = {"session_id": "sess-own", "cwd": str(tree)}
        done = run_hook(DELIVER, tree, turn, home, "-Stage", "Prompt")
        assert done.returncode == 0, done.stderr
        return context_text(done.stdout)

    assert_the_hook_speaks_with_any_cache(
        claim_reader, registry, released, speak, "search moved", '"Storefronts"', "src/pipe.py"
    )


# ─── Outside the project it serves a hook does nothing ───────────────────────────────────────────
#
# The hook command finds the kit from any folder the tab stands in: the copy of the tree the tab
# stands in, otherwise the copy of the project the session started in. So a hook now RUNS where it
# used to fail to start — a tab that stepped into someone else's repository or into a plain folder.
# Whatever it did there would be done to someone else. These checks run the hooks the way production
# does: no test board — the board, the registry and the state folder come from git.

# Where a consumer project keeps the kit: these checks put a copy there when the copy's own
# repository is what is being checked.
KIT_INSIDE = Path(".claude") / "skills" / "parallel-streams" / "coordination"


def hook_env(session_project: Path | None) -> dict[str, str]:
    """The environment the host gives a hook: `CLAUDE_PROJECT_DIR` names the folder the session started in."""
    env = dict(os.environ)
    env.pop("PARALLEL_STREAMS_ALLOW_UNCLAIMED", None)
    env.pop("CLAUDE_PROJECT_DIR", None)
    if session_project is not None:
        env["CLAUDE_PROJECT_DIR"] = str(session_project)
    return env


def run_hook(
    script: Path, cwd: Path, call: dict[str, object], session_project: Path | None, *args: str
) -> subprocess.CompletedProcess[str]:
    """A hook in the tab's current folder, its call as JSON on stdin — and no test board."""
    assert pwsh
    return subprocess.run(
        [pwsh, "-NoProfile", "-File", str(script), *args],
        input=json.dumps(call),
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(cwd),
        env=hook_env(session_project),
        timeout=120,
    )


def every_entry(root: Path) -> dict[str, bytes | None]:
    """Everything under a folder, its git directory included: a file with its bytes, a folder as None."""
    return {
        path.relative_to(root).as_posix(): (path.read_bytes() if path.is_file() else None)
        for path in sorted(root.rglob("*"))
    }


def home_and_strangers(root: Path) -> tuple[Path, Path, Path]:
    """The project the session serves; a neighbouring repository with the SAME plans folder and a
    profile of its own; and a plain folder belonging to no repository.

    Both projects carry a finding for everyone on their own board: a delivery hook that acted on the
    neighbour would have something to say there, so its silence is not an empty board's.
    """
    home = stub_project(root, "home", profile_text())
    neighbour = stub_project(root, "neighbour", profile_text())
    for project in (home, neighbour):
        (project / STUB_PLANS).mkdir(parents=True)
        board = project / ".git" / "wave-board" / "board.jsonl"
        board.parent.mkdir(parents=True)
        board.write_text(board_line(title="a finding for everyone") + "\n", encoding="utf-8")
    plain = root / "plain-folder"
    plain.mkdir()
    return home, neighbour, plain


@needs_pwsh
@needs_git
@pytest.mark.parametrize("place", ["a neighbouring repository", "a plain folder"])
def test_delivery_does_nothing_outside_its_project(tmp_path: Path, place: str) -> None:
    """A tab outside the project gets no delivery and no state folder — not one byte is written there.

    The neighbour's board is someone else's: delivering it would put a stranger's findings into this
    session, and the liveness beacon and the shown-log would be left in someone else's tree. Silence
    is ambiguous, so the same hook, for the same session, speaks up in its own project.
    """
    home, neighbour, plain = home_and_strangers(tmp_path)
    outside = neighbour if place == "a neighbouring repository" else plain
    before = every_entry(outside)

    done = run_hook(
        DELIVER, outside, {"session_id": "s-away", "cwd": str(outside)}, home, "-Stage", "Start"
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "", f"the delivery hook spoke in {place}: {done.stdout!r}"
    assert every_entry(outside) == before, f"the delivery hook wrote into {place}"

    at_home = run_hook(
        DELIVER, home, {"session_id": "s-home", "cwd": str(home)}, home, "-Stage", "Start"
    )
    assert at_home.returncode == 0, at_home.stderr
    assert "a finding for everyone" in context_text(at_home.stdout), (
        "the delivery hook is silent in its own project too — so the silence above proves nothing"
    )


@needs_pwsh
@needs_git
@pytest.mark.parametrize("place", ["a neighbouring repository", "a plain folder"])
def test_the_commit_guard_does_nothing_outside_its_project(tmp_path: Path, place: str) -> None:
    """A session that stepped into someone else's repository commits there freely.

    Refusing it "for a stream that never announced itself" would be judging a project by a board it
    has nothing to do with — and the session's only answer would be the valve, by hand. The same
    commit in its own project, unannounced, is refused, or the silence above proves nothing. In both
    repositories the commit is made from a worktree: a main folder is no stream and commits freely
    anyway, so silence in the neighbour's main folder would not show that the guard tells someone
    else's repository from its own.
    """
    home, neighbour, plain = home_and_strangers(tmp_path)
    outside = neighbour if place == "a neighbouring repository" else plain
    there = stream_worktree(neighbour) if outside == neighbour else plain
    tree = stream_worktree(home)
    before = every_entry(outside)

    commit = {
        "session_id": "s-away",
        "cwd": str(there),
        "tool_input": {"command": 'git commit -m "x"'},
    }
    done = run_hook(CLAIM_GUARD, there, commit, home)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "", (
        f"the commit guard refused a commit in {place}: {done.stdout!r}"
    )
    assert every_entry(outside) == before, f"the commit guard wrote into {place}"

    commit = {
        "session_id": "s-home",
        "cwd": str(tree),
        "tool_input": {"command": 'git commit -m "x"'},
    }
    at_home = run_hook(CLAIM_GUARD, tree, commit, home)
    assert "never announced itself" in at_home.stdout, (
        f"the commit guard is mute in its own project too: {at_home.stdout!r}"
    )


@needs_pwsh
@needs_git
@pytest.mark.parametrize(
    "process, call",
    [
        ("the project", "the neighbouring repository"),
        ("the neighbouring repository", "the project"),
    ],
)
def test_the_commit_guard_judges_the_folder_of_the_call(
    tmp_path: Path, process: str, call: str
) -> None:
    """The commit guard judges the folder the call names, not the folder its own process runs in.

    The call carries the session's working folder, and everything the guard asks — the stream, its
    claim, the registry — is asked about that folder. Judged by the process folder instead, a commit
    in the project would go through whenever the hook happened to start elsewhere, and a commit in
    someone else's repository would be refused against that repository's empty registry. The project
    and the neighbour are worktrees of their repositories here: a main folder is no stream and
    commits freely anyway, so silence there would tell nothing of which folder was judged.
    """
    home, neighbour, _plain = home_and_strangers(tmp_path)
    folders = {
        "the project": stream_worktree(home),
        "the neighbouring repository": stream_worktree(neighbour),
    }
    commit = {
        "session_id": "s-call",
        "cwd": str(folders[call]),
        "tool_input": {"command": 'git commit -m "x"'},
    }
    done = run_hook(CLAIM_GUARD, folders[process], commit, home)
    assert done.returncode == 0, done.stderr
    if call == "the project":
        assert "never announced itself" in done.stdout, (
            f"a commit in the project went through because the hook ran in {process}: {done.stdout!r}"
        )
    else:
        assert done.stdout.strip() == "", (
            f"a commit in {call} was refused because the hook ran in {process}: {done.stdout!r}"
        )


@needs_pwsh
@needs_git
def test_every_worktree_of_the_project_gets_delivery_and_the_commit_guard(tmp_path: Path) -> None:
    """A tab at the root of a worktree of the project is served exactly like its main folder.

    A worktree is told apart from someone else's repository by the git directory it shares with the
    main folder, not by its own root: compared by root, every worktree would look like a stranger,
    and the very sessions the channel exists for — streams, each in a worktree of its own — would get
    no delivery and commit unrefused.
    """
    home = stub_project(tmp_path, "home", profile_text())
    git(home, "config", "user.email", "test@example.com")
    git(home, "config", "user.name", "probe")
    git(home, "add", "-A")
    git(home, "commit", "-m", "first")
    tree = home / ".claude" / "worktrees" / "wave7-tree"
    git(home, "worktree", "add", "-b", "feat/wave7-tree", ".claude/worktrees/wave7-tree")
    board = home / ".git" / "wave-board" / "board.jsonl"
    board.parent.mkdir(parents=True)
    board.write_text(board_line(title="a finding for everyone") + "\n", encoding="utf-8")

    delivered = run_hook(
        DELIVER, tree, {"session_id": "s-tree", "cwd": str(tree)}, home, "-Stage", "Start"
    )
    assert delivered.returncode == 0, delivered.stderr
    assert "a finding for everyone" in context_text(delivered.stdout), (
        f"a worktree of the project got no delivery: {delivered.stdout!r}"
    )
    commit = {
        "session_id": "s-tree",
        "cwd": str(tree),
        "tool_input": {"command": 'git commit -m "x"'},
    }
    refused = run_hook(CLAIM_GUARD, tree, commit, home)
    assert "never announced itself" in refused.stdout, (
        f"an unannounced commit in a worktree of the project went through: {refused.stdout!r}"
    )


@needs_pwsh
@needs_git
def test_a_subagent_in_a_worktree_of_the_project_reaches_its_tabs_claim(tmp_path: Path) -> None:
    """The working path: the subagent's worktree reaches the very registry its tab announced into.

    The checks above hand the guard a board of their own. Here nothing is handed: the tab announces
    from the main folder, its subagent calls from a worktree of the project the way the host makes
    one, and the rule stands only if both reach the same registry — through the git directory the
    worktree shares with the main folder. Silence is ambiguous, so a subagent of another session is
    refused in the same worktree.
    """
    home = stub_project(tmp_path, "home", profile_text())
    git(home, "config", "user.email", "test@example.com")
    git(home, "config", "user.name", "probe")
    git(home, "add", "-A")
    git(home, "commit", "-m", "first")
    tree = home / ".claude" / "worktrees" / "agent-a1b2c3"
    git(home, "worktree", "add", "-b", "worktree-agent-a1b2c3", ".claude/worktrees/agent-a1b2c3")
    assert pwsh
    env = hook_env(home)
    env["CLAUDE_CODE_SESSION_ID"] = "sess-tab"
    announced = subprocess.run(
        [
            pwsh,
            "-NoProfile",
            "-File",
            str(TOOL),
            "-Mode",
            "Claim",
            "-Wave",
            "wave9",
            "-Stream",
            "4",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(home),
        env=env,
        timeout=120,
    )
    assert announced.returncode == 0, announced.stderr

    def commit(session: str) -> str:
        call = {
            "session_id": session,
            "agent_id": "a1b2c3",
            "agent_type": "general-purpose",
            "cwd": str(tree),
            "tool_input": {"command": 'git commit -m "x"'},
        }
        done = run_hook(CLAIM_GUARD, tree, call, home)
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()

    assert commit("sess-tab") == "", "the tab's subagent was refused in a worktree of the project"
    assert "subagent" in commit("sess-other"), (
        "a subagent of another session committed under the tab's stream"
    )


@needs_pwsh
@needs_git
@pytest.mark.parametrize("namesake", ["an existing folder", "a folder not created yet"])
def test_the_nudge_ignores_a_same_named_folder_deeper_in_its_own_tree(
    tmp_path: Path, namesake: str
) -> None:
    """Only the plans folder at the root of the file's own tree holds wave plans.

    The condition in the settings matches the plans folder at any depth, so it also calls the nudge
    for `src/<plans folder>/…` inside the project itself. A hint there would be about no wave at all,
    and it would spend the session's one reminder: the real plan, edited next, would get nothing. So
    the namesake gets no word and no byte — and the real plan, in the same session, the hint.
    """
    home = stub_project(tmp_path, "home", profile_text())
    (home / STUB_PLANS).mkdir(parents=True)
    deeper = home / "src" / STUB_PLANS
    if namesake == "an existing folder":
        deeper.mkdir(parents=True)
    before = every_entry(home)

    call = {
        "session_id": "s-namesake",
        "tool_input": {"file_path": str(deeper / "2026-01-01-wave7-namesake.md")},
    }
    done = run_hook(NUDGE, home, call, home)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "", (
        f"the nudge spoke on a same-named folder deeper in the project: {done.stdout!r}"
    )
    assert every_entry(home) == before, "the nudge wrote its state over a same-named folder"

    call = {
        "session_id": "s-namesake",
        "tool_input": {"file_path": str(home / STUB_PLANS / "2026-01-01-wave7-mine.md")},
    }
    own = run_hook(NUDGE, home, call, home)
    assert own.returncode == 0, own.stderr
    assert "The wave plan is being edited" in context_text(own.stdout), (
        "the project's own plan got no hint in the same session — the namesake spent the reminder, "
        "or the silence above proves nothing"
    )


@needs_pwsh
@needs_git
@pytest.mark.parametrize("tab", ["the project", "the neighbouring repository", "a plain folder"])
def test_the_nudge_ignores_a_same_named_plans_folder_of_another_repository(
    tmp_path: Path, tab: str
) -> None:
    """A plan of someone else's repository gets no word and no byte, wherever the tab stands.

    The condition in the settings is anchored at the root of the file system so that it matches
    from any folder — and for the same reason it matches a same-named folder in a neighbouring
    repository. That file is none of this project's business: a hint there would name this project's
    worktrees for someone else's plan, and its once-per-session flag would be spent on it. Then a plan
    of the project itself, from the same folder: the hint must come.
    """
    home, neighbour, plain = home_and_strangers(tmp_path)
    where = {
        "the project": home,
        "the neighbouring repository": neighbour,
        "a plain folder": plain,
    }[tab]
    watched = {folder: every_entry(folder) for folder in (home, neighbour, plain)}

    theirs = neighbour / STUB_PLANS / "2026-01-01-wave7-theirs.md"
    done = run_hook(
        NUDGE, where, {"session_id": "s-theirs", "tool_input": {"file_path": str(theirs)}}, home
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "", f"the nudge spoke on someone else's plan: {done.stdout!r}"
    for folder, before in watched.items():
        assert every_entry(folder) == before, (
            f"the nudge wrote into {folder.name} over someone else's plan"
        )

    mine = home / STUB_PLANS / "2026-01-01-wave7-mine.md"
    own = run_hook(
        NUDGE, where, {"session_id": "s-theirs", "tool_input": {"file_path": str(mine)}}, home
    )
    assert own.returncode == 0, own.stderr
    assert "The wave plan is being edited" in context_text(own.stdout), (
        "the nudge is silent on the project's own plan in the same session — so either the silence "
        "above proves nothing, or someone else's plan spent the session's one reminder"
    )
    # The hint on the project's own plan keeps its state in the project, wherever the tab stands.
    for folder in (neighbour, plain):
        assert every_entry(folder) == watched[folder], (
            f"the hint on the project's own plan left its state in {folder.name}"
        )


@needs_pwsh
@needs_git
@pytest.mark.parametrize(
    "tab", ["a subfolder of the tree", "a plain folder", "a neighbouring repository"]
)
def test_the_nudge_names_its_own_wave_from_any_folder(
    tmp_path: Path, wave_repo: Path, tab: str
) -> None:
    """A plan of the project edited from anywhere gets the same hint as from its own tree.

    The profile, the worktrees and the state folder come from the plan's tree when the tab stands
    outside its repository: taken from where the tab stands, the hint would read a stranger's
    profile (and stay silent) or list a stranger's worktrees, and its flag would land in a stranger's
    folder.
    """
    here = here_of(wave_repo)
    plan = here / STUB_PLANS / "2026-01-01-wave7-probe.md"
    if tab == "a subfolder of the tree":
        where = here / "src" / "deep"
        where.mkdir(parents=True, exist_ok=True)
    elif tab == "a plain folder":
        where = tmp_path / "plain-folder"
        where.mkdir()
    else:
        where = stub_project(tmp_path, "neighbour", profile_text(plans="elsewhere/"))
    before = every_entry(where)

    session = "s-anywhere-" + str(
        ["a subfolder of the tree", "a plain folder", "a neighbouring repository"].index(tab)
    )
    call = {"session_id": session, "tool_input": {"file_path": str(plan)}}
    done = run_hook(NUDGE, where, call, wave_repo)
    assert done.returncode == 0, done.stderr
    names = named_streams(context_text(done.stdout))
    assert names[:3] == [f"feat/{name}" for name in ALIVE], (
        f"from {tab} the hint does not name the wave's answering tabs first: {names}"
    )
    assert "feat/wave7-here" not in names, (
        "the hint suggests addressing a finding to the plan's own tree"
    )
    assert "feat/wave8-other" not in names, "the hint names a tree of ANOTHER wave"
    assert every_entry(where) == before, f"the nudge wrote into {tab}"


@needs_pwsh
@needs_git
@ISOLATED_GIT
def test_a_tab_at_the_root_of_a_tree_with_its_own_copy_is_served_as_before(tmp_path: Path) -> None:
    """The kit installed inside the project serves it even when the session started elsewhere.

    A tab at the root of a tree that carries its own copy runs that copy, and gets exactly what it
    always got: the copy's own repository is the project it serves, whatever folder the session
    started in. The commit guard refuses an unannounced commit at home and steps aside in a clone of
    a contributor's fork, and says so at session start; the nudge speaks on the project's plan. The
    commit guard is asked at the root of a worktree with its own committed copy: the main folder is
    no stream, and the guard steps aside there whatever the clone.
    """
    project = stub_project(
        tmp_path, "with-its-own-copy", profile_text() + "\n## Home\n\n- `keeper/project`\n"
    )
    (project / STUB_PLANS).mkdir(parents=True)
    shutil.copytree(
        COORDINATION_DIR,
        project / KIT_INSIDE,
        ignore=shutil.ignore_patterns("__pycache__", "tests"),
    )
    hooks = project / KIT_INSIDE / "hooks"
    started_elsewhere = tmp_path / "started-elsewhere"
    started_elsewhere.mkdir()
    git(project, "remote", "add", "origin", HOME_ORIGIN)
    tree = stream_worktree(project)
    tree_guard = tree / KIT_INSIDE / "hooks" / CLAIM_GUARD.name

    commit = {
        "session_id": "s-own",
        "cwd": str(tree),
        "tool_input": {"command": 'git commit -m "x"'},
    }
    refused = run_hook(tree_guard, tree, commit, started_elsewhere)
    assert "never announced itself" in refused.stdout, (
        f"the copy inside the project does not guard it once the session started elsewhere: {refused.stdout!r}"
    )

    plan = project / STUB_PLANS / "2026-01-01-wave7-probe.md"
    nudged = run_hook(
        hooks / NUDGE.name,
        project,
        {"session_id": "s-own", "tool_input": {"file_path": str(plan)}},
        started_elsewhere,
    )
    assert "The wave plan is being edited" in context_text(nudged.stdout), (
        f"the copy inside the project is silent on its own plan: {nudged.stdout!r}"
    )

    git(project, "remote", "set-url", "origin", FORK_ORIGIN)
    aside = run_hook(tree_guard, tree, commit, started_elsewhere)
    assert aside.returncode == 0 and aside.stdout.strip() == "", (
        f"the commit guard refused a commit in a clone of a contributor's fork: {aside.stdout!r}"
    )
    told = run_hook(
        hooks / DELIVER.name,
        project,
        {"session_id": "s-own", "cwd": str(project)},
        started_elsewhere,
        "-Stage",
        "Start",
    )
    assert STANDS_ASIDE in context_text(told.stdout), (
        f"in a fork clone the session is no longer told that the guard stands aside: {told.stdout!r}"
    )


# ─── One question to git about its own folder ────────────────────────────────────────────────────
#
# The tree's root, the branch, the service directories of the tree and of the repository — the guard
# asked git for them one at a time: seven starts per tab turn, nine per commit, — and on a loaded
# machine each one waits both for the processor and for the antivirus. Now a process asks about its
# own folder once and about everything at once.
#
# ‼️ The starts are what this wins, and the answers are what it can lose, silently too: the guards
# end with "anything unexpected — exit zero". So the right answer isn't written here as a string,
# it's assembled from SEPARATE questions: the check asks git them itself, the very ones each caller
# asked before.
#
# Starting a shell costs more than all the rest, so there is one for all the scenes. The library and
# the guards are loaded anew for every scene: they remember nothing of the last one, like a new
# process.

GIT_STAND = r"""#Requires -Version 7
param([string]$Scenes, $Scene)
$ErrorActionPreference = 'Stop'
if ($Scenes) {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $StandGit = @(Get-Command git -CommandType Application)[0].Source
    # The same question from the same folder gets the same answer: git isn't started again for it.
    $StandAnswers = [System.Collections.Generic.Dictionary[string, object]]::new()
    $said = foreach ($one in (Get-Content -LiteralPath $Scenes -Raw -Encoding utf8 | ConvertFrom-Json)) {
        try {
            & $PSCommandPath -Scene $one
        } catch {
            @{ failure = "$($_.Exception.Message) $($_.ScriptStackTrace)" }
        }
    }
    ConvertTo-Json -InputObject @($said) -Compress -Depth 8 -EscapeHandling EscapeNonAscii
    exit 0
}

$env:CLAUDE_PROJECT_DIR = $Scene.project
. (Join-Path $Scene.kit 'lib/wave-board-lib.ps1')

# Prefixed names: the guards started from here see these variables and could shadow them.
$StandStarts = [System.Collections.Generic.List[object]]::new()
$StandCaller = ''
$StandTrouble = $Scene.trouble
function git {
    $words = @($args | ForEach-Object { [string]$_ })
    # The single question is known by its content: apart, root and common dir aren't asked together.
    $single = '--show-toplevel' -in $words -and '--git-common-dir' -in $words
    # Another folder is asked about through `-C`, one's own plainly or through it too.
    $about = if ($words[0] -ceq '-C') { $words[1] } else { $PWD.Path }
    $StandStarts.Add(@{
            caller = $StandCaller; here = $PWD.Path; about = $about; question = "$words"; single = $single
        })
    if ($single -and $StandTrouble -eq 'did not start') { throw 'git did not start' }
    if ($single -and $StandTrouble -eq 'refused') { $global:LASTEXITCODE = 128; return }
    if ($single -and $StandTrouble -eq 'silent') { $global:LASTEXITCODE = 0; return }

    $known = $words
    if ($StandTrouble -eq 'old') { $known = @($words | Where-Object { $_ -notlike '--path-format=*' }) }
    $question = "$($PWD.Path)|$($known -join '|')"
    if (-not $StandAnswers.ContainsKey($question)) {
        $lines = @(& $StandGit @known 2>$null)
        $StandAnswers[$question] = @{ lines = $lines; code = $LASTEXITCODE }
    }
    $lines = $StandAnswers[$question].lines
    if ($known.Count -lt $words.Count) {
        # Git before 2.31 doesn't know `--path-format`: it prints it back on a line of its own and
        # names the directories as it would without it. The other words give one line each.
        $next = 0
        $lines = @(foreach ($word in $words) {
                if ($word -like '--path-format=*') { $word }
                elseif ($word -eq 'HEAD' -or $word -match '^--(show|git|is)-') { $lines[$next++] }
            })
    }
    $global:LASTEXITCODE = $StandAnswers[$question].code
    return $lines
}

$callers = @{
    served = { Test-ServedFolder -Path $folder }
    main   = { Test-MainWorktree -Path $folder }
    board  = { Get-BoardPath }
    root   = { Get-TreeRoot }
    keys   = { @(Get-CurrentKeys) -join ' ' }
    prefix = { (Get-RepositoryPlace -Path $folder).Prefix }
    # The guards are real and load the library themselves: for counting starts each is a process.
    start  = { "$(& (Join-Path $Scene.kit 'hooks/deliver-wave-board.ps1') -Stage Start)" -match 'stuck record' }
    commit = { "$(& (Join-Path $Scene.kit 'hooks/guard-claim-before-publish.ps1'))" -match 'never announced itself' }
}
$steps = foreach ($step in $Scene.steps) {
    if ($step.go) { Set-Location -LiteralPath $step.go }
    $folder = if ($step.about) { $step.about } else { $PWD.Path }
    $env:STAND_HOOK_CALL = @{ cwd = $PWD.Path; tool_input = @{ command = 'git commit -m x' } } | ConvertTo-Json
    $answers = @{ folder = $folder }
    foreach ($StandCaller in $step.ask) {
        $answers[$StandCaller] = try { & $callers[$StandCaller] } catch { "refused: $($_.Exception.Message)" }
    }
    $answers
}
return @{ steps = @($steps); starts = $StandStarts }
"""

# Who asks: the library's functions in one process — and whole guards, each a process of its own.
LIBRARY_CALLERS = ("served", "main", "board", "root", "keys")
GIT_PROCESSES = (LIBRARY_CALLERS, ("start",), ("commit",))
EVERY_CALLER = (*LIBRARY_CALLERS, "prefix", "start", "commit")

# Where the tab stands: here git answers everything it is asked.
ORDINARY_PLACES = (
    "main folder",
    "subfolder of the main folder",
    "worktree",
    "subfolder of a worktree",
    "detached HEAD",
    "nested repository",
    "subfolder of the main folder through a link",
    "main folder in another letter case",
)
# And here not everything or nothing: no branch yet, no working tree, no repository.
ODD_PLACES = ("no commit yet", "git directory", "outside a repository")

GIT_TROUBLES = ("refused", "silent", "did not start", "old")
# In the first place the delivery guard has to speak up, in the second the commit guard.
TROUBLED_PLACES = ("main folder", "subfolder of a worktree")

# Where the kit lies when not right in the project, and where it is judged from.
KIT_PLACES = ("in a worktree", "through a link", "in a nested repository", "outside repositories")
KIT_JUDGED_FROM = ("main folder", "worktree", "nested repository", "kit store")
# The kit is in the nested repository, and the folder judged is named through `..` out of it: such a
# path reaches the plan-edit nudge as it is. Slashes of both kinds.
KIT_LEFT_BY_DOTS = {"through `..`": os.sep, "through `..` with a forward slash": "/"}


@dataclass
class GitScene:
    """One scene of the stand: the answers step by step and every git start they cost."""

    kit: Path
    project: str
    steps: list[dict[str, Any]]
    starts: list[dict[str, Any]]

    def about_here(self, callers: tuple[str, ...]) -> list[dict[str, Any]]:
        """The questions of these callers about the very folder they stand in."""
        return [
            start
            for start in self.starts
            if start["caller"] in callers
            and "rev-parse" in start["question"]
            and folder_key(start["about"]) == folder_key(start["here"])
        ]


GitScenes = dict[tuple[str, ...], GitScene]


def put_kit(folder: Path) -> Path:
    """A copy of the kit without its checks."""
    ignored = shutil.ignore_patterns("__pycache__", "tests")
    shutil.copytree(COORDINATION_DIR, folder, ignore=ignored)
    return folder


def put_stand_kit(folder: Path) -> Path:
    """A kit copy whose guards take the call from the stand: the shell has one stdin for all."""
    reader = put_kit(folder) / "lib" / "hook-io.ps1"
    reader.write_text("function Read-HookInput { return $env:STAND_HOOK_CALL }\n", encoding="utf-8")
    return folder


def link_folder(link: Path, target: Path) -> bool:
    """A link to a folder; False — one can't be made here."""
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
        else:
            os.symlink(target, link, target_is_directory=True)
    except OSError:
        return False
    return True


@pytest.fixture(scope="module")
def git_scenes(tmp_path_factory: pytest.TempPathFactory) -> GitScenes:
    """All the section's scenes, played by one shell. One missing — it can't be built here."""
    assert pwsh
    root = tmp_path_factory.mktemp("git-once")
    home = stub_project(root, "home", profile_text())
    tree = stream_worktree(home)
    detached = home / ".claude" / "worktrees" / "wave9-detached"
    git(home, "worktree", "add", "--detach", str(detached))
    # Like a submodule: `.git` is a file, and the service directory lies inside the project's one.
    nested = home / "vendor" / "nested"
    apart = str(home / ".git" / "nested")
    git(home, "init", "-b", "main", "--separate-git-dir", apart, str(nested))
    who = ("-c", "user.email=test@example.com", "-c", "user.name=probe")
    git(nested, *who, "commit", "--allow-empty", "-m", "first")
    unborn = stub_project(root, "unborn", profile_text())
    store = stub_project(root, "store", profile_text())
    plain = root / "plain"
    plain.mkdir()
    board = home / ".git" / "wave-board" / "board.jsonl"
    # With an empty registry the guards wouldn't get as far as the list of worktrees.
    put_claim(registry_dir(board), "neighbour", **open_claim(stand_tree("neighbour")))
    board.write_text(board_line(to="feat/gone", at=now_minus(30)) + "\n", encoding="utf-8")

    places = {
        "main folder": home,
        "subfolder of the main folder": subfolder_of(home),
        "worktree": tree,
        "subfolder of a worktree": subfolder_of(tree),
        "detached HEAD": detached,
        "nested repository": nested,
        "no commit yet": unborn,
        "git directory": home / ".git",
        "outside a repository": plain,
        "kit store": store,
    }
    if link_folder(root / "by-link", home):
        places["subfolder of the main folder through a link"] = subfolder_of(root / "by-link")
    # The kit and the project the environment named when the session started.
    kits = {
        "in the project": (put_stand_kit(home / KIT_INSIDE), ""),
        "in a worktree": (put_stand_kit(tree / KIT_INSIDE), ""),
        "in a nested repository": (put_stand_kit(nested / KIT_INSIDE), ""),
        "outside repositories": (put_stand_kit(plain / "coordination"), str(tree)),
    }
    # The link leads inside the store, not to its root: the store's `.git` isn't seen along it.
    linked = home / ".claude" / "skills" / "by-link"
    if link_folder(linked, put_stand_kit(store / "skills" / "coordination").parent):
        kits["through a link"] = (linked / "coordination", "")

    names: list[tuple[str, ...]] = []
    scenes: list[dict[str, Any]] = []

    def play(name: tuple[str, ...], kit: str, *steps: dict[str, object], trouble: str = "") -> None:
        folder, project = kits[kit]
        names.append(name)
        scenes.append(
            {"kit": str(folder), "project": project, "trouble": trouble, "steps": list(steps)}
        )

    # On moving to a folder the shell may fix its name's letter case, so it starts in the other one.
    shouted = home.with_name("HOME")
    if shouted.exists():
        play(("main folder in another letter case",), "in the project", {"ask": EVERY_CALLER})
    for place in (*ORDINARY_PLACES, *ODD_PLACES):
        if place in places:
            play((place,), "in the project", {"go": str(places[place]), "ask": EVERY_CALLER})
    for trouble in GIT_TROUBLES:
        for place in TROUBLED_PLACES:
            step = {"go": str(places[place]), "ask": EVERY_CALLER}
            play((trouble, place), "in the project", step, trouble=trouble)
    for kit in KIT_PLACES:
        if kit in kits:
            for place in KIT_JUDGED_FROM:
                play((kit, place), kit, {"go": str(places[place]), "ask": ["served"]})
    for name, slash in KIT_LEFT_BY_DOTS.items():
        step = {"go": str(nested), "about": f"{nested}{slash}..", "ask": ["served"]}
        play(("in a nested repository", name), "in a nested repository", step)
    # The process remembers root and stream names on the first question: not asked before the move.
    by_path = ["served", "main", "prefix"]
    play(
        ("moving",),
        "in the project",
        {"go": str(home), "ask": [*by_path, "board"]},
        {"about": str(places["subfolder of a worktree"]), "ask": by_path},
        {"go": str(nested), "ask": [*LIBRARY_CALLERS, "prefix"]},
        {"about": str(home), "ask": by_path},
        {"go": str(home), "ask": [*by_path, "board"]},
    )

    stand = root / "git-stand.ps1"
    stand.write_text(GIT_STAND, encoding="utf-8")
    asked = root / "scenes.json"
    asked.write_text(json.dumps(scenes), encoding="utf-8")
    env = hook_env(None)
    env.pop("CLAUDE_CODE_SESSION_ID", None)
    env["CLAUDE_CONFIG_DIR"] = str(root / "claude-config")
    done = subprocess.run(
        [pwsh, "-NoProfile", "-File", str(stand), "-Scenes", str(asked)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(shouted if shouted.exists() else home),
        env=env,
        timeout=900,
    )
    assert done.returncode == 0, done.stderr
    played = {}
    answers = json.loads(done.stdout.strip().splitlines()[-1])
    assert len(answers) == len(scenes), done.stderr
    for name, scene, said in zip_longest(names, scenes, answers):
        assert "failure" not in said, f"scene {name} broke in the stand itself: {said['failure']}"
        played[name] = GitScene(Path(scene["kit"]), scene["project"], said["steps"], said["starts"])
    assert len(played) == len(scenes), done.stderr
    return played


def scene_of(scenes: GitScenes, *name: str) -> GitScene:
    if name not in scenes:
        pytest.skip(f"scene '{', '.join(name)}' can't be built here: no links, or case matters")
    return scenes[name]


@functools.cache
def asked_apart(folder: str, *question: str) -> str:
    """A separate question to git from this folder; empty — git didn't answer it."""
    done = subprocess.run(
        ["git", "rev-parse", *question],
        cwd=folder,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    return done.stdout.strip() if done.returncode == 0 else ""


def shared_apart(folder: str) -> str:
    """The common service directory of the folder's repository — for comparison."""
    return folder_key(asked_apart(folder, "--path-format=absolute", "--git-common-dir"))


def answers_apart(folder: str, scene: GitScene) -> dict[str, object]:
    """What each caller would answer if it asked git a question of its own, as it did before."""
    shared = asked_apart(folder, "--git-common-dir")
    own = asked_apart(folder, "--git-dir")
    root = (asked_apart(folder, "--show-toplevel") or folder).replace("\\", "/").rstrip("/")
    names = (asked_apart(folder, "--abbrev-ref", "HEAD"), root)
    # From the main folder git names the directory relative to it, and it is completed from the
    # tab's folder as the tab knows itself: came through a link, it stays through the link.
    board = Path(os.path.normpath(os.path.join(folder, shared)), "wave-board", "board.jsonl")
    served = bool(shared) and shared_apart(folder) in (
        shared_apart(str(scene.kit / "lib")),
        shared_apart(scene.project) if scene.project else "",
    )
    own_key = folder_key(asked_apart(folder, "--path-format=absolute", "--git-dir"))
    main = bool(own) and own_key == shared_apart(folder)
    return {
        "served": served,
        "main": main,
        "board": str(board)
        if shared
        else "refused: not a git repository — the wave board has nowhere to live",
        "root": root,
        "keys": " ".join(dict.fromkeys(name.split("/")[-1].lower() for name in names if name)),
        "prefix": asked_apart(folder, "--show-prefix"),
        # The stuck summary is shown when both directories are NAMED alike, not when they are one
        # and the same: in a subfolder of the main folder git names them differently, and there's
        # none.
        "start": served and own == shared,
        "commit": served and not main,
    }


def assert_answers_as_apart(step: dict[str, Any], scene: GitScene) -> dict[str, object]:
    """Checks everything asked at this step; returns the right answers."""
    apart = answers_apart(step["folder"], scene)
    wrong = {
        caller: f"{answer!r} instead of {apart[caller]!r}"
        for caller, answer in step.items()
        if caller != "folder" and answer != apart[caller]
    }
    assert not wrong, f"{step['folder']}: a separate question gets another answer from git: {wrong}"
    return apart


@needs_pwsh
@needs_git
@pytest.mark.parametrize("place", [*ORDINARY_PLACES, *ODD_PLACES])
def test_every_caller_gets_the_answer_its_own_question_would_give(
    git_scenes: GitScenes, place: str
) -> None:
    """Each caller gets to the letter what git would say to a question of its own.

    The claim's name, the board's address, the stream's names, "is this the main folder" — all of it
    comes from these answers: let one part ways, and the tab loses its claim or its mail while the
    guard keeps quiet. The board's path is also printed, so its form is compared too. In the last
    three places the single question fails by itself, while git answers some of the separate ones.
    """
    scene = scene_of(git_scenes, place)
    [step] = scene.steps
    assert set(step) == {"folder", *EVERY_CALLER}
    assert_answers_as_apart(step, scene)


@needs_pwsh
@needs_git
@pytest.mark.parametrize("kit", KIT_PLACES)
def test_the_kit_serves_the_repository_git_finds_for_it(git_scenes: GitScenes, kit: str) -> None:
    """Whose kit it is goes by the repository git finds for the KIT'S FOLDER, not its path's look.

    A kit may be put into a project by a link while it lies in someone else's store. The nearest
    `.git` up such a path is the project's, and a guard that believed it would take on a project it
    doesn't serve. A kit in a nested repository is the same mistake from the other side: the path to
    it starts with the project's root.
    """
    judged = {}
    dotted = KIT_LEFT_BY_DOTS if kit == "in a nested repository" else ()
    for place in (*KIT_JUDGED_FROM, *dotted):
        scene = scene_of(git_scenes, kit, place)
        [step] = scene.steps
        judged[place] = assert_answers_as_apart(step, scene)["served"]
    assert set(judged.values()) == {True, False}, (
        f"the scene is built wrong, there is nothing to judge: {judged}"
    )


@needs_pwsh
@needs_git
def test_an_answer_about_one_folder_is_never_given_for_another(git_scenes: GitScenes) -> None:
    """Git's answer belongs to a folder, not to a process: a process asks about several and moves.

    The plan-edit nudge asks about the plan's folder, then about the tab's — and moves to the first.
    Let git answer it about one folder with the words about another, and the board, the beacon and
    the names would be someone else's.
    """
    scene = scene_of(git_scenes, "moving")
    folders = [step["folder"] for step in scene.steps]
    assert len(set(folders)) == 3 and folders[0] == folders[3] == folders[4], folders
    for step in scene.steps:
        assert_answers_as_apart(step, scene)


@needs_pwsh
@needs_git
@pytest.mark.parametrize("place", TROUBLED_PLACES)
@pytest.mark.parametrize("trouble", GIT_TROUBLES)
def test_when_the_single_question_fails_the_separate_ones_are_asked(
    git_scenes: GitScenes, trouble: str, place: str
) -> None:
    """The single question failed — each caller asks its own, as before, and the answer stays right.

    It can fail in different ways: git exited with an error, said nothing, didn't start at all, or
    it is old and prints an unknown switch back — then there are more lines than asked for, and the
    directories are named relative to the folder. An exception from here would switch the guard off
    without a word, so the guards themselves are compared too. A failure is remembered like an
    answer: let each caller ask again, and there would be more starts than before the single
    question.
    """
    scene = scene_of(git_scenes, trouble, place)
    for process in GIT_PROCESSES:
        asked = scene.about_here(process)
        assert [one["single"] for one in asked].count(True) == 1, (
            f"{'/'.join(process)}: the single question must be asked once, and about its own "
            f"folder it was asked like this: {[one['question'] for one in asked]}"
        )
    [step] = scene.steps
    assert_answers_as_apart(step, scene)


@needs_pwsh
@needs_git
@pytest.mark.parametrize("process", GIT_PROCESSES, ids="/".join)
def test_a_process_asks_git_about_its_own_folder_once(
    git_scenes: GitScenes, process: tuple[str, ...]
) -> None:
    """Where git answers everything, a process asks it about its folder once, whoever asks.

    Questions about other folders — where the kit lies, what project the environment named — don't
    count here: their number depends on how the kit is installed.
    """
    asked = {
        place: [one["question"] for one in git_scenes[(place,)].about_here(process)]
        for place in ORDINARY_PLACES
        if (place,) in git_scenes
    }
    assert all(asked.values()), (
        f"its own folder wasn't asked about at all — the count means nothing: {asked}"
    )
    extra = {place: questions for place, questions in asked.items() if len(questions) > 1}
    assert not extra, f"git was asked about the own folder more than once: {extra}"


def git_starts(trace: Path) -> list[str]:
    """Git starts in order: git itself writes about each one into the trace folder."""
    starts = []
    for path in sorted(trace.iterdir()):
        for line in path.read_text(encoding="utf-8").splitlines():
            event = json.loads(line)
            # A slash in the number is a git that git started itself: the guard doesn't answer
            # for it.
            if event["event"] == "start" and "/" not in event["sid"]:
                starts.append(" ".join(event["argv"][1:]))
    return starts


@needs_pwsh
@needs_git
@ISOLATED_GIT
@pytest.mark.parametrize(
    "run, most",
    [
        # The single question and the list of worktrees.
        ("tab turn", 2),
        # Two more questions about origin: the profile names the home repository.
        ("session start", 4),
        ("commit", 4),
    ],
)
def test_a_guard_run_starts_git_a_bounded_number_of_times(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run: str, most: int
) -> None:
    """A guard starts git no more times than allotted: before it came to 7, 11 and 9.

    Starts are counted, not time, and everything is real: the guard is a separate process, the kit
    lies in the project as it is installed. A limit, not an exact number: fewer starts is no
    breakage. There is no slack in it, because the scene is ordinary. An extra start is lawful where
    the single question can't be answered (no commit yet, git older than 2.31), where the kit lies
    in another tree than the tab, and where the touched files are due for a recount — none of that
    is here.

    A guard struck dumb hardly starts git, so each one also has to say its piece.
    """
    project = clone_with_origin(tmp_path, "home", HOME_ORIGIN)
    put_kit(project / KIT_INSIDE)
    tree = stream_worktree(project)
    board = project / ".git" / "wave-board" / "board.jsonl"
    # A claim of its own takes the guard as far as the stream's names and the list of worktrees. The
    # commit guard needs it released: with an open one it would keep quiet. The touched files were
    # recounted "tomorrow" — there'll be no recount.
    state = "released" if run == "commit" else "open"
    own = open_claim(str(tree), branch="feat/wave9-tree", state=state, files_at=hours_ago(-24))
    put_claim(registry_dir(board), "own", **own)
    mail = [
        board_line(to="feat/wave9-tree", title="a finding for this branch"),
        board_line(id="aaaa0002", to="feat/gone", title="a finding to nowhere", at=now_minus(30)),
    ]
    board.write_text("\n".join(mail) + "\n", encoding="utf-8")
    where, script, args, words = {
        "tab turn": (tree, DELIVER, ("-Stage", "Prompt"), "a finding for this branch"),
        "session start": (project, DELIVER, ("-Stage", "Start"), "a finding to nowhere"),
        "commit": (tree, CLAIM_GUARD, (), "is no longer run"),
    }[run]
    call = {
        "session_id": "s-count",
        "cwd": str(where),
        "tool_input": {"command": 'git commit -m "x"'},
    }
    trace = tmp_path / "git-trace"
    trace.mkdir()
    monkeypatch.setenv("GIT_TRACE2_EVENT", str(trace))
    monkeypatch.delenv("GIT_TRACE2_PARENT_SID", raising=False)

    done = run_hook(where / KIT_INSIDE / "hooks" / script.name, where, call, where, *args)

    assert done.returncode == 0, done.stderr
    assert words in done.stdout, (
        f"the guard didn't say its piece, the count means nothing: {done.stdout!r}"
    )
    starts = git_starts(trace)
    assert starts, "git left no trace — nothing to count"
    assert len(starts) <= most, (
        f"{run}: git was started times: {len(starts)}, the allotment is {most}:\n  "
        + "\n  ".join(starts)
    )
