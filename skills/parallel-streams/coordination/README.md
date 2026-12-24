# Coordination channel between sessions

The `parallel-streams` skill splits a plan into streams and writes the task briefs. That's not
enough: the sessions working through those tasks can't see each other's context, and a plan edited
after they started never reaches them — each one read it once, on its own. What's needed is a
channel that delivers a finding to a live neighbour and answers the question "who owns this task."

The channel itself lives here: the board, the claim registry, two hooks, and an installer. The
skill doesn't require it — without a profile carrying a coordination section, it runs as it always
did and stays silent about the channel.

## Installing it into a project

From the project root:

```
pwsh .claude/skills/parallel-streams/coordination/install.ps1
```

The installer does exactly three things and reports what it did:

1. wires three hooks into the project settings (`.claude/settings.json`) — without duplicating them
   if they're already wired. The wave-plan-edit nudge goes in only when the profile names a plans
   folder and it exists in the project: not knowing the folder, it would stay silent forever
   anyway. The other two — delivery and the commit guard — always: a stream announces itself in a
   project with no waves and no plans at all. The installer removes its own entry once that entry
   is no longer needed, and reports that too. It leaves other entries and their order alone, but
   reassembles the file in its own layout — a file written in a different style will show up whole
   in the diff after the first install; the report calls this out on its own line;
2. drops a profile scaffold, `.parallel-streams.md`, or, if a profile already exists, adds only the
   missing coordination sections, changing nothing in what's already there;
3. drops a short bridge script, `scripts/wave-board.ps1`, so the launch command is equally short in
   every project.

To remove it: `pwsh .claude/skills/parallel-streams/coordination/install.ps1 -Mode Uninstall`. To
see what's wired in: `-Mode Check`.

The hook commands find the skill from whatever folder the session stands in: the copy of the
worktree the session stands in first (a copy of 1.19.0 or later — older ones carry other file
names), otherwise the copy in the project the session started in. The
plan-edit condition is anchored at the root of the file system, so it matches from any folder too;
the nudge then speaks only for the plans folder at the root of the edited file's own tree, not for a
same-named folder deeper inside it. Outside the project they serve — a session that stepped into
another repository or a plain folder — the hooks say nothing and write nothing there.

The commit guard runs before every shell call, and most of those publish nothing. By default it is
wired in PowerShell, which starts on every one of them. `-HookShell Bash` puts a check made of bash
built-ins in front of it instead: PowerShell starts only when the call mentions `git` with `commit`
or `push`, an alias with them, or `gh pr create` (or holds a JSON `\uXXXX` escape or the letter
`İ`); every other call ends there, in about a tenth of a second instead of half a second or more.
**The bash form requires that every Windows teammate has Git Bash that Claude Code can find:**
without it, that teammate's commit guard does not run, and they see a hook error on every shell
call. The choice is the team's, and the project's settings keep it: a later run of the installer
without `-HookShell`, on any machine, keeps the form the entry already has, and
`-HookShell PowerShell` switches back. Either way the entry carries `"onFailure": "continue"`: a
guard that fails or runs out of time never counts as a refusal of the call.

Updating the channel means replacing the skill's whole folder: both the settings and the bridge
script point at the folder, not at its contents. Then run the installer again: when a version writes
its entries differently, the installer rewrites its own in place and leaves every other entry as it
was — the changelog says when that is the case. The same run, as always, also appends the channel's
profile sections if one is missing and rewrites the bridge script if it points elsewhere; the report
names each of these.

## What lives where

| File | What it holds |
|---|---|
| `wave-board.ps1` | The tool: announce, post a finding, close what arrived, release a stream, ask who owns this task and which tab runs a stream |
| `lib/wave-board-lib.ps1` | How the board and the claim registry are built: where they live, how they're read, who's alive, who's silent |
| `lib/tab-titles.ps1` | Which tab runs a stream: reading the tab's name from its session transcript, and the tab registry |
| `lib/git-env-clean.ps1` | Strips git environment variables — otherwise the board would end up in someone else's repository |
| `lib/hook-io.ps1` | Reads the data that reaches a hook |
| `hooks/deliver-wave-board.ps1` | Delivery: brings a session the records addressed to it at session start and before every human turn; at session start it also says, in one line, when the commit guard stands aside in this clone |
| `hooks/nudge-wave-plan-edit.ps1` | A nudge when the wave plan is edited: an addition to the plan doesn't catch up with a live neighbour |
| `hooks/guard-claim-before-publish.ps1` | The one refusal in the kit: a commit from a stream that never announced itself is stopped, and handed the line that fixes it; a clone of a contributor's fork is left alone once the profile names its home repository; a subagent commits under the stream of the tab that launched it |
| `hooks/wave-board-deliver.ps1`, `hooks/pretooluse-wave-board-nudge.ps1`, `hooks/pretooluse-claim-before-publish.ps1` | Transitional: the three hooks' names before 1.19.0. Each hands its call to the renamed hook, so settings written by an older installer keep working until the installer is run again |
| `install.ps1` | Install, uninstall, and check wiring |
| `templates/profile.md` | Profile scaffold for a new project |
| `templates/profile-coordination.md` | Coordination sections — the ones the installer adds to a profile that already exists |
| `tests/` | Mechanics checks; run together with the project's own checks |

## Where the records themselves live

The board and the claim registry sit in the repository's shared internal directory
(`.git/wave-board/`). That's why every worktree can see them at once, they never land in any
branch, and they need no merge.

The folder `streams-cache` sits there too: a cache derived from the claims, so that reading the
registry doesn't open every one of them again. It is safe to delete at any moment: the claims are
then read from their own files. While the registry holds 32 claims or fewer, it is neither created
nor read.

## Which tab runs a stream

People name their tabs ("O1-3-1"), and the board answers by that name: the stream listing, the board
listing, the stuck summary and the refusals say "tab O1-3-1" next to a stream; an automatically
named tab shows as "unnamed tab (auto: …)"; a tab nobody knows adds nothing to the line. Two questions
ask about tabs directly:

- `-Mode Who -To <wave/stream, branch or folder>` — one line per answer: address, tab, folder, branch,
  when a person last wrote in that tab, and where the board got the session from (the announcement, or
  the delivery hook); if another tab carries the same name, the start of the session id is added;
- `-Mode Tabs` — the project's tabs, freshest first; tabs silent for over a day in a short separate
  tail, and matching names marked.

The previous session id of the same tab (after a context clear: the same worktree and the same
human-given name) isn't a twin: the listing folds it into the line of the fresh id, and it gives no
another-tab mark.

**A tab name is a hint telling a person where to go, not proof.** It changes addressing and delivery
nowhere: findings still go by the stream's address, and the session id is only for listings.

How the board knows. A claim records the session it was made from — the host puts the session id into
the environment of every command a tab runs. The delivery hook keeps a small record per session in
`.git/wave-board/tabs/`: folder, worktree, the worktree the session started in, tab name; the time of
the last human message is the modification time of a small marker next to it. The name is read from
the session's transcript, and exactly two service records are read from it — the name a person gave
the tab and the automatic one; nothing from the conversation is read or kept. A per-session cache
means only the transcript's new tail is read.

The cost on a human message. The hook runs on every one of them, so on a human message the name is
re-read from the transcript at most every two minutes — a rename reaches the listings on the first
human message after two minutes, and without messages it doesn't; a session start and a stream
announcement always read it. The tab record is rewritten only when its folder, worktree or name
changed, and the message time is a touch of the marker. The tab record and the cleanup run last in the
hook, after the delivery is printed: a slow transcript read won't break the findings' output, but it
won't make the turn faster either — a human message waits for the whole hook. The decision about the
claim's session (below) comes earlier, before delivery, together with the claim mark.

Besides an announcement, the delivery hook writes a session into a claim in two cases, and both are
marked as its guess (an announcement clears the mark):

- **adoption** of a claim filed before this or without the variable — on a human message, only in a
  linked worktree (not the main folder: many tabs live there at once), only by a tab that started in
  that worktree (or started before the kit was updated), and only if no other tab wrote in the same
  worktree within the last day. If the adoption stepped back for another tab, the check is repeated at
  most every two minutes: it walks the whole tab registry. A released or moved claim is left alone;
- **hand-over** to the same tab's new id. Clearing the context and resuming with a fork give a tab a
  new session id, while the name a person gave it carries over. If the claim names another session,
  that session's tab works in the same worktree, and both carry the same human-given name, the claim
  moves to the current one. A new session's transcript appears after the session starts, so while the
  tab has no name its first messages look for the transcript again (no more than five misses in a row)
  — the hand-over doesn't wait two minutes. Tabs with different names, or with no name, never take a
  claim from each other.

Known limits:

- **The session id comes from an environment variable the Claude Code docs don't describe** (relied
  on as observed on 2026-09-13). If it disappears, claims simply stop remembering the session;
  everything else works as before.
- **The automatic name is made up by the model from the conversation**, and every tab of the project
  sees it: the tab record lives in the shared directory and is printed into listings and into the
  neighbours' context. Worth remembering when several people share one project folder.
- **The contents of `.git/wave-board/` are trusted** — any process of the same person can write
  there. So everything printed from the tab registry is cleaned at print time, the transcript path
  from the cache is checked against the transcripts directory, and cleanup deletes only files it
  recognizes by their content (an abandoned half-written side file — by its exact name and age).
- **The claim cache (`streams-cache`) holds copies of the claims' texts.** A claim removed by hand
  may stay in a cache file until that file is rewritten, and a file nobody rewrites any more (one
  left by an earlier version of the kit, say) until cleanup removes it. No decision sees it: the
  directory listing decides which claims exist. A claim that is already in the cache and hasn't
  changed since is answered from it, even if its file cannot be opened at this moment. Cleanup here
  deletes only a cache file that carries the mark in its first line and hasn't been rewritten for 30
  days, and an abandoned side file older than a day, by its exact name; if `streams-cache` is a link,
  nothing is deleted.
- **A tab working in this repository from a tab of another project** gets a tab record only when it
  announces: the delivery hook runs in the project where the tab is open and writes THAT repository's
  registry. Message times and renames aren't tracked here for it.
- **The claim mark reads the file and writes it whole without the registry lock.** If an announcement
  from the same folder wrote a new claim at that very moment, the hook may overwrite it with the old
  content, session included. The window is up to a fraction of a second: between the read and the write
  sit the decision about the session and, at a session start after a context clear, a transcript search
  and read too. The race existed before (the time stamp); it isn't fixed separately — a repeated
  announcement corrects it.
- **Two tabs of one worktree that write their first message in the same second** both pass the
  "another tab" check (neither has a marker yet): a claim without a session goes to whichever writes
  last, and the listing marks it as the hook's guess.
- **A session start or an announcement that coincides with a human message of the same session** may
  give the marker its old time back: they rewrite the marker after noting its time and restore that time
  after the write.
- **Two tabs with the same human-given name in one worktree** (a forked resume while the original is
  still open) are one tab to the board: the claim is pulled to whichever had the last turn, the listing
  shows them as one line, and they get no twin mark.

## Working without a wave

Naming a wave is optional. It's taken from the name of the document that got split; if there isn't
one either, the session joins whatever work is already running nearby, or, if nobody's nearby, a
wave is opened under today's date. The stream number is optional too — the next free one is handed
out.

## An unannounced stream is stopped at the commit

Everything else in this kit is an agreement a session keeps of its own accord. The announcement is
the one thing the rest rests on — a session that skipped it is invisible: a neighbour has nowhere to
send a finding, its tasks show as unowned, and a neighbour asking who owns them is told nobody does.
It can't even be reminded, because there's nothing to send a reminder to.

So the channel refuses exactly once, at the one moment an unannounced stream stops being that
session's private business: `git commit` (and, failing that, `git push` or opening a pull request).
Local work is never touched. The refusal hands back the whole command that fixes it, and nothing has
to be worked out — with no wave and no plan, `-Mode Claim` on its own supplies the wave and hands out
a free number.

It catches forgetfulness, not intent: one deliberate line of shell gets around it, and that's fine —
forgetfulness is what actually happens. Where there is genuinely no stream to announce — a fix to the
channel itself, a bulk chore — the deliberate exception is the environment variable
`PARALLEL_STREAMS_ALLOW_UNCLAIMED=1` for that session, and the refusal names it.

The repository's main folder is not a stream, and there the guard steps aside without being asked:
in the main folder itself and in any folder below it that git counts as part of it. Streams run in
linked worktrees, one each; the main folder is where the person sits and many tabs live at once, and
the rest of the kit already treats it as no stream. A worktree nested inside the main folder (the
default `.claude/worktrees/<name>`) is a worktree, not a subfolder, and is guarded as before. Refusing
in the main folder only sent tabs to announce a stream from there to get past the refusal — a stream
nobody ran — and once it was released, every later commit from the main folder was refused as "no
longer run", with the valve, which a session cannot set for its own hooks mid-session, as the only way
out. Known limit: a stream run from the main folder, against the profile's `## Isolation`, is no
longer caught by this guard.

A subagent commits under its tab's stream. A tab hands its tasks to subagents, and the host may give a
subagent a worktree of its own. Nothing is announced from that folder, and nothing should be: an
announcement there opens a second stream that nobody runs once the subagent is done, and taking the
address over from there moves the stream away from the tab. The tie is the session: the host names
the tab's session in every call a subagent makes, and a claim records the session it was announced
from. So a subagent's commit goes through when an open claim of the project carries its tab's session
— that tab's stream only, never a live neighbour's — and the registry is not touched. A subagent whose
tab runs no open stream under its current session gets a refusal of its own that sends the work back
to the tab (there is no such refusal in the main folder: a subagent commits there as the main folder
does). The tab announces from its own folder (or, after a context clear in a tab with no name of its
own, announces again under the same address), and the commit goes through. A claim filed without a
session (by hand from a terminal, or from a client that does not name it) lends its stream to no
subagent.

The guard asks the registry STRICTLY: an unreadable registry, a dropped drive, a claim file busy for
a moment (its own claim, or another one the cache doesn't hold as it is now) all mean "couldn't find
out", never "the stream didn't announce". In every one of those it
stays silent and lets the commit through — a kit installed into someone else's project has no
business turning its own trouble into a project that can't commit.

## A clone of a contributor's own copy (fork)

A project may take work from someone who works in their own copy of it — a fork — and sends pull
requests from there. The project's settings travel into that clone with everything else, the commit
guard included, but the wave board does not: it lives in the home repository's own folders. Such a
clone has no board and should have none, and without help the guard would refuse every commit
there, leaving the contributor one answer — setting the valve by hand, every session.

Name the home repository in the profile, and the guard steps aside in every clone whose `origin`
points somewhere else:

```markdown
## Home

- `owner/name`
```

- **One address per line, and the line as a whole is the address** — or the address sits in
  backticks, and then the rest of the line may be prose. A list marker is fine (`-`, `*`, `+`, `1.`,
  `1)`), and so are quotes, bold, brackets and a trailing comma or period around the address: they
  come off before the check. Nothing may follow the address on its own line — `owner/name # main`
  does not read.
- **What reads as an address.** `owner/name` (a group path like `group/sub/name` too), the host in
  front (`github.com/owner/name`), or a full address (`https://github.com/owner/name.git`,
  `git@github.com:owner/name`, `ssh://…`). Every part of the path is made of letters, digits, `.`,
  `_`, `~`, `-` and percent-encoded characters (`%20` — Azure DevOps writes a space in a project
  name that way): anything else — `#main`, `@v1`, a bare space — and the line is not an address at
  all. Prose and placeholders in angle brackets are ignored. `<!-- notes -->` and fenced code blocks
  are cut out of the whole profile before the heading is even looked for (one left open runs to the
  end of the profile): a `## Home` inside either is an example or an old version, not the section,
  and a section wrapped whole in `<!-- -->` is switched off.
- **How addresses are compared.** Both sides without the scheme, the user, the port, `.git`, the
  trailing slash and letter case. A line with the host in front is compared with origin's host and
  path, and by its path alone as well: origin reached through an ssh host alias, `ssh.github.com:443`
  or `www.` names another host and is still home. The error falls toward a refusal — the same path
  on another host counts as home too. `origin` is read twice — as written in the clone's settings
  and as git resolves it, with `url.<base>.insteadOf` applied — and either one matching makes the
  clone home.
- **https and ssh meet on GitHub and GitLab.** There both forms of one repository give the same path.
  On other hosts they do not — Azure DevOps (`org/proj/_git/repo` against `v3/org/proj/repo`),
  Bitbucket Server and Data Center (`scm/proj/repo` against `proj/repo`), GitLab served under a
  relative root (`gitlab/group/name` against `group/name`). There, list every form your people clone
  by, one per line.
- **The section is written by a person.** The installer never writes an address into it — its
  scaffold for a new profile carries only a placeholder, which is ignored — and the skill never
  carries the section into briefs: it is read by the commit guard and the delivery hook, nobody else.
- **What changes, and when.** The commit guard reads it only on a publishing command, after the
  valve. In a clone of the home repository it refuses exactly as before. **No `origin` at all**
  counts as home — that is a clear answer from git, and a fork clone always has one. **Git not
  answering, or an origin that does not read** (no repository path in it), counts as "not home" —
  the guard's rule for anything it cannot find out. No section, or nothing in it that reads as an
  address — everything as before.
- **Standing aside is said out loud.** When the guard stands aside in a clone, the delivery hook
  says so in one line at session start — never on an ordinary turn: which origin, and which home
  addresses the section names. In a fork clone that is the design. In the home repository it means
  the section is wrong, and that is how it gets noticed. When origin itself could not be read, the
  line says so and points at git (`git remote get-url origin`), not at the section, which may well
  be right. One case stays silent: a profile that cannot be read at all (a locked file, no
  permission) — the guard stands aside, its rule for anything it cannot find out, and there is no
  section to name in a line.
- **Otherwise the delivery hook and the plan-edit nudge are left as they are** in a fork clone:
  neither ever refuses anything. Where nobody announces, delivery has nothing to bring; the nudge
  speaks once per session, and only when a wave plan is edited. A contributor who wants the channel
  for parallel sessions inside their own fork still has all of it — only the refusal is lifted.

Limits:

- **The sign is the remote named `origin`.** A clone of the home repository that pushes to a fork
  through another remote still counts as home; the valve is for that case. `pushurl` is not looked
  at either: a clone whose `origin` fetches from home and pushes to a fork counts as home and is
  refused, as before the section.
- **A line that reads as an address but names nothing real** — `N/A`, `TODO/TBD`, `and/or`, a typo
  — makes the guard stand aside in the home repository too. Its shape cannot tell it from a real
  `owner/name`; the session-start line is what gives it away. After writing the section, open a
  session in the home repository once: no such line, and a refusal for an unannounced stream, is
  the proof that the guard still stands.
- **A local clone counts as home.** When `origin` is a folder on disk or a `file://` address
  (`git clone <folder>`), no hosted address can match it, and the clone is guarded as it was before
  the section — whether it copies home or a fork.
- **The section is read from the clone's own checkout.** A fork that hasn't caught up with the commit
  adding `## Home` keeps the old behaviour until it does.
- **Git's exit codes were measured on git 2.53.** "No origin" is git answering 2 to
  `git remote get-url origin`. Git before 2.30 answered a missing remote with 128, as for any
  failure, so there a home clone with no origin reads as "could not find out": the guard stands
  aside, and the session-start line says that origin could not be read. Add an `origin` that points
  home, or update git.

## One claim per folder, one leading record per address

A session's key is the root of its worktree, and the unit of accounting is the stream. Three rules
follow from that:

- announcing under a DIFFERENT address from a folder that already holds an unclosed claim is
  refused before it gets recorded: otherwise the previous stream would vanish silently, taking its
  inbox and its tasks with it;
- announcing under an address already held by another folder's claim is refused the same way: two
  leading records for one address would mean a directory listing's order decides who gets the
  finding;
- relocating is legitimate, and done with the takeover key (`-TakeOver`): the session announces from
  the new folder under the same address, the address and the inbox travel with it, and the
  abandoned record in the old folder goes dark — from the outside it no longer answers and receives
  no findings.

Both refusals print ready-made commands, whole lines: run them without reading the code.

## Known limitation: two sessions can carry the same branch name

A stream is called by three names: its number in the wave (`wave6/3`), its branch name, and its
worktree folder name. The branch name comes from the claim filed at announce time, and from
whatever version control says about the worktree right now. If a session renamed its branch and
**did not announce again**, its claim keeps the old name — and that old name still counts as
carried, on equal footing with the real one.

If a neighbour then takes that old name (branch names do get reused in a live repository), two
sessions end up carrying the same name. When that happens:

- a finding sent to that name reaches both sessions;
- closing a finding addressed by name is shared: whichever session closes it first extinguishes it
  for the other one too;
- the true addressee never sees it, releases their stream green with an empty inbox, and the
  finding's author gets an "acknowledged" from a stream they never named.

**What already guards against this.** Only the session the finding is actually addressed to can
close a name-addressed finding, so an unrelated session can't extinguish it. Two claims sharing a
branch name are visible to the eye in the stream listing (`-Mode Streams`). And the
"carries vs. remembers" conflict is resolved: the name goes to whoever carries it now, and whoever
only remembers it no longer answers to it.

**What's still missing.** The "carries vs. carries" conflict isn't resolved: a worktree's real,
current branch name should win over an old name left in a claim that was never re-filed. That
belongs in the same place everything else gets resolved — a second pass over the claim registry
(`Resolve-ClaimNames` in `lib/wave-board-lib.ps1`).

**How to work around it right now.** Address the finding by wave and stream number (`wave6/3`) —
that address can't be confused with anything. And announce again after renaming a branch: that
moves the old name into the claim's memory and it stops counting as carried.
