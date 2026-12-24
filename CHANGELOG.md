# Changelog

All notable changes to this project are documented here.
This project follows [Semantic Versioning](https://semver.org/).

## [1.22.1] — 2026-12-24

### Fixed

- **The kit's tests pass the lint of a project that vendors them.** 1.22.0 brought five places in
  each tree that ruff's `B905` and `UP033` refuse, so a project that lints its copy of the kit with
  its own rules went red on a plain update. The same happened with 1.20.2. This repository checked
  only the formatting of the kit; now its own run lints both copies too. The hooks and the tool are
  the same as in 1.22.0.

## [1.22.0] — 2026-12-24

### Changed

- **Reading the claim registry opens only the claims that changed.** The delivery hook reads the
  whole registry on every prompt and the commit guard on every commit, and a released claim stays
  there for good. With about a thousand claims this one step took most of the time the hooks are
  given, and on a loaded machine they were cut off by their limit — a guard that is cut off guards
  nothing.

  The parsed claims are now kept in a cache next to the registry, the folder `streams-cache` in the
  shared board folder, and the passes over all claims do less work. On a thousand claims the read
  takes about a third of the processor time it took before. The first read after an update still
  opens everything and builds the cache; if it is cut off, the next one goes on from where it
  stopped. A registry of 32 claims or fewer is read as before and gets no cache.

  The answers stay the same. The directory listing still decides which claims exist, so an added,
  changed or removed claim is seen by the very next read. The cache is trusted whole or not at all:
  a damaged file, a file of another version of the kit or an entry of another shape means a full
  read. What depends on the clock, on git or on the other claims is computed on every read. No claim
  is deleted or moved.

  **One deliberate difference:** a claim that has not changed but cannot be opened at that moment is
  answered from the cache. Before, it was skipped, and a strict reader refused.

- **A hook asks git about its own folder once.** Every part of the kit used to ask its own question,
  and starting git is dear on Windows. In the ordinary case — a repository with a commit, the kit in
  the tab's own tree, git 2.31 or newer — the delivery hook starts git 2 times on a prompt instead
  of 7 and 2 instead of 9 at session start, and the commit guard 2 instead of 7. A profile with
  `## Home` adds two starts to the last two, as before; refreshing the list of files a stream has
  touched, at most once in five minutes, adds three, as before. Where one question cannot answer
  everything, each part asks its own again and the answers are the same.

Nothing needs to be done after updating. Copies of an older version keep working on the same registry
next to the new one; they ignore the cache and gain nothing from it. The folder `streams-cache` may be
deleted at any moment.

## [1.21.0] — 2026-11-23

### Changed

- **The commit guard steps aside in the repository's main folder.** The guard refused every
  `git commit`, `git push` and `gh pr create` from the main folder unless that folder held an open
  claim, and the only documented way past it was `PARALLEL_STREAMS_ALLOW_UNCLAIMED=1` for the session
  — an environment variable a session cannot give its own hooks once it has started. So the refusal
  pushed tabs into announcing a stream from the main folder just to commit. In a live project a tab
  did exactly that and released the stream three minutes later; from then on every commit from that
  main folder was refused as a stream that is "no longer run".

  The main folder is not a stream: streams run in linked worktrees, one each, and the rest of the kit
  already treats the main folder as no stream (no claim is adopted there, the stuck-findings summary
  is shown only there, the plan-edit nudge never offers it). The guard now lets publishing commands
  through in the main folder and in any folder below it that git counts as part of it, with or
  without a claim, released or not, and for a subagent working there too. The main folder is
  recognised only when git says so — the folder's own git directory is the shared one — so a
  worktree nested inside the main folder (the default `.claude/worktrees/<name>`), and any folder
  below it, is still a worktree. Linked worktrees are guarded exactly as before: no claim, or a
  released or moved one, is refused, and a subagent's commit goes through only under its tab's open
  stream.

  **Known limit:** a stream run from the main folder, against the profile's `## Isolation`, is no
  longer caught by this guard. The valve stays for what it is still needed for — a fix to the
  channel itself, a bulk chore done from a worktree — and the refusal no longer lists the main folder
  among its cases.

  A claim released in the main folder by such a workaround no longer blocks commits there; nothing
  needs to be done about it after updating.

## [1.20.3] — 2026-11-16

### Fixed

- **A test helper no longer passes a needless explicit UTF-8 argument.** In the installer tests, one
  helper wrote its stand-in script with `.encode("utf-8")`; `str.encode` already defaults to UTF-8,
  so a project that lints the vendored kit with ruff's `UP012` failed on it. No behaviour change.

## [1.20.2] — 2026-11-16

### Changed

- **The commit guard can stop starting PowerShell for every shell call — when the team asks for
  it.** The guard runs before every Bash and PowerShell call, but acts only on a publishing command
  — about 4 % of the calls in a live project. Its own early exit came only after `pwsh` had
  started: half a second and more of wall time and over half a CPU-second per call, more than a
  second under load, paid on the other 96 %. With many sessions at once these starts crowd the
  machine, and hooks that run out of time stop guarding.

  `install.ps1 -HookShell Bash` now writes the guard's entry with `"shell": "bash"` and a check in
  front of it made of bash built-ins only — no new process. The check reads the call and lets it go
  unless the raw call mentions `git` followed by `commit` or `push`, an `alias.` followed by them,
  or `gh` … `pr` … `create`, in any letter case; a `\uXXXX` escape or the letter `İ` (U+0130, which
  the guard's matching takes for `i`) anywhere in the call sends it on as well. Only then does
  PowerShell start, with the same guard and the same call. The tests run through the installed
  entry every command shape the guard's own tests require it to refuse, an upper-case command, a
  command spelled with a JSON escape and commands spelled with `İ`, and each reaches the guard byte
  for byte. On 9 085 real shell calls of a live project, every one of the 313 the guard refuses
  reached it, and about 5 % of all calls still started PowerShell instead of all of them.

  **The bash form requires that every Windows teammate has Git Bash that Claude Code can find.**
  Without it, that teammate's commit guard does not run, and they see a hook error on every shell
  call. So the installer never chooses this form by itself: without `-HookShell` it writes the
  PowerShell form, as 1.20.1 did, unless the project's settings already carry the bash form — a
  form once named is kept by every later run, on any machine. `-HookShell PowerShell` switches
  back, and that too is kept.

  Either way the entry now carries `"onFailure": "continue"`: on Windows without Git Bash the host
  otherwise counts a hook that failed or ran out of time before a tool call as a refusal of that
  call, and the guard's rule is that its own trouble never stops the project.

  Run the installer again after updating: it adds the field to the guard's entry in place.

## [1.20.1] — 2026-11-16

### Fixed

- **The commit guard no longer refuses `git merge --no-commit`.** The guard looked for the words
  `commit` and `push` anywhere after `git` on the line, so a flag or an argument counted as the
  command: `git merge --no-ff --no-commit origin/main`, `git log --grep commit`,
  `git stash push -m x` and `git merge -m "... push ..."` were all refused as publishing, although
  the guard's own comment leaves merges outside it on purpose. A session in a stream that had not
  announced itself could not even start a merge, and was sent to the valve for a command that
  publishes nothing.

  Now `commit` and `push` count only as the git subcommand: after `git` and its global options
  (`-C <path>`, `-c key=value`, `--git-dir`, `--work-tree`, `--no-pager`, and the like). Nothing
  that was refused as real publishing is let through: chains (`&&`, `||`, `;`, `|`, newlines), a
  shell wrapper (`pwsh -c "git commit"`, `bash -c '...'`, `sudo git push`), the plumbing
  `git commit-tree`, an alias made on the spot (`-c alias.x=commit`) and `gh pr create` are refused
  as before. One residue remains on the safe side: the text `git commit` or `git push` written
  inside a quoted argument (a merge message that says "git push") still counts as a command.

## [1.20.0] — 2026-11-16

### Fixed

- **A subagent commits from its own worktree under the stream of the tab that launched it.** A tab
  hands each task to an implementation subagent, and the host may give that subagent a worktree of
  its own. The commit guard knew a stream only by its folder, so every commit from such a worktree
  was refused as "a stream that never announced itself", and the refusal told the subagent to
  announce from there. Both ways out were wrong: an announcement from the subagent's folder opens a
  second stream that nobody runs once the subagent is done (in the project this kit was built in,
  open claims of finished subagents' worktrees piled up in the registry exactly this way), and
  taking the address over from there moves the stream away from the tab, whose release then finds
  nothing to release. The valve was the third way, and a subagent is rightly told not to use it — so
  the tab ended up committing its subagents' work by hand.

  The tie is now the session. The host names the tab's session in every call a subagent makes,
  marking the call as a subagent's, and a claim already records the session it was announced from.
  A subagent's commit goes through when an open claim of the project carries that session — that
  tab's stream only, never a live neighbour's — and the guard writes nothing: the tab's claim stays
  exactly as announced, and the tab's release works as before. A subagent whose tab runs no open
  stream under its current session gets a refusal of its own: it sends the work back to the tab and
  never tells the subagent to announce or take an address over from its folder. A call that is not a
  subagent's — the tab itself in a folder it never announced — is refused exactly as before, and so
  is a subagent whose tab announced without a session (by hand from a terminal, or from a client
  that does not name it).

## [1.19.0] — 2026-11-14

### Added

- **A review on the strongest model that runs only on the person's yes.** Such a model costs
  noticeably more than the workhorse, and as a reviewer it pays for itself only where a mistake is
  expensive and the ordinary review usually misses it — so the person decides, and the session
  advises. A project can now set this up in the profile's `## Review`: which models, where the
  session advises, on what signs and in what words. The plan marks the tasks that get such a
  review, and the mark is that yes. A stream's brief then carries the numbers of its marked tasks
  in block 7, so the session does not ask again, and tells the session to stop and ask when an
  unmarked task turns out risky on the way. At the end of the stream, before its final summary, the
  session advises in a line of its own whether the stream as a whole needs such a review — or
  writes one line in the summary saying why not. The skill, the brief template, the reference and
  the profile scaffold carry it in both languages, and so does the example profile template.

- **Without that setting nothing changes.** A profile whose `## Review` does not set it up gets the
  same briefs as before. Text only: no script, hook or test of the coordination channel changed for
  it.

### Fixed

- **The guards are found from any folder the session stands in.** The installer wrote every hook
  command from the bare working folder — `& "$PWD/.claude/skills/parallel-streams/coordination/hooks/…"`
  — and a hook runs in the session's CURRENT folder. As soon as a session stepped into a subfolder of
  the project, or into another folder altogether, the script was not found: the hook failed with a
  non-blocking error and the action went through unchecked. The commit guard did not refuse, delivery
  did not deliver, the liveness mark was not set — and nothing told that apart from "nothing to say".
  The command now looks for the skill twice: in the folder the session stands in (so a session at
  the root of a worktree that carries its own copy of 1.19.0 or later runs that copy, the version of
  that tree), otherwise in the project the session started in (`CLAUDE_PROJECT_DIR`, which the host
  sets for every hook). A skill installed outside the project keeps its full path, which already
  worked from any folder.

- **The plan-edit nudge fires from a subfolder too.** Its two conditions were written relative —
  `Edit(docs/plans/**)` — and the host matches such a condition against the current folder, so from a
  subfolder it never matched. They are now anchored at the root of the file system —
  `Edit(//**/docs/plans/**)` — so they match from any folder. Such a condition matches a same-named
  folder anywhere on the path too, so the nudge itself now speaks only for the plans folder at the
  root of the edited file's own tree — the main folder or any worktree of the project. A namesake
  deeper inside the project (`src/docs/plans/`) or in someone else's repository gets no hint, and
  does not use up the session's one reminder.

### Changed

- **The three hook files have new names:** `wave-board-deliver.ps1` is now `deliver-wave-board.ps1`,
  `pretooluse-wave-board-nudge.ps1` is `nudge-wave-plan-edit.ps1`, and
  `pretooluse-claim-before-publish.ps1` is `guard-claim-before-publish.ps1`. The new command falls
  back to the project the session started in, and under the old names that fallback would also find
  an OLD copy there — one with no notion of "not our project" — and run it from every folder.
  Measured with a 1.18.1 copy: from someone else's repository it delivered that repository's board
  into the session, left its state files there and refused its commits. Under the new names the
  command finds only a copy of 1.19.0 or later; where there is none, the hook fails to start, as the
  old command did from such a folder. The old names stay in the skill folder as small forwarders
  that hand the whole call — arguments, input, output, exit code — to the renamed hook, so settings
  written by an older installer keep every guard working as before once the new folder is copied
  over. The forwarders will be removed no earlier than the next major version.

- **Outside the project they serve, the hooks do nothing.** Found from any folder, a hook now also
  runs where it used to fail to start: a session that stepped into an unrelated repository or into a
  plain folder. There it says nothing and writes nothing — no delivery of that repository's board, no
  refusal of its commits, no state folder left in it. The project a hook serves is the repository
  holding its copy of the skill, or the repository of the project the session started in; every
  worktree of it counts, because they are compared by their shared git directory. The nudge judges
  by the repository of the edited file, not of the folder the session stands in, so a plan of the
  project itself gets the hint from whatever folder the session stands in. Where the old command
  worked — at the root of a tree with its own copy — a session gets what it got there before, the
  commit guard standing aside in a clone of a contributor's fork included, as long as the project is
  a git repository and git answers. Where git does not answer, or the project is not a git
  repository, all three hooks are now silent (before, delivery still refreshed its liveness mark and
  the nudge could speak; nothing that needs the board is lost), and a copy that lies in a repository
  of its own inside the project — a submodule, a nested clone — no longer acts there for a session
  started outside the project's repository.

- **A skill installed outside the project** (its settings carry a full path) used to act in every
  repository the session stood in. Now it acts only in the repository of the project the session
  started in, and in the repository holding the copy, if any. Three things follow. A session that
  steps into another project wired to the same outside copy no longer gets that project's delivery
  and commit guard there — with the skill installed inside each project it still does at that
  project's root, where the project's own copy runs. The change takes effect as soon as the new
  folder is copied over: an outside install calls the hooks by their old names, and the forwarders
  hand those calls on. And the hooks now depend on the host setting `CLAUDE_PROJECT_DIR`: without it
  they are silent everywhere, a run by hand included.

### Notes

- **Run the installer again after copying the new folder:**
  `pwsh .claude/skills/parallel-streams/coordination/install.ps1`. Copying the folder alone leaves
  the old command form in the settings: the forwarders keep the guards working where they worked
  before, and from subfolders they stay blind. The run rewrites the channel's own entries in
  `.claude/settings.json` in place — the command of each of its entries, now under the new file
  names, and the two conditions of the nudge — and reports each one as "entry fixed up". It
  recognizes its entries in every form it has ever written (`$PWD/…`, a full path, the new form),
  under either file name, adds no duplicates, and leaves every other entry and its order as it was —
  in a file already in the installer's layout, byte for byte; a file in another layout gets
  rewritten in the installer's layout, as on every run, and the report says so. Uninstall removes
  every form under both names. The settings file is usually committed, so each worktree gets the new
  entries when it takes the change from main.
- **Settings in the new form with the skill folder still old: the hooks do not start** until the
  folder is updated — the new file names are not there to be found. Measured with a 1.18.1 copy and
  1.19.0 settings: no delivery, no refusal, no nudge, from the project root or anywhere; each hook
  fails to start with a "not recognized" error, the same non-blocking failure the old command gave
  from a subfolder. It happens when the two do not travel together — settings committed and the
  skill folder not, or the folder switched to a branch from before the update while uncommitted
  settings stay new. Copy the new folder in, or switch back, and it ends.
- **A worktree that still carries a copy from before 1.19.0** is served from its root by the copy of
  the project the session started in, since the new command does not find the old names there.
  Measured with a 1.18.1 copy in the worktree: delivery delivers, the commit guard refuses an
  unannounced commit, and the nudge stays silent on a same-named plans folder of another repository
  while the worktree's own plan, edited next in the same session, gets the hint. The root of ANOTHER
  project that still carries an old copy gets no guard from a session started in an updated project
  until that project updates too; before, its old copy ran there. Both end when the tree takes the
  new copy.

## [1.18.1] — 2026-11-14

### Fixed

- **Reading the claim registry no longer costs claims times worktrees.** The
  delivery hook reads the whole registry on every turn and at session start, the commit guard on
  every commit and push, and so does every run of the board tool. The reader walked every worktree
  for every claim — twice, because the remembered names asked for the carried ones again — and
  every claim for every takeover, normalizing the same paths each time. The registry keeps every
  released claim for good, so the cost only grew: with hundreds of claims beside dozens of
  worktrees one read ate most of a hook's time limit, and on a loaded machine the hooks ran past it.
  A hook cut off at its limit does nothing at all — no delivery, no liveness mark, no guard — and
  looks exactly like "the neighbour has nothing to say". The worktrees' names are now indexed once
  per run and the takeover pass looks its victims up by folder, so the cost per claim no longer
  depends on the registry's size or the number of worktrees. On a real registry of that size the
  first read of a run became about twice as fast, and the number of worktrees no longer multiplies
  it. What remains grows with the number of claims; the worktrees add only their one listing per
  run.

### Notes

- Behaviour is unchanged: on that real registry the whole result of a read — every record's state,
  names, takeover links and order — was compared between the old and the new code, for both
  trees, and came out identical. Released claims are still kept and still read; how long to keep
  them is a separate question this fix doesn't touch.
- A new test counts the path normalizations a read performs and fails if their number per claim
  grows with the registry, and fails too if a claim's carried names are computed more than once.
  It counts work rather than measuring time, so it doesn't flake on a loaded machine.
- Updating is the usual copy of the folder; the installer has nothing new to connect.

## [1.18.0] — 2026-11-12

### Changed

- **A session on a costlier model no longer hands its tier down to the implementer.** The tiers
  said "a task with new logic — the tier the session runs on", which was written when a session ran
  on the project's usual model. Move one session to a model above it — to get a stronger conductor
  and a stronger reviewer — and every implementer in the stream moved with it, at that model's
  price on every step, though implementers are the most numerous subagents a stream runs. The tier
  for new logic is now the session's own, capped at the project's workhorse model: the one the
  project normally runs its sessions and writes code on, named in the profile's `## Delegation`.
  Review stays where it was — never below the session's tier — and that is what makes the cap safe:
  the implementer on the workhorse is checked by the session's own model, exactly as the cheap
  implementer always was. A profile that names no workhorse has no cap, so nothing changes for a
  project until it writes the name down.

- **The model is named in every subagent launch.** An unnamed one is inherited from the session.
  On a session running the usual model that was harmless; on a costlier one it sends the scout and
  the implementer to the session's tier in silence, with the written table still looking obeyed.
  The line every brief carries now says so, and so do the reference, the profile scaffold and both
  example profiles.

- **"When unsure, take the session tier" became "take the tier of a task with new logic".** With
  the cap in place the two are no longer the same thing, and the old wording would have sent every
  doubtful task back to the costlier model.

### Notes

- Text only: no script, hook or test changed. Updating is the usual copy of the folder; the
  installer has nothing new to connect.
- An existing project profile keeps its own `## Delegation` — the installer never rewrites a
  hand-written section. To get the cap, name the workhorse model there.
- The English example profile in `configuration.md` no longer asks for "the strongest model
  available" on review: the rule is "never below the session's tier", as the Russian source says.

## [1.17.1] — 2026-10-16

### Fixed

- **The kit's tests are formatted again, and CI now keeps them so.** A project ships the kit by
  copying its folder over its own copy, and may check that copy with its own formatter. The tests
  added in 1.17.0 had lines such a check rewrote (at a line length of 100), so a plain update to
  1.17.0 went red there with nothing wrong in the kit itself. The coordination tests of both trees
  are now formatted, `ruff.toml` names the line length, and a CI step checks the coordination
  folders of both trees on every pull request. Only the layout of test code changed: no behaviour,
  no hook and no test assertion did.

## [1.17.0] — 2026-10-15

### Added

- **The commit guard steps aside in a clone of a contributor's fork.** A project may take work from
  someone who works in their own copy of it and sends pull requests from there. The project's
  settings travel into that clone, the commit guard with them — but the wave board does not: it
  lives in the home repository's own folders. So every commit in the fork was refused for a stream
  that had nowhere to announce, and the contributor's only answer was setting
  `PARALLEL_STREAMS_ALLOW_UNCLAIMED=1` by hand, every session. Now the profile can name the home
  repository in a new hand-written section, `## Home` — `owner/name`, one per line — and the guard
  stays silent in every clone whose `origin` points somewhere else. A clone of the home repository
  is refused exactly as before.

- **Standing aside is said out loud.** When the guard stands aside, the delivery hook says so in one
  line at session start — which origin, and which home addresses the section names. In a fork clone
  that is the design; in the home repository it means the section is wrong, and the first session
  there notices. When origin itself could not be read, the line points at git, not at the section.
  The one silent case is a profile that cannot be read at all: the guard stands aside, as for
  anything it cannot find out.

### Notes

- **Only what reads as an address counts.** One address per line: `owner/name`, a group path, the
  host in front (`github.com/owner/name`) or a full address. Every part of the path is made of
  letters, digits, `.`, `_`, `~`, `-` and percent-encoded characters (`%20`); quotes, bold,
  brackets, a trailing comma or period and a numbered marker (`1.`, `1)`) around it come off first,
  and anything else on the line — `#main`, `@v1`, prose without backticks — leaves the line out.
  Prose and placeholders in angle brackets are ignored; `<!-- notes -->` and fenced code blocks are
  cut out of the whole profile before the heading is looked for (an unclosed one runs to the end of
  the profile), so a `## Home` kept inside one is not the section, and a section wrapped whole in
  `<!-- -->` is switched off. A placeholder or an example taken for an address would silently switch
  the guard off in the home repository too.

- **How addresses are compared.** Without the scheme, the user, the port, `.git`, the trailing slash
  and letter case, so `https://github.com/Owner/Name.git`, `git@github.com:owner/name` and
  `ssh://git@github.com:22/owner/name` all mean `owner/name`; a line with the host in front is
  compared with origin's host and path, and by its path alone as well, so an ssh host alias,
  `ssh.github.com:443` and `www.` still meet home. `origin` is read both as written and as git
  resolves it (`url.<base>.insteadOf`), and either one matching means home. https and ssh meet on
  GitHub and GitLab; on Azure DevOps, Bitbucket Server and GitLab under a relative root they give
  different paths — list every form there.

- **What counts as home.** No `origin` at all counts as home — a clear answer from git, and a fork
  clone always has one; so does an `origin` that is a folder on disk or a `file://` address. Git
  not answering, or an origin with no repository path in it, counts as "not home" — the guard's
  standing rule for anything it cannot find out.

- **Nothing changes without the section.** The guard reads it only on a publishing command, after
  the valve, and the delivery hook only at session start; the installer never writes an address
  into it, and the skill never carries it into briefs.

- **Limits.** The sign is the remote named `origin`, and `pushurl` is not looked at: a clone of the
  home repository that pushes to a fork through another remote, or through `pushurl`, still counts
  as home; the valve is for that. A line that reads as an address but names nothing real — `N/A`,
  `TODO/TBD`, a typo — makes the guard stand aside in the home repository as well; the session-start
  line is what gives it away. Git's exit codes were measured on git 2.53: before git 2.30 a missing
  remote answered 128, as any failure does, so there a home clone with no origin reads as "could not
  find out" — the guard stands aside, and the session-start line says origin could not be read.

- **Otherwise the delivery hook and the plan-edit nudge are unchanged.** Neither refuses anything,
  and in a fork clone, where nobody announces, delivery has nothing to bring. A contributor who
  wants the channel for parallel sessions inside their own fork keeps all of it.

## [1.16.1] — 2026-09-14

### Added

- **The board now says which tab runs a stream, by the name you gave the tab.** People keep dozens
  of tabs open and name them by hand ("O1-3-1"), but the board knew a stream only by its folder and
  branch — so "which tab is running wave9/3?" had no answer short of searching every session
  transcript, which took minutes. Now a claim remembers the session it was made from (the host puts
  the session id into the environment of every command a tab runs), and the delivery hook keeps a
  small record per tab: its name, its folder, and when a person last wrote in it. The stream
  listing, the board listing, the owner's stuck summary, the intake refusals and both claim refusals
  say "tab O1-3-1" next to a stream; a released one says "was run by tab O1-3-1"; a tab with only an
  automatic name shows as "unnamed tab (auto: …)"; an unknown tab adds nothing to the line.

- **Two new questions: `-Mode Who` and `-Mode Tabs`.** `Who -To <wave/stream, branch or folder>`
  answers in one line per record: address, tab, folder, branch, when a person last wrote there, and
  where the board got the session from (the claim itself, or a guess by the delivery hook). If
  another tab carries the same name, the line adds the start of the session id. `Tabs` lists the
  project's tabs, freshest first, with the claimed stream; tabs silent for over a day go into a short
  separate tail rather than disappearing, and two tabs with the same name are both shown and marked.
  The same tab under its previous session id (after a context clear: the same worktree and the same
  human-given name) is not a twin: `Tabs` folds it into one line, and neither question marks it.

- **Claims filed before this pick their session up on their own** — on the next human message in
  that worktree, and only when the guess is safe. Not in the repository's main folder (many tabs live
  there at once); only by a tab that started in that worktree or before this update (a tab that
  started in the main folder and wandered in to look doesn't take the stream); not while another tab
  wrote in the same worktree within the last day; never for a released or moved claim. The board marks
  such a session as the hook's guess until the tab announces again. When another tab of the worktree
  makes the hook step back, it checks again at most every two minutes rather than walking the tab
  registry on every message.

- **Clearing the context no longer strands the claim.** Clearing the context or resuming with a fork
  gives the tab a new session id but keeps the name a person gave it. When the claim names another
  session of the same worktree and both carry the same human-given name, the claim moves to the new
  session. Tabs with different names, or with no name, never take a claim from each other — two tabs
  in one worktree would otherwise pull it back and forth on every message. A new session's transcript
  appears after the session starts, so while the tab has no name yet its first messages look for the
  transcript again (up to five misses in a row) — the claim moves on the first message that finds it,
  not two minutes later.

### Notes

- **The tab name is a hint, not proof.** It tells a person which window to go to; addressing and
  delivery never use it.

- **Only the name is read from a transcript.** Exactly two service records — the name a person
  gave the tab and the automatic one — are read; nothing from the conversation is read or stored. A
  per-session cache means each read takes only the transcript's new tail, not the whole file.
  The first read looks back at most 64 MB: in today's largest transcripts (up to 270 MB) the host
  repeats the name record at least every 30 MB. A run of lines that only look like name records stops
  the read after 200 of them, and a line longer than 8 KB is never parsed. A human-given name erased
  to an empty string gives way to the automatic one, with a warm cache the same as with none.

- **The automatic name is made up by the model from the conversation**, and every tab of the project
  sees it: the tab record sits in the shared directory and is printed into listings and into the
  neighbours' context. Worth remembering when several people share one project folder.

- **The cost is on every human message, so it is kept to one touch of a small file.** On a human
  message the name is re-read from the transcript at most every two minutes — a rename reaches the
  listings on the first human message after two minutes, and with no messages it doesn't; a session
  start and a claim always read it. The tab record is rewritten only when its folder, worktree or name
  changed; the time of the last message is the modification time of a small marker file. The tab
  record and the cleanup run last in the hook, after the findings are printed, so a slow read can't
  break their output — but a human message still waits for the whole hook, and the decision about the
  claim's session (adoption and hand-over) runs before delivery, with the claim mark. Measured
  inside a fresh hook process on a machine under 57–77% load: a message within two minutes of the
  last read adds about 36 ms (the first draft of this release added about 94 ms on every message); a
  message after a longer pause adds about 0.13 s, most of it PowerShell's first-call overhead.

- **Everything printed from the tab records is cleaned at print time**, not only when the transcript
  is read: control and formatting characters, invisible tag characters and direction switches never
  reach a terminal or a neighbour's context, whoever wrote the record. The cache is trusted only for
  the transcript of its own session inside the transcripts directory, and the cleanup of month-old
  records deletes only files it recognises by their content — never a stranger's `package.json` — and
  doesn't enter a tabs folder that is a link.

- **The session id comes from an environment variable the Claude Code docs don't describe** (relied
  on as observed on 2026-09-13). If it disappears, claims simply stop remembering the session;
  everything else works as before.

- **Known limits of the session guess**, listed in the channel reference: the claim mark still reads
  and writes the claim without the registry lock, and the window is now up to a fraction of a second;
  two tabs of one worktree writing their first message in the same second both pass the "another tab"
  check; a session start or an announcement coinciding with a human message of the same session may
  give the marker its old time back; and two tabs with the same human-given name in one worktree (a
  forked resume while the original is open) are one tab to the board — the claim follows whichever had
  the last turn.

- **Tests never see the real session.** The suite is often run from inside the host, which exports
  its own session id; every check in `test_wave_board.py` now runs with that variable removed and with
  its own temporary config directory, so none of them reads the real transcripts of whoever runs it.
  `test_install.py` needs no such guard: nothing it runs reads a transcript.

## [1.16.0] — 2026-09-07

### Fixed

- **Release now names the order, not just the next step.** Until now, release's final line told a
  session that its last step was writing a line for its stream into the wave plan's "Stream status"
  section — printed *after* the claim was already closed. But the commit guard blocks commit, push,
  and pull-request creation alike from a released stream's folder, so that advice walked straight
  into its own refusal: a session would edit the plan, hit the refusal, take its address back with
  the takeover switch, and release the same stream a second time. The plan line is now written and
  committed *before* release runs — release is the very last command, once there is nothing left to
  commit — and release prints two lines of its own: that committing from this folder no longer works,
  and that a session which notices an uncommitted edit too late takes its address back with the same
  announcement using `-TakeOver`, commits, and releases again.

- **The Russian tree caught up with the project it lives in.** Its board library now defers reading
  the claim registry until an address actually needs parsing, instead of reading it on every board
  call — a change made in the project this kit is developed in and never carried back here. The
  English tree still reads eagerly; porting it is the next change, not this one.

- **The brief template and the skill's own text follow the same order.** The `## Coordination`
  section's release bullet, the skill's step-0 summary of what a brief copies verbatim, and its
  "Done when" block all said "release before saying done" — the exact phrasing the fix above retires.
  All three now state release as the last command, run once there is nothing left to commit.

## [1.15.0] — 2026-09-06

### Added

- **The renderer now reads the map's own table** (`--format table`), so the diagram comes from the
  very table the reader is looking at. Until now the dependencies were retyped into a separate
  notation beside the table, and nothing ever compared the two: a table saying one thing and a
  diagram drawn from another both passed, because each was checked alone.

- **`--check` settles the table too, and the checklist stopped asking.** Six columns in the fixed
  order, "waits for" and "blocks" agreeing in both directions, blank cells where an answer belongs,
  transitive edges, references to streams that are not in the table — each of these was a checklist
  line answered by eye, and the eye is exactly what fails on a table of nine streams. Both language
  copies of the table are read by the one script.

### Changed

- **The self-check list is shorter, and stopped repeating the step above it.** Its map half now
  asks only what needs judgement — review depth, `none` carrying its reason, what the streams share
  while verifying — and its brief half asks one question per line instead of restating, in three
  or four lines each, the requirement step 5 already states. Two wordings of one requirement drift
  apart, and nobody notices which is the real one.

## [1.14.0] — 2026-09-06

### Added

- **A whole class of collisions was missing: what streams share while VERIFYING.** Every dependency
  category asked what a stream *changes*; none asked what it *uses while checking itself*. Two
  streams running the test suite at the same moment can share one local database, one container
  name, one port, one build lock, one cache — and the failure looks nothing like a dependency: tests
  go red in a stream that touched nothing related, or green because a neighbour's migration had
  already been applied to the database both of them use. The dependency reference now carries the
  class, with a table of the usual ones and what separates each.

- **It is deliberately not a column, and never a "waits for".** Serializing streams over a shared
  test database costs hours and fixes nothing; separating them costs a line. So it goes in one line
  under the map's table — what to separate and how — and in the brief of every stream it applies to,
  before the first test run. A column would have read `none` in nearly every row, and the reader who
  acts on it is the stream, not the map.

### Fixed

- **The line that had quietly closed the door on this whole class.** "Shared review capacity is a
  scheduling limit, not a dependency" was written about the queue for a person's attention, and read
  as covering every shared resource — including the ones the tests themselves reach for. It now says
  which of the two it means.

- **Watching what the test command opens is an investigation, not a gate.** Where the list of usual
  suspects stays silent, tracing file access can settle the question — but it must not become a
  condition for starting a wave: it runs before the wave begins, and the most frequent collision of
  the class, a migration one stream adds mid-wave, does not exist yet at that moment.

## [1.13.0] — 2026-09-06

### Added

- **The wave now has an ending.** Until now the skill split a plan and stopped there: the map is
  built once, at the start, and every mechanism in the kit works only while sessions are live. What
  a wave leaves behind is invisible by construction — a task a stream gave up on produces no merge
  conflict, no red test and no duplicated work, so the loss surfaces a wave later, if at all. A new
  mode ("close the wave", "what is left of it", "gather the loose ends") asks the channel for the
  state of every stream, compares the plan's tasks against the merge history, and gathers three
  kinds of remainder: a task nobody finished and nobody is running, a finding whose addressee is
  closed, an inbox left behind by a released stream. Each becomes its own item with ready-made text
  for opening a new session — a line in somebody else's task is not an option, because the stream
  that owned it is gone.

- **The plan's `## Wave Loose Ends` section is now asked for.** The channel's own refusals have been
  sending findings there by name — a released addressee, a stream with no worktree, an inbox left
  behind — while nothing ever required the section to exist. Where it does not, every one of those
  refusals points at nothing and the session following the advice has nowhere to put what it holds.
  The skill now checks for it and offers to add it, the same way it already does for the plan's
  rules section.

## [1.12.0] — 2026-09-06

### Added

- **An unannounced stream is now stopped at the commit.** Until now every part of this kit was an
  agreement a session keeps of its own accord, and the announcement — the one thing all the rest
  rests on — was no exception. A session that skipped it is invisible from the outside: a neighbour
  has nowhere to send a finding, its tasks show as unowned, and a neighbour asking who owns them is
  told nobody does, so they get offered to the person, who cannot know they were planned for that
  stream. It could not even be reminded, because there was nothing to send a reminder to. The
  channel now refuses exactly once, at the moment the omission stops being that session's private
  business — `git commit`, and failing that `git push` or opening a pull request — and the refusal
  hands back the whole command that fixes it. Local work is never touched.

- **The refusal costs nothing to get past when there is genuinely no stream.** Committing from the
  repository's main folder, fixing the channel itself, a bulk chore: the deliberate exception is
  `PARALLEL_STREAMS_ALLOW_UNCLAIMED=1` for that session, and the refusal names it. The guard catches
  forgetfulness, not intent — which is enough, because forgetfulness is what actually happens.

- **A released stream gets its own refusal.** Its address leads nowhere: findings for it are refused
  at intake and its tasks show as unowned again, so committing on would leave the work behind an
  address nobody can reach. The way out offered is the one that works — take the address back, or
  take a free number.

### Fixed

- **"Couldn't find out" is never taken for "didn't announce".** The guard reads the claim registry
  strictly: an unreadable registry, a dropped drive, or a claim file busy for a moment leave it
  silent and let the commit through. Read tolerantly, all three come back empty — indistinguishable
  from a stream that never announced itself — and the kit, installed into someone else's project,
  would have turned its own trouble into a project that cannot commit. Caught by the check that
  replaces the registry folder with a file.

## [1.11.0] — 2026-09-04

### Fixed

- **A subagent's report no longer reaches the person raw.** Every brief now tells the session to
  name two addresses in the briefs it writes for its own subagents: the detailed report goes to a
  file the session reads itself, and five to ten lines in plain language come back as the answer.
  Observed the same day, in a session editing this kit: not one of its own forty-four messages
  carried any code — a sweep over the whole transcript confirmed it — and the person still received
  "a message full of code". It was that session's implementer's last answer, which the harness
  delivers as its own message and displays whole, ahead of anything the session decides. The
  existing rule ("a subagent's report is raw material, never text to forward") was not broken and
  could not help: it governs what the session *forwards*, and this text went around it. The demand
  for maximum precision is unchanged word for word — only its address moved.

- **The wording that could not be honoured is gone.** "Keep all of it inside this session" read as
  achievable while there was nothing to achieve it with; the brief, the skill's self-check, the
  block offered for a project's permanent rules file, the README and the worked example now all
  carry the two addresses instead.

## [1.10.0] — 2026-09-04

### Fixed

- **A claim can no longer erase a live stream.** Announcing a *different* stream from a folder that
  already holds an open claim is refused **before a single byte is written**, and so is announcing
  an address that an open claim of *another* folder already leads. Both refusals name the rival's
  state, whether its folder is still on disk, and every way out as a whole line you can copy. Three
  observed incidents drove this: on 2026-08-31 a stream vanished from the board when a second stream
  was announced from the same shared folder — its tasks looked untaken, findings were never
  addressed to it, and its own release closed somebody else's record; a session that moved to its
  own worktree left the address doubled, so which session a finding reached was decided by the order
  of a directory listing; and a bare re-announcement moved a stream into a wave named after today's
  date.

- **Moving a stream to another folder is a first-class move, not a collision.** Announce the same
  address from the new folder with `-TakeOver`: the address, the inbox and the branch names the
  stream is remembered by all travel with it, while the abandoned record in the old folder goes
  quiet — it stops leading the address, stops receiving findings, and says so when that session
  tries to release it. The rival's claim file is never touched, so an older copy of the kit in a
  neighbouring worktree still reads it exactly as it did yesterday.

- **A move survives the folder being reused.** Each claim now remembers the moves it made, so a
  folder taken by the next stream no longer resurrects the record it had superseded. A chain of
  moves A→B→C leaves exactly one leader, and the session that lost the address is told where the
  address really went — the *end* of the chain, not the middle folder that has since moved on.

- **A succession edge acts by time, not by topology.** The edge does not apply once it is *proven*
  that the loser's claim began after the moment of the move. This closes the return ring (two
  sessions handing an address back and forth), the chain above, and the case where an address is
  honestly released and the original folder announces on it again.

- **A claim that is superseded the moment it is written says so, and exits non-zero.** A plain
  success would read as "announced, working" to a session that does not exist from the outside.

- **Every printed way out works.** The take-over key is only suggested where there is somebody to
  take the address from; where no record leads it any more, the session is told to announce under a
  free number instead.

### Changed

- **The rule is stated once, everywhere:** one open claim per folder and one leading record per
  address. The brief template, the profile templates, the profile field descriptions and the
  channel's README all carry that wording, together with the sentence that a move keeps the stream.

- **The project-side fix this kit briefly carried in one repository is removed.** It refused a bare
  re-announcement of the same stream and offered a force key that overwrote another stream's claim —
  the overwriting session inherited the victim's branch names and its mail. Both are gone: a bare
  re-announcement passes and keeps its address, and no force key exists anywhere in the tool.

## [1.9.1] — 2026-08-31

### Fixed

- **Escalation is now a span, not a trigger.** The map's escalation column names where the deeper
  mode starts *and* where it ends — "steps 3-4", "whole stream" — so the reader knows in advance how
  long the expensive mode runs.
- **Every brief that asks for the mode also asks for it back off.** Block 6 carries two requests:
  turn it on before the span, and — the moment the last flagged step is done — **stop**, ask in a
  line of its own for the mode to be turned off, and continue only after the answer. A stream that
  needs the mode from first step to last puts the off request at the top of its final summary.
- **Off is a stop, not a remark.** The brief template, the profile field, the profile templates and
  the self-check all say it: mentioning the mode inside a report does not end it. Both escalation
  requests are named as fork questions, so a session honouring "write at three moments" does not
  swallow them as status.

### Why

Observed 2026-08-31, in the project this skill was built in. The person turned the expensive mode on
when a stream asked, the stream did the flagged work — and then kept running in that mode through
sequential implementation, mechanical edits and the merge chore, because nothing had ever told it to
ask for the mode back off. No rule was broken: every brief said how to ask for the mode, none said a
word about ending it. The switch is manual in both directions, and only one of them was written
down.

The asymmetry decides the default. A session stopped for an answer spends nothing; a session
carrying on in the deeper mode spends on every step it takes. So the rule is stop, and the person
never has to track the mode themselves.

## [1.9.0] — 2026-08-31

### Added

- **Rules now have somewhere to live that a brief cannot reach.** New profile section
  `## Persistent rules` names the file every session in the project loads on start — `CLAUDE.md`,
  `AGENTS.md`, whatever the harness reads. Before writing briefs the skill checks that file exists,
  and says in one line when it does not. It never writes there uninvited: it offers a ready block,
  `references/persistent-rules.md`, and waits.
- **The plan is treated as a rules carrier too.** When the plan sits in the folder named by
  `## Plans`, the skill checks it for a section holding the rules that apply to every stream, and
  offers to add one when it is missing. A brief is pasted once; the plan is what a session opens for
  itself, and a task re-cut by hand from the plan carries only what the plan carries.
- **Installation asks about it** (new step 3b), and the closing report tells the user where the
  rules that must survive outside this skill belong.
- **A section for the symptom**, in the README and in the new reference: the skill is current, the
  profile is current, both state the rule plainly — and sessions break it anyway. The answer is
  never the skill's version; it is what those particular sessions actually read.

- **A full Russian translation**, in `localization/ru/` — the skill, all four references, the brief
  template and the profile template. Install that directory instead of the English one for projects
  whose sessions talk to their owner in Russian. Profile section headings stay English in both, since
  the skill looks them up by name; the coordination channel there is Russian by origin rather than
  translated, and the diagram renderer is shared.

### Why

Observed 2026-08-31, in the project this skill was built in. 1.8.0 had settled that a subagent's
report is never forwarded to the person, and both the skill and the profile said so. A wave of nine
sessions pasted their subagents' reports to a person who does not read code anyway — file paths,
tables of dependency files, lines of configuration. The wave plan had been written by hand and
carried no rules section; the repository had no persistent rules file at all. Nothing was disobeying
a rule: the rule existed in two places, and neither was a place those sessions could see. Three
carriers, one text — the persistent file, the plan, the profile — is what closes that.

## [1.8.0] — 2026-08-28

### Added

- **Every brief now settles what reaches the person, not only who does the reading and writing.**
  A subagent's report is raw material for the session and is never forwarded: not whole, not
  summarised, not reworded with the code names left in. The other half matters just as much —
  subagents are asked for *more* precision, not less, because trimming at the source makes worse
  decisions while the person still gets a retelling. Observed 2026-08-27: a stream sent a research
  subagent, got back exactly what it should have — paths, line numbers, exact strings — and pasted
  all of it into the chat of a person who does not read code. It had broken no rule: the briefs
  named the delegation and said nothing about its output, which reads as "show everything you
  receive".
- **Three moments, and nothing between them.** One line per task before it starts (no permission
  asked, no answer expected) is the only point where the person can say "not that" before an hour
  is spent. A fork question must stand on its own — conversations get compacted, and whatever the
  question leaned on is gone by the time it is read. A summary at the end and one after the review
  gate, both ending in actions rather than findings: what changed, then either nothing needed or a
  numbered list of what the person does. No running status: the work is already visible moving.
- **Translating is not hiding**, said out loud in the brief, because a session told "no details"
  starts smoothing over bad news. Specifics a decision needs — how long, what breaks, where the
  risk sits, what is still unknown — are given in full, in plain words, and so is everything that
  went wrong.

### Fixed

- The version badge in the README had been left at 1.5.0 for three releases.

## [1.7.0] — 2026-08-26

### Changed

- **The reviewing subagent now reads the finished task against the brief instead of hunting for
  logic bugs.** Two subagents of the same model do not catch each other's blind spots: same engine,
  same reasoning, one pass, and nothing weighs the reviewer's findings before they turn into another
  round of fixes. What the reviewer does have is a position the implementer cannot take — it never
  formed a picture of what the brief meant, so it reads the words that are there instead of the
  intent it remembers. That makes it good at one thing: whether the finished work matches what was
  asked — point missed, point solved differently, a test that asserts nothing, a fork in block 8
  decided unilaterally. It is also the one question the review gate can never answer, because the
  gate sees the diff from outside and has never read the brief. Keeping the reviewer to the brief is
  what makes it cheap, too: brief, implementer's report, and only the code needed to answer, instead
  of the whole diff at the gate's price.

## [1.6.1] — 2026-08-26

### Changed

- **A short, uniform stream is now reviewed once at the end instead of task by task.** 1.6.0 named
  one reviewer per finished task and left it at that, so a stream of two small tasks of the same
  kind paid for the same machinery as a stream of eight. Two or three small tasks of one kind get
  read in one sitting anyway, and a finding in the first has almost nothing built on top of it yet;
  task-by-task review earns its cost on a long stream, where later tasks stand on earlier ones and a
  late finding means redoing what was built on the mistake, and on a mixed stream, where one
  reviewer at the end would have to hold several unrelated kinds of work at once. The brief now
  carries the answer explicitly — left unsaid, it reads as task-by-task for a two-task stream too.

## [1.6.0] — 2026-08-26

### Added

- **Every brief now invites the session to object to the brief itself, before it starts.** A brief
  reads as settled: written by whoever is paying, delivered before any of the work, and disagreeing
  with it looks like refusing to start — so a session that spots a step which cannot work builds
  around it silently. Block 8 now carries a standing invitation to say so first, explicitly free of
  cost even when the objection overturns an instruction, together with the requirement to mark what
  was verified apart from what is assumed in every report. Observed 2026-08-24: one session given
  that permission stopped four wrong conclusions in a single evening, two of them instructions from
  the person who wrote its brief. All three parts are load-bearing, and one refusal to hear an
  objection ends the practice silently.

### Changed

- **Delegation now has a stated shape, because the intuitive one is the expensive one.** The brief
  named who writes and who reviews but never how many of them, and sessions filled the gap by taste.
  Observed 2026-08-26: a wave spent most of its budget on machinery rather than code — the reviewer
  re-called after every round of fixes instead of once per finished task, the same subagents woken
  five times each with their whole accumulated conversation re-sent every time, and findings handed
  back one at a time so each opened its own round. The brief now states all three: one reviewer per
  finished task, a fresh subagent per task, the review's findings back in a single round.
- **Working through a review list is a cheap-tier job.** The tier table covered new logic and
  mechanical tasks but said nothing about fixing what a review found, so rounds of fixes inherited
  the session's own tier — the most expensive way to apply a list of corrections to code that
  already exists. Unless a finding reopens a design choice, that work is mechanical.
- **The worked example and the README brief match the current skill again.** Both still showed the
  model tiers from 1.1.0, which 1.4.1 had replaced.

## [1.5.0] — 2026-08-25

### Added

- **A coordination channel, shipped inside the skill and off by default.** Splitting a plan leaves
  a second problem untouched: once the sessions are running they are blind to each other, and a
  plan edited after they started never reaches them — each read it once, at its own start. A
  finding one session makes for another had no way to arrive, and "who owns this task?" had no one
  to answer it. `coordination/` now carries the machinery: a board, a claim registry, two hooks, an
  installer and its tests. One command installs it into a project; a profile with no
  `## Coordination` section leaves the skill behaving exactly as before.
- **Five commands the skill writes into every brief** when the profile declares the channel:
  announce the stream on start, send a finding to a live neighbour, close what arrived, release the
  stream before saying done, and ask who owns a task before proposing work outside your own.
  Addresses are stream numbers from the plan (`wave6/3`) — branch names drift within a wave, the
  number does not.
- **The board and the claims live in the repository's shared internal directory**, so every
  worktree sees them at once, they belong to no branch, and they never need merging.

### Changed

- **A project with no waves and no plan file is supported.** The wave used to be required, and a
  session working outside one had nothing to write its claim into. Now the wave comes from the
  plan's file name; failing that, the session joins work already running next to it; failing that,
  a wave is opened under today's date. The stream number can be left out too — the next free one is
  issued.

### Fixed

- **Two sessions starting in the same second no longer take the same stream number.** Found by a
  test run on a build box, along with six more defects of the same family — each silent, each
  ending with a finding delivered to the wrong session while both sides believed all was well.

### Known limitation

- **One branch name can be worn by two streams.** A session that renamed its branch and did not
  announce again keeps the old name in its claim, and that name counts as worn. If a neighbour then
  takes the freed name, a finding addressed by it reaches both. Addressing by `wave/stream` is
  never ambiguous; the full account, and where the fix belongs, is in `coordination/README.md`.

## [1.4.1] — 2026-08-20

### Changed

- **The implementation tier splits in two: mechanical work goes cheap, new logic stays on the
  session's tier.** Once every task started going to an implementation subagent, a single
  "implementation — the tier this session runs on" row meant a wave of ten streams ran even its
  rename-a-field tasks on the most expensive tier. A task with a worked example next to it, where
  the job is "do the same for this case", now goes to the cheap fast tier; a task with new logic —
  no example to copy, a choice between options, or money, permissions, or schema involved — stays on
  the session's tier, and so does anything the session is unsure about.
- **Review is pinned to the session's tier, not to whoever wrote the code.** With a cheap
  implementer allowed, "no weaker than the tier that wrote the code" would have let a cheap review
  follow cheap work. A cheap implementer is safe precisely because a stronger model checks it.

## [1.4.0] — 2026-08-20

### Changed

- **The brief now delegates the writing, not only the reading.** Block 4 named research subagents
  and said nothing about implementation, and sessions read that as permission to write everything
  themselves: an entire wave kept its research subagents and ran zero implementers, with hundreds of
  hand-written lines passing through the chat in front of a person who does not read code. Each task
  in a brief now goes to an implementation subagent with a separate subagent reviewing it, rounds of
  fixes included; the session conducts, talks to the person, and owns the branch and the merge.
- **"Do not delegate an edit" is gone from the reference.** It was the line that made hand-writing
  look correct. The exception that remains is a change small enough that briefing a subagent would
  cost more than making it.

## [1.3.0] — 2026-08-17

### Changed

- **The map and the briefs are printed in the reply, not parked in a file.** The output format said
  "one copy-paste block per stream" and left where unstated, so sessions kept writing the briefs to
  a document and pointing at it — which turns a copy into: open the file, find the stream, select
  the block. The format now states it: the reply *is* the deliverable, and a file is written only
  when the person asks for one, in addition rather than instead.
- **Every brief's heading carries its launch moment** — `Stream 1 — start now`,
  `Stream 3 — after stream 1 merges`, `Stream 8 — after streams 5, 6, 7 merge`. The heading used to
  repeat the stream's name, which the brief's own title says one line later; what the reader
  actually needs there is which sessions can be opened today. With the moment in every heading, the
  list of headings is the launch order.

## [1.2.0] — 2026-08-16

### Changed

- **Review depth is now read off the stream, not off the author's confidence.** The old rule said
  "default high, lighter for mechanical work", which asked each session to rate the difficulty of
  its own work — a judgement authors make generously and consistently. Depth now comes from what
  the stream touches: money, access control, secrets, personal data or an outside-reachable surface
  at the deepest gate plus a security review; a change that spreads, or a new contract other
  streams call, deep; one area following an existing pattern, lighter.
- **A stream whose diff cannot change behaviour may answer `none`.** Documentation, translated
  strings, comments, a version bump, a file moved unchanged — running a gate over those buys
  nothing, and the previous wording had no way to say so: the lightest thing a brief could write
  was still a gate. The mandatory part was never the gate, it is the *line* — silence is what the
  rule exists to prevent.
- **Every `none` carries a fallback.** `none` describes the diff, not the intention, and a stream
  planned as documentation-only that ends up editing a function is a code stream that skipped its
  review. The brief now states the return condition in the same block: touch executable code and
  the profile's default gate runs before the pull request. The done-when checklist checks the claim
  rather than the plan.

### Added

- Profiles can **forbid `none`** in `## Review` — regulated code, audit trails, teams that review
  everything on principle. Then every stream carries a gate and the skip row never applies.

## [1.1.0] — 2026-08-15

### Added

- **Delegation is now part of every brief.** Splitting a plan into streams turned out to kill the
  habit of spawning research subagents: a session with a whole stream to itself feels parallel
  enough, reads with its own hands, and carries every opened file in a context that is re-sent on
  every step until the stream ends. The "How to work" block now names the behaviour — sweeps, prior
  art, consumer lists and broad searches go to a subagent — and names it as permission, so no
  session has to ask whether it may look something up.
- **Model tiers are fixed in writing, not chosen per case** — research on the cheap fast tier,
  delegated implementation on the session's own, review never below the tier that wrote the code.
  Overridable through the new `## Delegation` profile section.
- Self-check gained the matching line, so a brief without the delegation rule is a defect.

### Changed

- **Ships as a skill, not as a plugin.** The plugin manifests are gone and the install docs lead
  with the project directory (`<repo>/.claude/skills/parallel-streams/`). A plugin installs per user
  and then follows you into every project you open, while this skill is only useful where plans are
  big enough to split; living in the repository also means your teammates get the version you
  committed. Updating is copying the directory over the old one — there is nothing to unregister.
  Anyone who installed the 1.0.0 plugin: remove it, copy the directory in instead.

## [1.0.0] — 2026-08-15

First public release.

### Added

- **The skill** — splits an approved plan into parallel work streams: dependency map plus one
  self-contained brief per stream.
- **Generated diagrams** — `render_map.py` computes every character position and verifies its own
  output with `--check`. Standard library only, Python 3.9+.
- **Dependency analysis reference** — what counts as a cross-stream dependency, what only looks
  like one, the traps that read as independent, and how to cut a cycle.
- **Brief template** — fixed block order, with escalation and review mandatory in every brief.
- **Project profiles** — `.parallel-streams.md` carries your isolation model, test command, review
  gate, and merge policy into every brief. Template and a real-world profile included.
- **Three install paths** — ask your agent (see `INSTALL.md`), the plugin marketplace, or a
  directory copy.
- **Worked example** — an approved plan and the full split produced from it.
