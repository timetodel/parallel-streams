#Requires -Version 7
<#
Shared plumbing for the wave board: where it lives, how it's read, who a finding is addressed to,
and whose session is alive.

A separate file because there are two consumers, and they must understand the board IDENTICALLY:
the tool (`../wave-board.ps1`, which writes and closes entries) and the delivery hook
(`../hooks/deliver-wave-board.ps1`, which brings entries into a session). Let their addressing
rules drift apart and a finding silently fails to arrive — and it looks exactly like "the neighbour
has nothing to say."

The file does nothing by itself: it only declares functions.
#>

# ‼️ Strip git environment variables BEFORE the first call to git. Otherwise, with an externally
# set GIT_DIR, the board ends up in the WRONG repository (git is asked for the common directory
# and answers with the one it was given), the branch name comes from someone else's tree, and the
# whole list of live sessions is someone else's too. All of this silently: the one who posted the
# finding is sure it was delivered, while the neighbour "has nothing to say" — the exact thing the
# board was built to prevent.
# The full breakdown of this trap is in the included file.
. (Join-Path $PSScriptRoot 'git-env-clean.ps1')

# The name of the tab running a stream, and the tab registry — in a file of their own: reading a
# session transcript is a boundary of its own, and everything taken from a transcript has to be
# visible in one place.
. (Join-Path $PSScriptRoot 'tab-titles.ps1')

function Get-GitMarkerFolder {
    param([string]$Path)
    # The nearest folder upwards (the folder itself included) that holds `.git` — by the disk, with no
    # git start. That is how git itself looks for a repository, so two folders with one answer share
    # one repository.
    #
    # ‼️ Empty means "the disk can't tell", not "there is no repository": the caller then asks git.
    # Hence the refusals. From a linked folder git climbs from its real location, not from where the
    # link stands. And a folder with its own `HEAD` may be a git directory, which git would take for a
    # repository before it ever reached the `.git` above it. The same for a path with a `..` part:
    # climbing by text would go from it not up but down. Removing `..` from the text is no good either —
    # on Linux and macOS `link/..` is the parent of wherever the link leads.
    if (-not $Path -or -not [System.IO.Path]::IsPathFullyQualified($Path)) { return '' }
    if ($Path -match '(^|[\\/])\.\.([\\/]|$)') { return '' }
    try {
        $dir = $Path
        while ($dir) {
            # In a worktree `.git` is a file, not a directory.
            $marker = [System.IO.Path]::Combine($dir, '.git')
            if ([System.IO.Directory]::Exists($marker) -or [System.IO.File]::Exists($marker)) { return $dir }
            if ([System.IO.File]::Exists([System.IO.Path]::Combine($dir, 'HEAD'))) { return '' }
            if ([System.IO.File]::GetAttributes($dir) -band [System.IO.FileAttributes]::ReparsePoint) { return '' }
            $dir = [System.IO.Path]::GetDirectoryName($dir)
        }
    } catch {
        return ''
    }
    return ''
}

# git's answers by the folder asked from; `$null` — the single question failed there. Folder names are
# compared letter for letter: an ordinary PowerShell set would merge folders differing only in case.
$script:WaveBoardGitAnswers = [System.Collections.Generic.Dictionary[string, object]]::new()

function Get-GitAnswers {
    param([string]$Path = $PWD.ProviderPath)
    # Everything the kit asks git about the CURRENT folder — in one start. The delivery hook is called
    # on every user message, and on a busy machine every git start waits for both the processor and the
    # antivirus: asked one by one, these questions cost it about as much as reading the whole registry.
    #
    # ‼️ `$null` — the single question gave no answer, and the caller must ask its OWN, former one. It
    # is not "there is no repository": in a repository without a single commit git fails on the branch
    # name, yet names the root and the git directories when asked for them separately. Asked about
    # another folder — `$null` too.
    #
    # The answer is remembered for the FOLDER, not for the process: the nudge hook changes the current
    # folder as it goes. A failure is remembered too, otherwise the single question would be added to
    # each of the former ones.
    $here = $PWD.ProviderPath
    if (-not [string]::Equals($Path, $here)) { return $null }
    if (-not $script:WaveBoardGitAnswers.ContainsKey($here)) {
        $script:WaveBoardGitAnswers[$here] = $null
        # No marker in sight — there will almost certainly be no full answer, and the extra start would
        # fall on every move of a tab that stepped into a plain folder.
        if (-not (Get-GitMarkerFolder -Path $here)) { return $null }
        try {
            # ‼️ The git directories are asked for TWICE, and the order is not accidental:
            # `--path-format` affects what stands after it. First — the way git names them itself (from
            # the main folder's root that is `.git`), then — canonically. Both forms are needed: the
            # first builds the board path a human sees, the second compares repositories.
            $said = @(& git rev-parse --abbrev-ref HEAD --show-toplevel --show-prefix --git-dir `
                    --git-common-dir --path-format=absolute --git-dir --git-common-dir 2>$null)
            # ‼️ Exactly seven lines, with a full path where the root belongs: otherwise the answers
            # would shift and a foreign line would pass for the tree's root. Git older than 2.31 prints
            # the unknown `--path-format` back as an extra line; about the branch, when the name `HEAD`
            # is ambiguous in the repository, git prints nothing and exits with success; a line break
            # in a folder's name splits an answer in two.
            if ($LASTEXITCODE -eq 0 -and $said.Count -eq 7 -and [System.IO.Path]::IsPathRooted($said[1])) {
                $script:WaveBoardGitAnswers[$here] = [pscustomobject]@{
                    Branch            = $said[0]
                    TopLevel          = $said[1]
                    Prefix            = $said[2]
                    GitDir            = $said[3]
                    CommonDir         = $said[4]
                    AbsoluteGitDir    = $said[5]
                    AbsoluteCommonDir = $said[6]
                }
            }
        } catch {
            # Silent: the caller asks its own question next and sorts out the reason itself.
        }
    }
    return $script:WaveBoardGitAnswers[$here]
}

function Get-BoardPath {
    param([string]$Override)
    if ($Override) { return $Override }
    # The shared directory, not one per worktree: it's the same for every tree, sits outside
    # branches (so it can't get stuck inside someone else's claim), and survives the worktree
    # being deleted along with the closed session.
    # From the main folder git answers with a relative path; from a worktree, an absolute one.
    $known = Get-GitAnswers
    $common = if ($known) { $known.CommonDir } else { & git rev-parse --git-common-dir 2>$null }
    if ((-not $known -and $LASTEXITCODE -ne 0) -or -not $common) {
        throw 'not a git repository — the wave board has nowhere to live'
    }
    $common = $common.Trim()
    if (-not [System.IO.Path]::IsPathRooted($common)) { $common = Join-Path $PWD $common }
    return Join-Path (Resolve-Path $common).Path 'wave-board/board.jsonl'
}

function Get-StreamKey {
    param([string]$Raw)
    # A single stream gets called three ways: by branch (`feat/wave3-plan-clock`), by worktree
    # folder (`wave3-plan-clock`), and by folder with the branch's slash swapped for a plus
    # (`feat+wave4-measure-and-accept`). We fold them all to one key, otherwise a finding addressed
    # by branch name won't find a session that knows itself by folder name.
    if (-not $Raw) { return '' }
    $key = ($Raw -replace '\\', '/') -replace '\+', '/'
    $key = $key.Split('/')[-1]
    $key = $key -replace '^worktree-', ''
    return $key.Trim().ToLowerInvariant()
}

function Get-StreamKeys {
    param([string]$Raw)
    # All keys for the named stream. A branch name and a folder name usually fold to the same key,
    # but NOT always: worktree `oddfolder-tab` with branch `feat/oddbranch-tab` gives two different
    # ones. Release writes one of them, while a lookup asks by the other — and it fails to
    # recognize its own stream's release.
    $key = Get-StreamKey -Raw $Raw
    $keys = [System.Collections.Generic.List[string]]::new()
    if ($key) { $keys.Add($key) }
    foreach ($tree in (Get-Worktrees)) {
        $branchKey = Get-StreamKey -Raw $tree.branch
        $folderKey = Get-StreamKey -Raw $tree.path
        if ($key -ne $branchKey -and $key -ne $folderKey) { continue }
        if ($branchKey) { $keys.Add($branchKey) }
        if ($folderKey) { $keys.Add($folderKey) }
    }
    return @($keys | Where-Object { $_ } | Select-Object -Unique)
}

function Get-CurrentKeys {
    # A session has two keys: by branch and by working folder name. Either one matching means the
    # finding is hers.
    #
    # We ask git ONCE per run, same as for the worktree list. The delivery hook gets called on
    # every user message, and it needs the stream's names twice — once to parse the registry and
    # once to select its own entries; a second git call would have been a cost for nothing.
    if ($null -ne $script:WaveBoardCurrentKeys) { return $script:WaveBoardCurrentKeys }
    $keys = [System.Collections.Generic.List[string]]::new()
    try {
        $known = Get-GitAnswers
        $branch = if ($known) { $known.Branch } else { & git rev-parse --abbrev-ref HEAD 2>$null }
        if (($known -or $LASTEXITCODE -eq 0) -and $branch) { $keys.Add((Get-StreamKey -Raw $branch.Trim())) }
    } catch {
        # Detached HEAD or a broken git — the second key is enough.
    }
    # We take the folder name from the worktree ROOT, not from the current directory: a session
    # that has stepped into a subfolder otherwise starts calling itself by that subfolder's name and
    # stops answering to its own.
    $keys.Add((Get-StreamKey -Raw ((Get-TreeRoot) -split '/')[-1]))
    $script:WaveBoardCurrentKeys = @($keys | Where-Object { $_ } | Select-Object -Unique)
    return $script:WaveBoardCurrentKeys
}

function Get-FailureReason {
    param($Failure)
    # A human reads the reason, but system messages come in the system's language — here, English.
    # We translate the common case (someone else has the file open) ourselves; everything else we
    # pass through as-is, but flag it as "a system message", so a foreign phrasing isn't mistaken
    # for ours.
    $message = "$($Failure.Exception.Message)".Trim()
    # Both an English and a Russian pattern: the OS may report this in either language depending on locale.
    if ($message -match 'being used by another process' -or $message -match 'используется другим процессом') {
        return 'the file is locked by another process'
    }
    if ($message -match 'Access to the path .* is denied' -or $message -match 'Отказано в доступе') {
        return 'no access to the file'
    }
    return "system message: $message"
}

function Add-BoardLine {
    param([string]$Path, [string]$Line)
    # ‼️ We cut the path with plain string ops, and create the directory inside the try/catch. Shell
    # path parsing asks the shell about the drive, and on a missing drive (or a dropped network
    # share) it dies outright — a raw English system message leaked out instead of our own error.
    # This was fixed for posting; accepting a finding failed the exact same way (reproduced).
    $dir = [System.IO.Path]::GetDirectoryName($Path)
    try {
        if ($dir -and -not (Test-Path -LiteralPath $dir -PathType Container)) {
            New-Item -ItemType Directory -Path $dir -Force -ErrorAction Stop | Out-Null
        }
    } catch {
        # Stay silent: the write attempt below will name the real reason, and it'll do it in plain terms.
    }
    # Append-only, with retries: several sessions write to the board at once. Rewriting the whole
    # file would lose a neighbour's line, and a neighbour holding the file busy lasts a fraction of a
    # second.
    $reason = 'reason unknown'
    for ($try = 1; $try -le 10; $try++) {
        try {
            # Open for read-write, not append: before writing our line we need to look at how the
            # file currently ends. A truncated write (a session closed mid-word, disk ran out)
            # leaves no trailing newline, and gluing a new record onto it ruins BOTH — neither
            # parses, while the tool still reports success.
            $stream = [System.IO.File]::Open($Path, 'OpenOrCreate', 'ReadWrite', 'Read')
            try {
                $prefix = ''
                if ($stream.Length -gt 0) {
                    $stream.Position = $stream.Length - 1
                    if ($stream.ReadByte() -ne 10) { $prefix = "`n" }
                }
                $stream.Position = $stream.Length
                $bytes = [System.Text.Encoding]::UTF8.GetBytes($prefix + $Line + "`n")
                $stream.Write($bytes, 0, $bytes.Length)
            } finally {
                $stream.Dispose()
            }
            return
        } catch {
            # Keep the real reason: after ten tries, "board is busy" might not be the truth — out
            # of disk space, permissions, a removable drive that dropped — each needs its own fix.
            $reason = Get-FailureReason -Failure $_
            Start-Sleep -Milliseconds 50
        }
    }
    throw "could not append to the board ($Path). Last reason: $reason"
}

function Read-BoardContent {
    param([string]$Path)
    # A board read that CAN REPORT FAILURE. "We couldn't read it" and "the board is empty" are
    # opposite things that look identical: an empty list. Compaction depends on this difference —
    # mistaking a busy file for an empty board would replace it with an empty file and erase every
    # open finding.
    # It's not only neighbouring sessions that hold the board for a fraction of a second — antivirus,
    # the indexing service, and backup software do too, and in that fraction of a second the file
    # size specifically does NOT change.
    # ‼️ We learn "there's no board" FROM A FAILED OPEN, not a separate existence check. An
    # existence check answers "no" both where it's genuinely missing and where it's merely
    # "not visible": a nonexistent drive, a dropped network share, a folder with access closed off.
    # An empty board and an invisible board are opposite things that looked identical; at
    # release time that meant "the inbox is empty, go ahead and release" in a case where the inbox
    # actually hadn't been read at all.
    $reason = ''
    for ($try = 1; $try -le 5; $try++) {
        try {
            # Share the file for read and write: a neighbour might be appending their own line right now.
            $stream = [System.IO.File]::Open($Path, 'Open', 'Read', 'ReadWrite')
            try {
                $length = $stream.Length
                $reader = [System.IO.StreamReader]::new($stream, [System.Text.Encoding]::UTF8)
                $lines = @(($reader.ReadToEnd() -split "`r?`n") | Where-Object { $_.Trim() })
                return [pscustomobject]@{
                    Ok = $true; Missing = $false; Lines = $lines; Length = $length; Reason = ''
                }
            } finally {
                $stream.Dispose()
            }
        } catch {
            if (Test-MissingPathFailure -Failure $_) {
                return [pscustomobject]@{
                    Ok = $true; Missing = $true; Lines = @(); Length = 0; Reason = ''
                }
            }
            # Keep the real reason: "busy" and "no permission" need different fixes.
            $reason = Get-FailureReason -Failure $_
            Start-Sleep -Milliseconds 30
        }
    }
    return [pscustomobject]@{ Ok = $false; Missing = $false; Lines = @(); Length = -1; Reason = $reason }
}

function Read-BoardLines {
    param([string]$Path)
    # The forgiving version, for callers who care more about not choking than about the truth: the
    # delivery hook, when the board is busy, has to stay quiet rather than get in the way. Everyone
    # else should use Read-BoardContent.
    return @((Read-BoardContent -Path $Path).Lines)
}

function Get-BoardEntries {
    param([string[]]$Lines)
    # A pair of "raw line + parsed record". Compaction needs the raw line: it rewrites the board as
    # the TEXT of the surviving lines, not reassembled records — reserializing would quietly change
    # how fields look (the same time of day would come back written differently), and the board
    # would drift from itself.
    $entries = [System.Collections.Generic.List[object]]::new()
    foreach ($line in $Lines) {
        $record = $null
        try { $record = $line | ConvertFrom-Json } catch { continue }
        if (-not $record.id) { continue }
        $entries.Add([pscustomobject]@{ Line = $line; Record = $record })
    }
    return @($entries)
}

function Get-BoardClosings {
    param($Entries)
    # Closing comes in two kinds, and they must not be confused.
    #
    # An addressed finding closes GLOBALLY: the one single recipient acted on it — the matter is
    # settled. A broadcast (`-To *`) is addressed to many, and ITS closing is PERSONAL: the line
    # carries the key of the stream that closed it and silences the entry only for that stream. A
    # global close of such a finding would hide it from everyone at once: whoever acted on it first
    # would take it away from the rest, and a stream that never moved or restarted since it was
    # posted would never see it at all.
    #
    # A close is a separate line further down the file, so we collect everything first, then filter.
    $global = [System.Collections.Generic.HashSet[string]]::new()
    $by = @{}
    foreach ($entry in $Entries) {
        if (-not $entry.Record.done) { continue }
        $id = [string]$entry.Record.id
        $who = Get-StreamKey -Raw ([string]$entry.Record.by)
        if (-not $who) { [void]$global.Add($id); continue }
        if (-not $by.ContainsKey($id)) { $by[$id] = [System.Collections.Generic.List[string]]::new() }
        if ($who -notin $by[$id]) { $by[$id].Add($who) }
    }
    return [pscustomobject]@{ Global = $global; By = $by }
}

function Get-BroadcastLifetimeDays {
    # The shelf life of an "everyone" entry. A wave lives for weeks: a finding nobody acted on in
    # two weeks is as stale as the wave itself. Every session in the project pays for it in context
    # meanwhile — including trees set up later that have nothing to do with that wave. This is a
    # fallback for when the global close was forgotten: an addressed entry always has a way out
    # (its close is global), a broadcast one doesn't.
    return 14
}

function Get-BroadcastAgeState {
    param($Record)
    # Age of an "everyone" entry: `live` — still current, `stale` — expired, `broken` — the date
    # can't be parsed.
    #
    # The shelf life applies to "everyone" entries and to "acknowledged" notices: an ordinary
    # addressed finding closes globally, and silently suppressing it would be wrong — it just
    # hasn't been acted on yet. A notice, though, self-closes at display time, and it needs a
    # shelf life for when the author never comes back to their session: otherwise it would sit on
    # the board forever.
    # Both broadcast addresses count, not just the single asterisk: an entry to "the whole
    # project's sessions" has an even wider hole — it reaches EVERY new worktree, including ones
    # set up for other waves, and without a shelf life it would live forever.
    if ((Get-StreamKey -Raw ([string]$Record.to)) -notin @('*', '**') -and [string]$Record.kind -ne 'ack') {
        return 'live'
    }
    $raw = $Record.at
    if ($raw -is [datetime]) {
        return $(if ($raw -lt (Get-Date).AddDays(-(Get-BroadcastLifetimeDays))) { 'stale' } else { 'live' })
    }
    $text = [string]$raw
    $when = [datetime]::MinValue
    # The date can't be parsed (the line was hand-edited, another version wrote it, the field is
    # empty or numeric) — we treat the entry as expired, not as living forever. The previous, softer
    # behaviour reopened, in a narrow case, exactly the hole the shelf life was built to close: such
    # an entry got delivered to every new tree and survived compaction. Erring safe: a finding with
    # a broken date isn't fit to be acted on anyway, and the display will call it out separately —
    # it won't just quietly vanish.
    if (-not $text -or -not [datetime]::TryParse($text, [cultureinfo]::InvariantCulture,
            [System.Globalization.DateTimeStyles]::None, [ref]$when)) {
        return 'broken'
    }
    return $(if ($when -lt (Get-Date).AddDays(-(Get-BroadcastLifetimeDays))) { 'stale' } else { 'live' })
}

function Get-BoardStates {
    param($Entries, [string[]]$Viewer)
    # Sorts entries into states: open, closed for this viewer, expired, with a broken date. Display
    # has to tell them apart — otherwise it's unclear why an entry sits in the file yet shows up
    # nowhere, and a human goes off to compact the board or file a duplicate finding.
    $closings = Get-BoardClosings -Entries $Entries
    $mine = @($Viewer | Where-Object { $_ })
    $open = [System.Collections.Generic.List[object]]::new()
    $closedForViewer = [System.Collections.Generic.List[object]]::new()
    $stale = [System.Collections.Generic.List[object]]::new()
    $broken = [System.Collections.Generic.List[object]]::new()
    foreach ($entry in $Entries) {
        $record = $entry.Record
        if ($record.done -or -not $record.title) { continue }
        $id = [string]$record.id
        # A global close removes the entry for everyone — both an addressed one and one closed with
        # the -ForAll key.
        if ($closings.Global.Contains($id)) { continue }
        # No switch on purpose: its `continue` moves to the switch's next condition, not to the
        # loop's next entry, and an entry would land in two states at once.
        $age = Get-BroadcastAgeState -Record $record
        if ($age -eq 'stale') { $stale.Add($entry); continue }
        if ($age -eq 'broken') { $broken.Add($entry); continue }
        $seen = $closings.By[$id]
        if ($mine.Count -gt 0 -and $seen -and @($seen | Where-Object { $_ -in $mine }).Count -gt 0) {
            $closedForViewer.Add($entry)
            continue
        }
        $open.Add($entry)
    }
    return [pscustomobject]@{
        Open            = @($open)
        ClosedForViewer = @($closedForViewer)
        Stale           = @($stale)
        Broken          = @($broken)
        Closings        = $closings
    }
}

function Select-OpenEntries {
    param($Entries, [string[]]$Viewer)
    # Without `-Viewer` — everything open for anyone at all (showing the whole board, compaction).
    # With it — what's open FOR THIS SPECIFIC STREAM: its own personal closes are no longer visible to it.
    return @((Get-BoardStates -Entries $Entries -Viewer $Viewer).Open)
}

function Select-KeepEntries {
    param($Entries)
    # What survives compaction: entries open for anyone at all, plus the NAMED closes of those
    # entries (without them, a stream that already acted on an "everyone" finding would get it
    # again). Everything else — entries closed by a global line, expired ones, their closes, and
    # unreadable scraps — is dropped.
    $liveIds = [System.Collections.Generic.HashSet[string]]::new()
    foreach ($entry in (Get-BoardStates -Entries $Entries).Open) {
        [void]$liveIds.Add([string]$entry.Record.id)
    }
    return @($Entries | Where-Object {
            $id = [string]$_.Record.id
            if ($_.Record.done) { $_.Record.by -and $liveIds.Contains($id) } else { $liveIds.Contains($id) }
        })
}

function Get-OpenRecords {
    param([string]$Path, [string[]]$Viewer)
    $entries = Get-BoardEntries -Lines (Read-BoardLines -Path $Path)
    return @(Select-OpenEntries -Entries $entries -Viewer $Viewer | ForEach-Object { $_.Record })
}

function Compress-Board {
    param([string]$Path)
    # Compaction: only open entries stay on the board. A closed entry otherwise sits there as a
    # line forever, and the whole board gets parsed on every single move of every session.
    #
    # This is a dangerous operation — it REWRITES the whole board — so every step second-guesses
    # itself: couldn't read it — leave it alone; read a non-empty file and parsed not a single
    # record — leave it alone. A mistake here costs every open finding at once, while looking like a
    # cheerful success report.
    if (-not (Test-Path $Path)) { return [pscustomobject]@{ Before = 0; After = 0; Unreadable = 0 } }
    $reason = 'reason unknown'
    for ($try = 1; $try -le 10; $try++) {
        $content = Read-BoardContent -Path $Path
        if (-not $content.Ok) {
            throw "couldn't read the board, won't compact it blind ($Path). Last reason: $($content.Reason)"
        }
        $entries = Get-BoardEntries -Lines $content.Lines
        if ($content.Length -gt 0 -and $entries.Count -eq 0) {
            throw "the board has $($content.Length) bytes but not a single record parsed out of it ($Path) — compaction would have wiped its contents; sort the file out by hand"
        }
        # One selection for both compaction and display: otherwise display would promise to remove
        # something other than what actually gets removed.
        $keep = @(Select-KeepEntries -Entries $entries | ForEach-Object { $_.Line })
        # Compaction silently drops unreadable lines — and that's a scrap of somebody's finding. We
        # count them and name them in the report: something erased silently is indistinguishable
        # from something that was never there.
        $unreadable = $content.Lines.Count - $entries.Count
        # A temp file next to the board: replacing it within the same volume is one atomic action,
        # and no half-written file is left in the board's place no matter how the work ends.
        $temp = "$Path.compact-$PID-$(Get-Random).tmp"
        $text = if ($keep.Count -gt 0) { ($keep -join "`n") + "`n" } else { '' }
        [System.IO.File]::WriteAllText($temp, $text, [System.Text.UTF8Encoding]::new($false))
        try {
            # Compare the size against what we read: a neighbour might have appended a line while we
            # were rewriting — then start over, or their line would be lost.
            if ((Get-Item $Path).Length -ne $content.Length) { throw 'the board was appended to while we were rewriting it' }
            [System.IO.File]::Move($temp, $Path, $true)
            return [pscustomobject]@{ Before = $content.Lines.Count; After = $keep.Count; Unreadable = $unreadable }
        } catch {
            # Same craftsmanship for the reason as everywhere else: plain terms for a human, a
            # foreign message flagged as such.
            $reason = Get-FailureReason -Failure $_
            Remove-Item $temp -Force -ErrorAction SilentlyContinue
            Start-Sleep -Milliseconds 50
        }
    }
    throw "couldn't compact the board ($Path). Last reason: $reason"
}

function Get-AliveBeaconPath {
    param([string]$TreePath)
    # The beacon of a live session. The delivery hook updates it in ITS OWN worktree on every move,
    # and everyone else reads it from here. The address is declared exactly once: let the writer and
    # the reader drift apart and live sessions would become invisible, which would look like "every
    # stream is closed."
    return (Join-Path $TreePath '.claude/.cache/wave-board-alive.txt')
}

function Test-AliveBeacon {
    param([string]$TreePath)
    # The threshold is deliberately generous: the beacon only updates on a USER move, and a session
    # can go quiet for hours while genuinely working — a long subagent run, waiting on a build, an
    # overnight pause in the conversation. Erring toward "alive" is safe: the finding lands on the
    # board and waits for the session. Erring the other way sends the finding into the "Wave
    # loose ends" pile past a neighbour who's actually alive — that is, past the whole mechanism.
    #
    # ‼️ We take the SHARED threshold, not our own number alongside it. The comment on the shared
    # threshold flatly promises it is one and the same for the tree beacon and for the claim's
    # checked-in mark; while the number sat here as a second copy, editing either of them silently
    # gave two answers to one question — the same tree would count as alive in the display and
    # abandoned in the hint.
    $aliveHours = Get-AliveHours
    $beacon = Get-AliveBeaconPath -TreePath $TreePath
    try {
        if (-not (Test-Path $beacon)) { return $false }
        return ((Get-Date) - (Get-Item $beacon).LastWriteTime).TotalHours -lt $aliveHours
    } catch {
        return $false
    }
}

function Get-Worktrees {
    # Repository worktrees: path, branch, and a LIVE-session flag (a fresh beacon).
    #
    # Liveness isn't the same as the tree existing: a closed session leaves its tree behind, and a
    # finding has nowhere to go from there. But a missing beacon doesn't mean "closed" either — the
    # session might have started before the hook existed. Hence three states — "alive" (fresh
    # beacon), "unknown" (tree exists, no beacon) and "closed" (no tree at all) — and they need to
    # be reported honestly.
    #
    # A worktree lock as a liveness signal was rejected: the environment sets and clears it
    # irregularly — on 2026-08-24 none of the project's 23 trees had one, including the tree of the
    # session that was actively working at that moment. See the decision registry
    # (platform-and-build.md) for the write-up.
    # We ask git ONCE per run. Many things need the list (stream names, address checks, hints); it
    # doesn't change within one short run, and without caching it would rack up a dozen git calls
    # per session move.
    if ($null -ne $script:WaveBoardWorktrees) { return $script:WaveBoardWorktrees }
    $lines = @()
    try {
        $lines = @(& git worktree list --porcelain 2>$null)
        if ($LASTEXITCODE -ne 0) { $script:WaveBoardWorktrees = @(); return @() }
    } catch {
        $script:WaveBoardWorktrees = @()
        return @()
    }
    $trees = [System.Collections.Generic.List[hashtable]]::new()
    $current = $null
    foreach ($line in $lines) {
        if ($line -like 'worktree *') {
            $current = @{
                path   = ($line.Substring(9) -replace '\\', '/').TrimEnd('/')
                branch = ''
                live   = $false
            }
            $trees.Add($current)
            continue
        }
        if (-not $current) { continue }
        if ($line -like 'branch *') { $current.branch = $line.Substring(7) -replace '^refs/heads/', '' }
    }
    foreach ($tree in $trees) { $tree.live = Test-AliveBeacon -TreePath $tree.path }
    $script:WaveBoardWorktrees = @($trees | ForEach-Object { [pscustomobject]$_ })
    return $script:WaveBoardWorktrees
}

function Get-KnownStreamKeys {
    param([switch]$AliveOnly)
    # Keys of the trees that exist — a finding's address gets checked against them. We take both
    # forms of the name (branch and folder): a session knows itself by either. `-AliveOnly` keeps
    # only the ones whose session checked in recently — good for a hint, but NOT for checking an
    # address: posting a finding in advance, for a session that gets picked up in an hour, is
    # perfectly normal.
    $keys = [System.Collections.Generic.List[string]]::new()
    foreach ($tree in (Get-Worktrees)) {
        if ($AliveOnly -and -not $tree.live) { continue }
        if ($tree.branch) { $keys.Add((Get-StreamKey -Raw $tree.branch)) }
        $keys.Add((Get-StreamKey -Raw $tree.path))
    }
    return @($keys | Where-Object { $_ } | Select-Object -Unique)
}

function Select-ForStream {
    param($Records, [string[]]$Keys, $Claim)
    # What on the board is addressed to this session. Four kinds of address, and they must not be
    # confused:
    #   `**`             — every session in the project except the poster;
    #   `*`               — every session of ITS OWN wave (when the wave is known to both sides),
    #                        except the poster: otherwise the entry would reach two dozen trees,
    #                        half of them set up for other waves and paying for it in context for
    #                        nothing;
    #   `wave/stream`     — by claim: this is the main form of address, because that's how the
    #                        stream is named in the plan;
    #   a branch or folder name — the fallback for streams that never made a claim.
    $mine = @($Keys)
    $myWave = if ($Claim) { Get-WaveKey -Raw ([string]$Claim.wave) } else { '' }
    $myStream = if ($Claim) { Get-StreamNumberKey -Raw ([string]$Claim.stream) } else { '' }
    return @($Records | Where-Object {
            $raw = [string]$_.to
            $to = Get-StreamKey -Raw $raw
            $fromMe = (Get-StreamKey -Raw ([string]$_.from)) -in $mine
            $address = Get-StreamAddress -Raw $raw
            if ($to -eq '**') {
                -not $fromMe
            } elseif ($to -eq '*') {
                $recordWave = Get-WaveKey -Raw ([string]$_.wave)
                # Neither side names the wave — behave as before and deliver it: not delivering is
                # worse than delivering something extra.
                (-not $fromMe) -and (-not $recordWave -or -not $myWave -or $recordWave -eq $myWave)
            } elseif ($address) {
                [bool]$myWave -and $address.Wave -eq $myWave -and $address.Stream -eq $myStream
            } else {
                $to -in $mine
            }
        })
}

function Test-TaskInList {
    param([string]$Tasks, [string]$Task)
    # Does a task fall within a stream's task list. The plan writes them however comes naturally:
    # "10-13", "10, 11, 12", "6, 7 and 9", "1b". Answers the question "who owns this task", for
    # when a session is tempted to pick up a neighbouring task and its owner, away from the screen,
    # has no idea it was planned for someone else.
    if (-not $Tasks -or -not $Task) { return $false }
    $wanted = Get-StreamNumberKey -Raw $Task
    if (-not $wanted) { return $false }
    foreach ($chunk in ($Tasks -split '[^\p{L}\p{Nd}\-–]+')) {
        $piece = $chunk.Trim()
        if (-not $piece) { continue }
        $range = [regex]::Match($piece, '^(\d+)\s*[-–]\s*(\d+)$')
        if ($range.Success -and $wanted -match '^\d+$') {
            $from = [int]$range.Groups[1].Value
            $till = [int]$range.Groups[2].Value
            if ([int]$wanted -ge [math]::Min($from, $till) -and [int]$wanted -le [math]::Max($from, $till)) {
                return $true
            }
            continue
        }
        if ((Get-StreamNumberKey -Raw $piece) -eq $wanted) { return $true }
    }
    return $false
}

function Format-BoardRecord {
    param($Record)
    $tail = if ($Record.where) { " — $($Record.where)" } else { '' }
    return "  • `"$($Record.title)`"$tail [id $($Record.id)]"
}

# ─────────────────────────────────────────────────────────────────────────────────────────────
# Stream claim registry: who is running a stream right now.
#
# The board answers "what was handed over"; the registry answers "to whom, and are they alive."
# Without a registry, a finding's address is inferred from a branch or folder name, and names lie:
# in wave 6's plan two streams were assigned the same branch, while the sessions worked on
# different ones, and one session had reused a folder for a different task in the meantime. Such an
# address gets delivered silently, and to the wrong place.
#
# The design is deliberately different from the board's: one file per worktree, written ONLY by its
# own session. One writer per file means no retries, no need to parse the whole log for a single
# field. The board stays a multi-writer log; the registry is a set of small files next to it.
#
# ‼️ A lock is still needed, though — not for the claim file, but for CHOOSING A STREAM NUMBER: the
# number is chosen from a snapshot of the whole registry, and sessions that announce at the same
# moment read the same snapshot. `Enter-RegistryLock` guards this — see the write-up right there.
# ─────────────────────────────────────────────────────────────────────────────────────────────

function Get-AliveHours {
    # The freshness threshold for a checked-in mark — shared between the tree beacon and the stream
    # claim: let them drift apart and the same tree would count as alive in one place and silent in
    # another.
    return 12
}

function Get-SilentDaysBeforeStuck {
    # How long a stream stays silent before a finding addressed to it lands in the "stuck" summary.
    # A full day means not "the session closed" but "time for human eyes": an overnight pause in the
    # conversation doesn't count as this yet, an abandoned stream does.
    return 1
}

function Get-RegistryDir {
    param([string]$BoardOverride)
    # Right next to the board, in the same shared directory: the same three properties (visible to
    # every tree, outside branches, survives a tree being deleted). Tests supply their own board —
    # the registry follows it automatically.
    #
    # ‼️ We strip the file name with plain string ops, not by parsing the path through the shell:
    # shell path parsing asks about the drive and dies outright on a missing one. The tool used to
    # crash right here, on the very first line, leaking a raw English system message before it ever
    # got the chance to give an honest error about the claims directory.
    $board = Get-BoardPath -Override $BoardOverride
    $parent = [System.IO.Path]::GetDirectoryName($board)
    if (-not $parent) { $parent = '.' }
    return [System.IO.Path]::Combine($parent, 'streams')
}

function Get-RepoMarkerState {
    param([string]$StartDir)
    # Is there a repository here AT ALL — a question for the disk, not for git. We need it because
    # git stays silent in exactly the same way in two opposite cases: there is no repository here at
    # all (then there is no tree either, and the current folder IS the session's identity — nothing
    # can drift) and git is out of sorts over a live repository (then falling back to the current
    # folder CHANGES the session's identity). Different decisions follow from those two answers, so
    # we tell them apart.
    #
    # ‼️ There are THREE outcomes, not two: `found` — the marker was found; `none` — it definitely
    # isn't here; `unknown` — we couldn't find out. The third used to be passed off as the second:
    # path parsing on an unreachable path (a dropped drive, a vanished network share) died, the
    # catch quietly answered "no repository", and the caller read that as permission to work off the
    # current folder — that is, the session's identity changed silently in the very place strict
    # mode forbids it. "Not visible" and "not there" must never be conflated anywhere in this
    # toolkit: every refusal out loud rests on that difference.
    #
    # We ask the system the same way everything else in the toolkit does (`Get-PathState`): that
    # tells "this doesn't exist" apart from "couldn't check", and a shell existence check doesn't.
    # The path is cut with plain string ops: shell path parsing on a nonexistent drive dies by
    # itself.
    #
    # In a worktree `.git` is a file, not a folder, so we don't check the kind.
    if (-not $StartDir) { $StartDir = $PWD.Path }
    try {
        $dir = $StartDir
        while ($dir) {
            $state = Get-PathState -Path ([System.IO.Path]::Combine($dir, '.git'))
            if ($state.Kind -eq 'container' -or $state.Kind -eq 'leaf') {
                return [pscustomobject]@{ Kind = 'found'; Reason = '' }
            }
            if ($state.Kind -eq 'unknown') {
                return [pscustomobject]@{ Kind = 'unknown'; Reason = $state.Reason }
            }
            $parent = [System.IO.Path]::GetDirectoryName($dir)
            if (-not $parent -or $parent -eq $dir) { break }
            $dir = $parent
        }
    } catch {
        return [pscustomobject]@{ Kind = 'unknown'; Reason = (Get-FailureReason -Failure $_) }
    }
    # We climbed all the way to the top and found no marker. That is a "no" only where the path is
    # REACHABLE: on a dead drive and on a vanished share every step up answers with the same
    # "nothing here", and quietly concluding "there was never a repository here" would be an
    # invention.
    if (-not (Test-PathReachable -Path ([System.IO.Path]::Combine($StartDir, '.git')))) {
        return [pscustomobject]@{
            Kind   = 'unknown'
            Reason = "the path is unreachable altogether ($StartDir): there isn't a single existing folder above it"
        }
    }
    return [pscustomobject]@{ Kind = 'none'; Reason = '' }
}

# The worktree root, asked for ONCE per run. Three variables instead of one: a failure must not be
# remembered as a success, or a strict reader would get the current folder quietly substituted in —
# the very thing this whole change was made against.
$script:WaveBoardTreeRootAsked = $false
$script:WaveBoardTreeRoot = ''
$script:WaveBoardTreeRootReason = ''

function Get-TreeRoot {
    param([switch]$Strict)
    # ‼️ Who this session is. EVERYTHING that identifies it follows from here: the claim file's name,
    # the liveness beacon, the stream keys, and the "is this my claim" check. So the answer must be
    # one and the same no matter which folder of the tree the session was launched from. Before,
    # each of those places took the current folder — and a session that started in a subfolder of
    # its own tree announced under one key and released under another: release couldn't find its own
    # claim and answered "nothing to release" WITH A SUCCESS CODE. The session closed, while
    # neighbours went on addressing findings to a stream they believed was alive.
    #
    # We ask git once per run, same as for the worktree list: the answer doesn't change within a
    # run, and many callers need it — the delivery hook runs on every user move.
    #
    # `-Strict` is for whoever has a stream's FATE riding on the key (announcing and releasing):
    # there a git failure is said out loud. For tolerant readers (the delivery hook, display) the
    # fallback to the current folder is harmless: there a miss costs one invisible line, while a
    # change of identity costs the stream.
    if (-not $script:WaveBoardTreeRootAsked) {
        $script:WaveBoardTreeRootAsked = $true
        try {
            $known = Get-GitAnswers
            $top = @(if ($known) { $known.TopLevel } else { & git rev-parse --show-toplevel 2>$null })
            if (($known -or $LASTEXITCODE -eq 0) -and $top.Count -gt 0 -and $top[0]) {
                $script:WaveBoardTreeRoot = ("$($top[0])".Trim() -replace '\\', '/').TrimEnd('/')
            } else {
                $script:WaveBoardTreeRootReason = "git did not name the worktree root (exit code $LASTEXITCODE)"
            }
        } catch {
            $script:WaveBoardTreeRootReason = Get-FailureReason -Failure $_
        }
    }
    if ($script:WaveBoardTreeRoot) { return $script:WaveBoardTreeRoot }
    $here = ($PWD.Path -replace '\\', '/').TrimEnd('/')
    # ‼️ There is no repository here at all — so there is no tree either, and the current folder is
    # this session's only identity: announcing and releasing have nothing to drift between. Refusing
    # here would be wrong for the strict reader and the tolerant one alike — otherwise the toolkit
    # would stop working everywhere the board is supplied explicitly and an ordinary folder stands
    # where a repository would be.
    #
    # ‼️ But "couldn't find out" is a refusal for the strict reader, on a par with "there is a
    # repository". Otherwise we'd get the worst of it: on an unreachable path a session would
    # silently change its own identity, and the blow would land in the most expensive place —
    # release would stop finding its own claim and exit with SUCCESS. For tolerant readers (the
    # delivery hook, display) the fallback is harmless: there a miss costs one invisible line.
    if ($Strict) {
        $marker = Get-RepoMarkerState
        if ($marker.Kind -eq 'found') {
            throw "couldn't work out the worktree root: $($script:WaveBoardTreeRootReason). There IS a repository here, which means the session would identify itself by the current folder ($here) — and under that key neither release nor the neighbours will find its claim, and the stream is quietly lost. Try again once git answers."
        }
        if ($marker.Kind -eq 'unknown') {
            throw "couldn't work out the worktree root: $($script:WaveBoardTreeRootReason). Whether there is a repository here couldn't be found out either ($($marker.Reason)) — and not seeing something is not the same as it not being there: taking one for the other, the session would silently identify itself by the current folder ($here), and neither release nor the neighbours would find its claim. Try again once the path reads again."
        }
    }
    return $here
}

function Get-FolderKey {
    param([string]$Path)
    # ‼️ A worktree folder in ONE form, and this normalization is ONE for the whole toolkit: forward
    # slashes, no trailing one, no difference in letter case. Five places compare the folder recorded
    # in a claim against a session's key — rivals for a number, inheriting former branch names, the
    # second route to one's own claim, the "that's you" mark, and filtering out one's own claim when
    # handing out names — and each of them wrote the normalization by hand. While the normalizations
    # matched letter for letter this held; but the key's source changed from the shell to git, and
    # five identical-looking expressions are five places where they can drift. Let them drift by so
    # much as the case of the drive letter and a session would count its own claim as a rival and
    # lose its memory of former branch names.
    #
    # ‼️ This key is for COMPARISON only. The claim records the worktree folder as it is — a
    # lowercased path must never be shown to a human, who hunts for it with their eyes in a list.
    #
    # We fold the case explicitly instead of trusting the shell to compare strings case-insensitively
    # on its own: the same key is used by ordering (which compares strings BYTE BY BYTE) and by sets,
    # and the shell's convention doesn't hold there. Paths in this toolkit are Windows ones, where
    # case means nothing; on systems where it does, two twin folders differing only in case would
    # count as one — a deliberate price for a session recognizing itself in its own claim.
    return (([string]$Path) -replace '\\', '/').TrimEnd('/').ToLowerInvariant()
}

# The current worktree's root as a folder key, normalized once per run.
$script:WaveBoardTreeRootKey = ''

function Get-TreeRootKey {
    # EVERY claim of the registry is compared against the root ("is it ours"), and normalizing it once
    # per claim is paying for nothing. We remember only a root that git named: while it keeps silent,
    # `Get-TreeRoot` answers with the current folder, and that one may be changed in the course of a run.
    if ($script:WaveBoardTreeRootKey) { return $script:WaveBoardTreeRootKey }
    $key = Get-FolderKey -Path (Get-TreeRoot)
    if ($script:WaveBoardTreeRoot) { $script:WaveBoardTreeRootKey = $key }
    return $key
}

function Get-RepositoryPlace {
    param([string]$Path)
    # Where a folder sits, in one git start: `Key` — the shared git directory of its repository, as a
    # comparison key, one and the same for the main folder and for every worktree of that repository;
    # `Prefix` — the folder's path inside its own tree (`docs/plans/`, empty at the tree's root).
    # The key is empty when the folder does not exist, lies in no repository, or git does not answer
    # — every caller reads empty as "not ours".
    #
    # The directory is asked for in its canonical form (`--path-format=absolute`, symlinks resolved):
    # a worktree names it by its real path, and the main folder reached through a symlinked folder
    # would otherwise name the same directory differently — and its own worktrees would count as
    # someone else's. Git older than 2.31 does not know the switch and prints it back as a line of its
    # own, so the directory is the LAST line and the prefix, asked first, the first; there git names
    # the directory relative to the folder it was asked from (`.git`, `../../.git`), and a relative
    # answer is completed from that folder.
    $none = [pscustomobject]@{ Key = ''; Prefix = '' }
    if (-not $Path) { return $none }
    try {
        if (-not (Test-Path -LiteralPath $Path -PathType Container)) { return $none }
        $known = Get-GitAnswers -Path $Path
        $answer = @(if ($known) {
                $known.Prefix
                $known.AbsoluteCommonDir
            } else {
                & git -C $Path rev-parse --show-prefix --path-format=absolute --git-common-dir 2>$null
            })
        if ((-not $known -and $LASTEXITCODE -ne 0) -or $answer.Count -eq 0) { return $none }
        $dir = "$($answer[-1])".Trim()
        if (-not $dir) { return $none }
        if (-not [System.IO.Path]::IsPathRooted($dir)) { $dir = Join-Path $Path $dir }
        return [pscustomobject]@{
            Key    = Get-FolderKey -Path ([System.IO.Path]::GetFullPath($dir))
            Prefix = $(if ($answer.Count -ge 2) { "$($answer[0])" -replace '\\', '/' } else { '' })
        }
    } catch {
        return $none
    }
}

function Get-SharedGitDirKey {
    param([string]$Path)
    # The shared git directory of a folder's repository, as a comparison key (`Get-RepositoryPlace`).
    return (Get-RepositoryPlace -Path $Path).Key
}

function Test-MainWorktree {
    param([string]$Path)
    # Is this folder part of the repository's MAIN folder — the tree `git init` or `git clone` made,
    # its root or any folder below it — rather than of a linked worktree? The commit guard steps
    # aside there: the main folder is not a stream.
    #
    # ‼️ Answered "yes" only when git says so POSITIVELY: in the main folder the tree's own git
    # directory IS the shared one (`--git-dir` and `--git-common-dir` name one directory), while a
    # linked worktree's own is `<shared>/worktrees/<name>`. That holds for a main folder whose `.git`
    # is a file as well (its git directory moved out, a submodule), where "is `.git` a directory"
    # would say no. Everything short of that answer — no repository here, git not answering, an
    # answer that does not read — is "not shown to be the main folder" ($false), never a guess in
    # its favour: the caller then treats the folder exactly as it did before. "Not provably a
    # linked worktree" (`Test-LinkedWorktree` turned around) would be that guess: a worktree whose
    # `.git` file did not read for a moment would count as the main folder.
    #
    # ‼️ A folder belongs to the tree git finds for it, not to the folder its path runs through. The
    # kit's worktrees live INSIDE the main folder (`.claude/worktrees/<name>`): judged by path, each
    # of them would count as a subfolder of the main folder. Git answers from the folder itself, so a
    # worktree nested in the main folder, and any folder below it, stays a worktree.
    #
    # At most one git start, and the answer is read the way `Get-RepositoryPlace` reads its own: git
    # older than 2.31 does not know `--path-format` and prints it back as a line of its own, so the two
    # directories are the LAST two lines; there git may name them relative to the folder asked, and a
    # relative answer is completed from that folder.
    if (-not $Path) { return $false }
    try {
        if (-not (Test-Path -LiteralPath $Path -PathType Container)) { return $false }
        $known = Get-GitAnswers -Path $Path
        $answer = @(if ($known) {
                $known.AbsoluteGitDir
                $known.AbsoluteCommonDir
            } else {
                & git -C $Path rev-parse --path-format=absolute --git-dir --git-common-dir 2>$null
            })
        if ((-not $known -and $LASTEXITCODE -ne 0) -or $answer.Count -lt 2) { return $false }
        $own = "$($answer[-2])".Trim()
        $shared = "$($answer[-1])".Trim()
        if (-not $own -or -not $shared) { return $false }
        if (-not [System.IO.Path]::IsPathRooted($own)) { $own = Join-Path $Path $own }
        if (-not [System.IO.Path]::IsPathRooted($shared)) { $shared = Join-Path $Path $shared }
        $ownKey = Get-FolderKey -Path ([System.IO.Path]::GetFullPath($own))
        $sharedKey = Get-FolderKey -Path ([System.IO.Path]::GetFullPath($shared))
        return ($ownKey -eq $sharedKey)
    } catch {
        return $false
    }
}

function Test-ServedFolder {
    param([string]$Path)
    # Does this folder belong to the project this copy of the kit serves? Asked by every hook before
    # it reads or writes anything.
    #
    # Why. The hook command finds the kit from any folder the tab stands in: the copy of the tree the
    # tab stands in, otherwise the copy of the project the session started in. So a hook now RUNS
    # where it used to fail to start — the tab stepped into an unrelated repository or a plain folder.
    # There everything it does would be done to someone else: read that repository's board, refuse
    # its commits, leave a state folder in it. Outside its project a hook does nothing at all.
    #
    # Ours is one of two repositories, compared by the shared git directory so that every worktree of
    # the project counts:
    #   • the repository holding this copy — the kit installed inside the project; a tab at the root
    #     of a tree with its own copy runs that copy, as it always did;
    #   • the repository of the project the session started in (`CLAUDE_PROJECT_DIR`) — the kit
    #     installed outside the project, where the settings carry a full path to it.
    # Both, and not "the copy's repository when there is one": a copy installed outside the project
    # may still lie inside SOME repository — a personal skills folder kept under git, a clone of the
    # kit's own repository — and taking that one for ours would silence every hook in the very
    # project the kit was installed into.
    #
    # A folder outside any repository is never ours: there is no board and no registry to serve.
    $here = Get-SharedGitDirKey -Path $Path
    if (-not $here) { return $false }
    # `$PSScriptRoot` here is this library's own folder, inside the same copy as the hooks.
    #
    # Usually the kit lies in the same tree the tab stands in, and that is visible with no git start:
    # both folders have one nearest `.git`. ‼️ The disk may answer only "yes": a kit in another
    # worktree of the same repository is ours too, and `.git` there is its own. Letter case does not
    # count only on Windows — on other systems folders differing only in case may be two repositories.
    $marker = Get-GitMarkerFolder -Path $Path
    $letters = if ($IsWindows) { 'OrdinalIgnoreCase' } else { 'Ordinal' }
    if ($marker -and [string]::Equals($marker, (Get-GitMarkerFolder -Path $PSScriptRoot), $letters)) { return $true }
    if ($here -eq (Get-SharedGitDirKey -Path $PSScriptRoot)) { return $true }
    $project = [string]$env:CLAUDE_PROJECT_DIR
    if ($project -and $here -eq (Get-SharedGitDirKey -Path $project)) { return $true }
    return $false
}

function Get-PathKey {
    param([string]$TreePath)
    # The claim file's name. The readable part is the tree's folder name; the tail is a fingerprint
    # of the full path — two folders with the same name in different places on disk shouldn't
    # overwrite each other's claims.
    $normalized = Get-FolderKey -Path $TreePath
    $leaf = ($normalized.Split('/')[-1] -replace '[^\p{L}\p{Nd}]+', '-').Trim('-')
    if (-not $leaf) { $leaf = 'tree' }
    $sha = [System.Security.Cryptography.SHA1]::Create()
    try {
        $bytes = $sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($normalized))
    } finally {
        $sha.Dispose()
    }
    $tail = -join ($bytes[0..3] | ForEach-Object { $_.ToString('x2') })
    return "$leaf-$tail"
}

function Get-ClaimPath {
    param([string]$Dir, [string]$TreePath)
    # ‼️ Joined with plain string ops. Joining paths through the shell asks about the drive and dies
    # outright on a missing one — accepting a finding failed right here, leaking a raw English
    # system message instead of our own error (reproduced).
    return [System.IO.Path]::Combine($Dir, (Get-PathKey -TreePath $TreePath) + '.json')
}

function Get-WaveKey {
    param([string]$Raw)
    # The wave's key. A wave gets called "wave6", "6", and by the plan's file name — we fold them
    # to one form, otherwise a claim filed under one spelling won't be found by another.
    if (-not $Raw) { return '' }
    $text = $Raw.Trim().ToLowerInvariant()
    # The plan's file name: pull the wave marker out of it, if there is one.
    $matched = [regex]::Match($text, 'wave\s*(\d+)')
    if ($matched.Success) { return "wave$($matched.Groups[1].Value)" }
    if ($text -match '^\d+$') { return "wave$text" }
    return ($text -replace '[^\p{L}\p{Nd}]+', '-').Trim('-')
}

function Get-StreamNumberKey {
    param([string]$Raw)
    # The stream number's key. The plan writes it as "3", "S3", "s3", and "3b" — they're all about
    # the same thing.
    # The accepted prefixes are 's' (stream), 'p', '#' and '№' — a plan is written by a human, and
    # the same stream gets called "S3", "p3" or "#3" in different plans. Addresses are parsed here
    # and nowhere else, so this set is the whole contract.
    if (-not $Raw) { return '' }
    $text = $Raw.Trim().ToLowerInvariant() -replace '^[sp#№]\s*', ''
    return ($text -replace '[^\p{L}\p{Nd}]+', '')
}

# Wave names that are ACTUALLY declared in the claim registry. Address parsing needs this: a wave
# isn't only ever called "wave6" — where there are no waves at all, the claim itself supplies one,
# named after a date or a word. Whoever already read the registry (the tool, the delivery hook)
# hands over the list — parsing itself doesn't go read the registry: it's called once per board
# entry, and reading the folder on every call would be a cost for nothing. An empty list means
# parsing behaves as before, understanding a plan wave and a date wave only.
$script:WaveBoardKnownWaves = @()

function Set-KnownWaves {
    param([string[]]$Keys)
    $script:WaveBoardKnownWaves = @($Keys | Where-Object { $_ } | Select-Object -Unique)
}

function Get-KnownWaves {
    return @($script:WaveBoardKnownWaves)
}

function Set-KnownWavesFromRegistry {
    param([string]$Dir)
    # A convenience form for whoever already has the registry at hand. Stays silent on any failure:
    # an unparsed wave list is an address that won't parse, not a breakdown of the mechanism for
    # everyone else.
    try {
        Set-KnownWaves -Keys @((Get-RegistrySnapshot -Dir $Dir) | ForEach-Object { $_.WaveKey })
    } catch {
        Set-KnownWaves -Keys @()
    }
}

# The tolerant registry snapshot read in this run, and the directory it was read from.
$script:WaveBoardRegistrySnapshot = $null
$script:WaveBoardRegistrySnapshotDir = ''

function Get-RegistrySnapshot {
    param([string]$Dir)
    # The claims registry read TOLERANTLY and ONCE per run — for those who need it only for a listing.
    # The board listing asks for it to name the addressee's tab, while the start of the same run has
    # already read it for the wave names: a second read would cost the same fraction of a second on
    # every listing.
    #
    # ‼️ Not for deciding places: announcement, release and taking a finding read the registry strictly
    # and afresh — a snapshot could be stale by their own write.
    if ($null -ne $script:WaveBoardRegistrySnapshot -and $script:WaveBoardRegistrySnapshotDir -eq $Dir) {
        return @($script:WaveBoardRegistrySnapshot)
    }
    $claims = @()
    try { $claims = @(Get-Claims -Dir $Dir) } catch { $claims = @() }
    $script:WaveBoardRegistrySnapshot = $claims
    $script:WaveBoardRegistrySnapshotDir = $Dir
    return @($claims)
}

function Get-StreamAddress {
    param([string]$Raw)
    # Parses a "wave/stream" address: `wave6/3`, `6/3`, `wave6/S3`, `2026-08-24/2`, `sprint-alpha/1`.
    # Returns $null if it isn't one.
    #
    # It can't be confused with a branch name (`feat/wave6-compute-channel`), and this protection
    # rests on the RIGHT-HAND side: it must hold a stream number, not a word. No branch name fits
    # that, so the left side could be broadened without weakening the check.
    #
    # On the left, a wave gets called three ways, and all three must parse:
    #   `wave6`, `6`      — a wave from the plan;
    #   `2026-08-24`      — a wave substituted by date, for projects with no waves at all (there may
    #                       be no claims for it yet: a finding gets posted even for a stream that
    #                       opens tomorrow);
    #   any other name    — only if that wave is ACTUALLY declared in the registry (`Set-KnownWaves`).
    # Without this, a date-wave address wouldn't parse at all, and a finding just wouldn't reach the
    # neighbour.
    #
    # The wave name is matched WHOLE, not as a folded key: otherwise `wave6-compute/3` (a folder
    # name, not an address) would fold to wave `wave6` and get parsed as someone else's stream.
    #
    # The right-hand side takes the same optional prefix as Get-StreamNumberKey, plus a single
    # trailing letter for numbers like "3b" — plans do split one stream in two that way.
    if (-not $Raw) { return $null }
    $parts = @($Raw.Trim() -split '/')
    if ($parts.Count -ne 2) { return $null }
    $left = $parts[0].Trim()
    $right = $parts[1].Trim()
    if ($right -notmatch '^[sp#№]?\s*\d+[a-z]?$') { return $null }
    $wave = Get-WaveKey -Raw $left
    $isPlanWave = $left -match '^(wave\s*)?\d+$'
    $isDateWave = $left -match '^\d{4}-\d{2}-\d{2}$'
    $isKnownWave = $wave -and $wave -eq $left.ToLowerInvariant() -and $wave -in (Get-KnownWaves)
    if (-not ($isPlanWave -or $isDateWave -or $isKnownWave)) { return $null }
    return [pscustomobject]@{
        Wave   = $wave
        Stream = Get-StreamNumberKey -Raw $right
    }
}

function Get-DateWaveKey {
    # The name a wave gets substituted with by default: today's date. The `YYYY-MM-DD` form was
    # picked for three properties — it reads naturally, sorts like a date, and parses as an address
    # (`2026-08-24/2`).
    return (Get-Date).ToString('yyyy-MM-dd')
}

function Get-SeenTime {
    param($Claim)
    # A claim's checked-in timestamp. An unparsed one counts as the oldest possible: you can't use
    # it to decide what's more recent.
    $raw = $Claim.seen_at
    if ($raw -is [datetime]) { return $raw }
    $when = [datetime]::MinValue
    if ([datetime]::TryParse([string]$raw, [cultureinfo]::InvariantCulture,
            [System.Globalization.DateTimeStyles]::None, [ref]$when)) {
        return $when
    }
    return [datetime]::MinValue
}

function Get-AutoWaveKey {
    param($Claims)
    # Which wave a session that never named one should join: whichever one has work happening RIGHT
    # NOW. Otherwise every session would start its own date-named wave, and neighbours would never
    # see each other.
    #
    # ‼️ Only waves that were substituted THEMSELVES. A named wave (`wave6`) has its stream numbers
    # coming from the plan: joining it would mean taking someone else's number, and half the
    # findings would go to the wrong place.
    $live = @($Claims | Where-Object { $_.Record.wave_auto -and $_.State -eq 'live' })
    if ($live.Count -eq 0) { return '' }
    # There might be more than one thing going on nearby — take the one checked in most recently.
    $freshest = @($live | Sort-Object -Property @{ Expression = { Get-SeenTime -Claim $_.Record } } -Descending)[0]
    return $freshest.WaveKey
}

function Get-NextStreamNumber {
    param($Claims, [string]$WaveKey, [string]$TreePath)
    # The next free stream number within a wave. A number is always needed — it's how the stream is
    # named in an address — but where there's no plan, a human has nowhere to take it from: it was
    # never assigned there.
    $here = Get-FolderKey -Path $TreePath
    $inWave = @($Claims | Where-Object { $_.WaveKey -eq $WaveKey })
    # This session's own earlier OPEN claim on this wave isn't a "neighbour": re-announcing the same
    # session must stay the same stream, otherwise an address it already told its neighbours would
    # change on its own.
    #
    # ‼️ A released one of ours doesn't count. While it did, the folder HANDED its old number to the
    # next tenant all by itself, without a single key: the stream was released properly, another one
    # announced from the same folder — and got the same address, and with it the released stream's
    # name memory and its mail. All while the tool promised, at release time, that findings for the
    # released stream would no longer be accepted. The decision says it plainly: after an honest
    # release this is an ordinary new announcement and a FREE number.
    #
    # ‼️ A superseded one of ours doesn't count either — for the same reason a released one doesn't:
    # another folder took its address, and this session is no longer entitled to carry the stream on
    # under it. We ask for the state with the SINGLE closed-ness signal, not with a field of the
    # file: supersession lives only in the parsed registry, and reading the field directly won't see
    # it.
    $mine = @($inWave | Where-Object {
            (Get-FolderKey -Path $_.Record.worktree) -eq $here -and $_.StreamKey -and
            -not $_.Closed
        })
    if ($mine.Count -gt 0) { return $mine[0].StreamKey }
    return (Get-FreeStreamNumber -Claims $Claims -WaveKey $WaveKey -TreePath $TreePath)
}

function Get-FreeStreamNumber {
    param($Claims, [string]$WaveKey, [string]$TreePath)
    # The next free number within a wave, NOT counting our own claim. Split from the function above
    # because, when contending for a number, our own claim is already sitting in the registry — and
    # counting it would make the session "yield" the number to itself and stay stuck in the same
    # spot.
    #
    # We count from the highest number taken, not from how many claims exist: a released stream
    # doesn't free its number (findings are addressed to it by that number), and the plan's numbers
    # don't run in sequence anyway.
    $here = Get-FolderKey -Path $TreePath
    $used = 0
    foreach ($claim in @($Claims | Where-Object { $_.WaveKey -eq $WaveKey })) {
        # ‼️ We skip only our own OPEN claim. Our own RELEASED one still holds its number: it went
        # into the address findings were sent to, and its file can stay in the registry (announcing
        # rewrites a previous version's claim from a subfolder in place, not over the canonical
        # name). Not counting it would put two different streams with one address in the same wave,
        # and the invariant guard would call that handing out a number twice.
        #
        # ‼️ And our own SUPERSEDED one holds its number too: another folder took its address, and
        # there it's alive right now. Not counting it would free up a number a neighbour is running
        # this very moment.
        if ((Get-FolderKey -Path $claim.Record.worktree) -eq $here -and
            -not $claim.Closed) { continue }
        $digits = [regex]::Match([string]$claim.StreamKey, '^\d+')
        if (-not $digits.Success) { continue }
        $number = [int]$digits.Value
        if ($number -gt $used) { $used = $number }
    }
    return [string]($used + 1)
}

function Get-DistinctStreamNumber {
    param($Claims, [string]$WaveKey, [string]$StreamKey)
    # A distinguisher for a taken number: `2` → `2k`. Needed by the harmless way out of the "address
    # taken" refusal — the one printed FIRST. The case is real: `wave9/2` and `wave9/2k` are open in
    # the registry right now, and that distinguisher was invented by hand half a day after the
    # collision.
    #
    # ‼️ The form MUST PARSE as an address (digits and one letter), or the advice would send a session
    # to a stream nobody can reach by the main form of address. So the letter goes onto the number's
    # digits, not onto the whole of it: `3b` would give `3bk`, and such an address doesn't parse at
    # all.
    $digits = [regex]::Match([string]$StreamKey, '^\d+')
    if (-not $digits.Success) { return '' }
    $busy = @($Claims | Where-Object { $_.WaveKey -eq $WaveKey } | ForEach-Object { $_.StreamKey })
    foreach ($letter in @('k', 'm', 'n', 'p', 'r', 's', 't')) {
        $candidate = "$($digits.Value)$letter"
        if ($candidate -notin $busy) { return $candidate }
    }
    return ''
}

function Test-ClaimHasPlan {
    param($Claim)
    # Does the stream have a wave plan. The answer decides where the tool sends a human with a
    # finding or a work summary: to a section of the plan, or a reply to the owner. Suggesting a
    # line in a file that doesn't exist is a dead end: the session can neither carry it out nor
    # figure out what to do instead.
    #
    # There's exactly one signal: was the wave substituted BY ITSELF. Whether the wave was named or
    # taken from the plan's file name, there's a plan — even if the plan file itself isn't recorded
    # in the claim, since the announce command doesn't always record it. An old-format claim carries
    # no such signal — its wave is named, so a plan exists.
    #
    # ‼️ We do NOT check whether the plan file exists. The claim is read from someone else's
    # worktree, while the plan lives in the stream's own tree: its absence "here" says nothing about
    # it, and the old check would have declared plan-less exactly those streams whose plan happens to
    # sit in a neighbouring folder.
    if (-not $Claim) { return $false }
    if (Test-ClaimHasField -Claim $Claim -Name 'wave_auto') { return -not $Claim.wave_auto }
    # A claim from the previous version carries no such signal at all, and "no signal means there's
    # a plan" lied to it precisely where it was made OUTSIDE a wave: such a stream would be told to
    # add a line to a plan section it doesn't have. So, absent the signal, we judge by the wave's
    # name: a plan's wave is called `waveN`, while a date or word is one the session substituted
    # itself.
    return ((Get-WaveKey -Raw ([string]$Claim.wave)) -match '^wave\d+$')
}

function Test-ClaimHasField {
    param($Claim, [string]$Name)
    # Does the claim have this field AT ALL. "No field" and "field omitted" have to be told apart: a
    # claim made by the previous version carries no such signal, and needs judging by a different rule.
    if (-not $Claim) { return $false }
    if ($Claim -is [System.Collections.IDictionary]) { return $Claim.Contains($Name) }
    return [bool]$Claim.PSObject.Properties[$Name]
}

function Get-ClaimOrder {
    param($Claim)
    # The ordering key among claims: announce time, and worktree path as a tiebreaker. Neither
    # field of a claim ever changes, so the order is the same for every session and doesn't shift
    # from run to run. Two decisions rest on it: who keeps the stream number in a dispute over it,
    # and whose claim founded the wave.
    #
    # If the time can't be parsed, we treat the claim as the latest one: the unknown shouldn't
    # displace the known.
    $when = [datetime]::MaxValue
    $raw = $Claim.claimed_at
    if ($raw -is [datetime]) {
        $when = $raw
    } else {
        $parsed = [datetime]::MinValue
        if ([string]$raw -and [datetime]::TryParse([string]$raw, [cultureinfo]::InvariantCulture,
                [System.Globalization.DateTimeStyles]::None, [ref]$parsed)) {
            $when = $parsed
        }
    }
    return [pscustomobject]@{
        When = $when
        Path = Get-FolderKey -Path $Claim.worktree
    }
}

function Compare-ClaimOrder {
    param($Left, $Right)
    # The same FULL ordering key, but in the shape of a comparison: needed where records are walked
    # by hand rather than sorted on the way out. ‼️ The key has to be the full one (announce time,
    # tree path on a tie): by time alone, two claims filed in the same second would line up in a
    # different order for different sessions — and different sessions would then supersede different
    # records.
    $a = Get-ClaimOrder -Claim $Left
    $b = Get-ClaimOrder -Claim $Right
    if ($a.When -lt $b.When) { return -1 }
    if ($a.When -gt $b.When) { return 1 }
    return [string]::CompareOrdinal($a.Path, $b.Path)
}

function Get-NumberRivals {
    param($Claims, [string]$WaveKey, [string]$StreamKey, [string]$TreePath)
    # Claims from OTHER trees on the same address — the same wave and the same stream number. Closed
    # ones don't count: a released one has no session left to run the stream, a superseded one has
    # had its address taken away, and neither has anything to dispute. We ask for the state with the
    # SINGLE signal: supersession is visible only in the parsed registry.
    $here = Get-FolderKey -Path $TreePath
    return @($Claims | Where-Object {
            $_.WaveKey -eq $WaveKey -and $_.StreamKey -eq $StreamKey -and -not $_.Closed -and
            (Get-FolderKey -Path $_.Record.worktree) -ne $here
        })
}

function Test-YieldsStreamNumber {
    param($Mine, $Rivals)
    # Which of two sessions announced with the same number gives it up. The one who announced
    # earlier keeps the number; on a tie, the one whose tree path sorts first alphabetically. The
    # order is total and unchanging, so two sessions never shift at the same time and never trade
    # numbers back and forth forever.
    $me = Get-ClaimOrder -Claim $Mine
    foreach ($rival in $Rivals) {
        $other = Get-ClaimOrder -Claim $rival.Record
        if ($other.When -lt $me.When) { return $true }
        if ($other.When -eq $me.When -and [string]::CompareOrdinal($other.Path, $me.Path) -lt 0) {
            return $true
        }
    }
    return $false
}

function Test-WaveIsAuto {
    param($Claims, [string]$WaveKey)
    # Was the wave substituted by itself — meaning it has no plan.
    #
    # Decided by the wave's FIRST claim, not just any of them: whoever announced earliest founds the
    # wave, and the rest join it. The old rule ("plan-less if even one claim is plan-less") made an
    # entire planned wave plan-less the moment a single session announced into it without naming a
    # wave — and the text about plan sections would vanish for all its streams at once. We use the
    # same ordering as when disputing a stream number (announce time, then tree path as a
    # tiebreaker): it doesn't change from run to run, and every session gets the same answer.
    if (-not $WaveKey) { return $false }
    $inWave = @($Claims | Where-Object { $_.WaveKey -eq $WaveKey })
    if ($inWave.Count -gt 0) {
        $eldest = @($inWave | Sort-Object -Property @(
                @{ Expression = { (Get-ClaimOrder -Claim $_.Record).When } }
                @{ Expression = { (Get-ClaimOrder -Claim $_.Record).Path } }
            ))[0]
        return -not (Test-ClaimHasPlan -Claim $eldest.Record)
    }
    # No claims for that wave exist at all — only its name is known. A date-name only ever belongs to
    # a self-substituted wave.
    return [bool]($WaveKey -match '^\d{4}-\d{2}-\d{2}$')
}

function Test-AddresseeHasPlan {
    param($Claims, [string]$Raw, $Address, $Mine)
    # Does the RECIPIENT of a finding have a wave plan. One answer serves every "put it in the wave
    # loose ends" suggestion — let them drift apart by branch and half the refusals would point to a
    # plan section that doesn't exist.
    #
    # Order: the recipient's own claim (it knows its plan for sure) → the wave from the address →
    # our own wave. Knowing nothing about the recipient — behave as before and assume there's a
    # plan: suggesting a plan section where it exists is more harmless than staying quiet about it
    # where it's needed.
    $found = @(Find-Claims -Claims $Claims -Raw $Raw)
    if ($found.Count -gt 0) {
        return (@($found | Where-Object { Test-ClaimHasPlan -Claim $_.Record }).Count -gt 0)
    }
    $waveKey = if ($Address) {
        [string]$Address.Wave
    } elseif ($Mine) {
        Get-WaveKey -Raw ([string]$Mine.wave)
    } else {
        ''
    }
    if (-not $waveKey) { return $true }
    return -not (Test-WaveIsAuto -Claims $Claims -WaveKey $waveKey)
}

function Get-ClaimReadTimeoutMs {
    param([switch]$Strict)
    # How long we tolerate waiting for a neighbour's claim file to be released.
    #
    # It's not only neighbouring sessions that hold it for a fraction of a second — antivirus,
    # Windows Search, backup software, and a cloud-sync folder do too. `Read-BoardContent` reads the
    # findings board the same way, for the same reason, and it's had retries from the start too.
    #
    # A strict reader (choosing a stream number) gets an order of magnitude more: a missed claim
    # costs it a matching address FOREVER, and it's better to wait two seconds. A tolerant one (the
    # delivery hook, display) can't afford to wait that long: it's called on every session move and
    # has to be fast.
    return $(if ($Strict) { 2500 } else { 150 })
}

function Test-MissingPathFailure {
    param($Failure)
    # Tells "this doesn't exist" apart from "couldn't check". The first is a legitimate answer, the
    # second is trouble that a strict reader must say out loud.
    #
    # ‼️ We learn this FROM AN EXCEPTION, not a separate existence check. An existence check answers
    # "no" both where it's genuinely missing and where it's merely "not visible": a folder with
    # access closed off, a nonexistent drive, a dropped network share. That answer is
    # indistinguishable from an honest "no claims yet" — and that's exactly where every hole of this
    # class was found.
    $inner = $Failure.Exception
    while ($inner.InnerException) { $inner = $inner.InnerException }
    return ($inner -is [System.IO.FileNotFoundException]) -or
        ($inner -is [System.IO.DirectoryNotFoundException])
}

function Read-ClaimRecord {
    param([string]$Path, [switch]$Strict)
    # A neighbour's claim, with HONEST outcomes. Four states, and they must not be confused:
    #   ok         — read and parsed;
    #   missing    — the file doesn't exist at all (the tree never announced, the claim was removed);
    #   unreadable — the file EXISTS but couldn't be read;
    #   broken     — read it, but couldn't parse it.
    #
    # ‼️ Before, "couldn't read it" and "no file" answered the same way — empty, and on one try.
    # Because of this, a neighbour whose file was held by antivirus at that instant became
    # NONEXISTENT: a second session took its number, cheerfully reported success without a word of
    # warning, and the dispute-resolution loop read the same corrupted snapshot and didn't see the
    # rival either. The address collision stuck forever. Reproduced: the claim file was locked for a
    # second and a half, and two streams got the same number.
    #
    # ‼️ We learn "no file" FROM A FAILED OPEN, not a separate existence check: that one answers "no"
    # in cases where it's merely not visible too (see `Test-MissingPathFailure`).
    $deadline = (Get-Date).AddMilliseconds((Get-ClaimReadTimeoutMs -Strict:$Strict))
    $reason = 'reason unknown'
    while ($true) {
        try {
            # Share the file for read and write: a neighbour might be updating its own checked-in mark right now.
            $stream = [System.IO.File]::Open($Path, 'Open', 'Read', 'ReadWrite')
            $text = ''
            try {
                $reader = [System.IO.StreamReader]::new($stream, [System.Text.Encoding]::UTF8)
                $text = $reader.ReadToEnd()
            } finally {
                $stream.Dispose()
            }
            $record = $null
            try {
                $record = $text | ConvertFrom-Json
            } catch {
                # Parsing failed — this is NOT grounds for a retry: a broken file is broken for good.
                return [pscustomobject]@{
                    State = 'broken'; Record = $null; Reason = (Get-FailureReason -Failure $_)
                }
            }
            if (-not $record.worktree) {
                return [pscustomobject]@{
                    State = 'broken'; Record = $null; Reason = 'the claim names no worktree'
                }
            }
            # The text goes out together with the parsed form: the claim cache remembers the text itself, not a
            # retelling (see `Get-ClaimCacheLine`), and opening the file a second time for it is paying twice.
            return [pscustomobject]@{ State = 'ok'; Record = $record; Reason = ''; Text = $text }
        } catch {
            if (Test-MissingPathFailure -Failure $_) {
                return [pscustomobject]@{ State = 'missing'; Record = $null; Reason = '' }
            }
            # Keep the real reason: "file busy" and "no permission" need different fixes.
            $reason = Get-FailureReason -Failure $_
        }
        if ((Get-Date) -ge $deadline) { break }
        Start-Sleep -Milliseconds 30
    }
    return [pscustomobject]@{ State = 'unreadable'; Record = $null; Reason = $reason }
}

function Read-ClaimFile {
    param([string]$Path)
    # The forgiving version for callers who care more about not choking than about the truth: our
    # own claim, the "checked in" mark, release. Anyone using the registry to CHOOSE A NUMBER should
    # use `Read-ClaimRecord` in strict mode.
    return (Read-ClaimRecord -Path $Path).Record
}

function Get-ClaimState {
    param($Claim)
    # Four states instead of three — all honest:
    #   live     — claim open, mark fresh;
    #   silent   — claim open, mark stale (the session may have closed without releasing, or it may
    #              have been quietly working for hours: a subagent run, waiting on a build, a pause
    #              in the conversation);
    #   released — the stream was released properly, the session is gone;
    #   no claim — the stream was never announced at all; deciding that is not this function's job,
    #              it's the caller's.
    #
    # ‼️ A fifth state — "superseded" — isn't computed here and cannot be: it lives not in the claim
    # file but in the registry AS A WHOLE (another folder took the address, and it's said so in ITS
    # file). It's set by the loader's second pass — `Set-ClaimSupersessions`. Hence the rule for the
    # whole toolkit: ask a parsed registry record for the state (the `Closed` flag), not the `state`
    # field of your own file, or supersession stays invisible.
    if (-not $Claim) { return 'no claim' }
    if ([string]$Claim.state -eq 'released') { return 'released' }
    $seen = [datetime]::MinValue
    $raw = [string]$Claim.seen_at
    if (-not $raw -or -not [datetime]::TryParse($raw, [cultureinfo]::InvariantCulture,
            [System.Globalization.DateTimeStyles]::None, [ref]$seen)) {
        return 'silent'
    }
    if (((Get-Date) - $seen).TotalHours -lt (Get-AliveHours)) { return 'live' }
    return 'silent'
}

function New-FolderKeyMap {
    # A dictionary keyed by `Get-FolderKey`, matching keys EXACTLY as the shell's `-eq` matches two
    # folder keys: case-blind and by the invariant culture. ‼️ Not ordinal: the comparisons this
    # dictionary replaces are `-eq`/`-ne`, and those call two strings equal that an ordinal
    # comparison keeps apart (an invisible joiner inside a name, an accent typed as a separate
    # mark). Let the two disagree and a lookup would miss a folder the old walk matched — the
    # stream silently loses a name, and nothing about it shows.
    return [System.Collections.Generic.Dictionary[string, object]]::new(
        [System.StringComparer]::Create([cultureinfo]::InvariantCulture, $true))
}

function Get-WorktreeNameIndex {
    # The worktrees' names, keyed by worktree folder: for every folder, the stream keys of the trees
    # on it — branch first, then folder — in the order git lists the trees.
    #
    # ‼️ Built ONCE per run and looked up per claim. Before, every claim walked the whole worktree
    # list and normalized every tree's path again: claims times worktrees. The registry keeps every
    # released claim, so that product only grows — with hundreds of claims beside dozens of trees,
    # one read ate most of a hook's time limit, and on a loaded machine the hooks ran past it. A
    # hook that times out does nothing at all.
    #
    # The index remembers which cached worktree list it was built from, and is rebuilt if that cache
    # is ever a different one: it can't outlive the list `Get-Worktrees` keeps and answer from a
    # stale one. ‼️ The check looks at the cache itself, not at what `Get-Worktrees` returns: a
    # function's output is collected into a NEW array for every caller, so it never is the same
    # object twice — and asking for it on every claim would copy the whole list per claim, the very
    # product this removes. A stand that replaces `Get-Worktrees` leaves that cache unset, so there
    # the check always passes and the stand gets one index per run, even if its list changes in
    # between.
    if ($null -ne $script:WaveBoardWorktreeNames -and
        [object]::ReferenceEquals($script:WaveBoardWorktreeNamesOf, $script:WaveBoardWorktrees)) {
        return $script:WaveBoardWorktreeNames
    }
    $index = New-FolderKeyMap
    foreach ($tree in (Get-Worktrees)) {
        $key = Get-FolderKey -Path $tree.path
        $names = $null
        if (-not $index.TryGetValue($key, [ref]$names)) {
            $names = [System.Collections.Generic.List[string]]::new()
            $index[$key] = $names
        }
        if ($tree.branch) { $names.Add((Get-StreamKey -Raw $tree.branch)) }
        $names.Add((Get-StreamKey -Raw $tree.path))
    }
    $script:WaveBoardWorktreeNames = $index
    $script:WaveBoardWorktreeNamesOf = $script:WaveBoardWorktrees
    return $index
}

function Get-GitNamedFolders {
    # The folders git knows more about than what's recorded in a claim: the live worktrees and the root
    # of the current one. For a claim of such a folder the carried names depend on git, and they have to
    # be computed afresh on every read; for any other they follow from the claim's text alone. The key
    # is `Get-FolderKey`.
    $folders = New-FolderKeyMap
    foreach ($key in (Get-WorktreeNameIndex).Keys) { $folders[$key] = $true }
    $folders[(Get-TreeRootKey)] = $true
    return $folders
}

function Select-DistinctNames {
    param($Names)
    # Non-empty names without repeats, in their former order — the same as `Where-Object { $_ } |
    # Select-Object -Unique`, but without a pipeline: names are computed for every claim of the registry.
    #
    # ‼️ We count as equal EXACTLY the names that `Select-Object -Unique` does: it compares case-
    # sensitively and by the run's culture, not byte by byte. Byte by byte, names it counts as one
    # differ too (an accent as a separate mark, an invisible joiner inside) — and a stream would
    # silently get an extra name. `-ceq` stands first for the price: a .NET method call costs the shell
    # several times more than its own comparison.
    $found = @()
    foreach ($name in $Names) {
        if (-not $name) { continue }
        $known = $false
        foreach ($other in $found) {
            if ($other -ceq $name -or [string]::Compare($other, $name, $false) -eq 0) {
                $known = $true
                break
            }
        }
        if (-not $known) { $found += $name }
    }
    return $found
}

function Get-ClaimRecordedNames {
    param($Claim)
    # The names recorded in THE CLAIM ITSELF when it announced: branch and working folder. Neither git,
    # nor the clock, nor neighbouring claims affect them. Weeding out empty ones and repeats is up to
    # the caller.
    Get-StreamKey -Raw ([string]$Claim.branch)
    Get-StreamKey -Raw ([string]$Claim.worktree)
}

function Get-ClaimCurrentNames {
    param($Claim)
    # The names a stream carries RIGHT NOW. Three sources: what was recorded in the claim when it
    # announced (branch and working folder), its worktree's current branch, and — if this is our own
    # session — what's visible right this moment, for when git stays completely silent.
    #
    # ‼️ It's called once for every claim read, and the overwhelming majority of claims have had no tree
    # for a long time. The body must stay cheap: no pipelines, no .NET method calls, no normalizing the
    # tree root on every call.
    if (-not $Claim) { return @(Get-CurrentKeys) }
    $here = Get-FolderKey -Path $Claim.worktree
    # The worktree's current names come from the index, not from a walk of every worktree.
    $tree = (Get-WorktreeNameIndex)[$here]
    $names = @(
        Get-ClaimRecordedNames -Claim $Claim
        if ($null -ne $tree) { $tree }
        # Whether this is our own claim we check against the tree ROOT: a claim records that, not
        # whatever folder the session happened to be launched from.
        if ($here -eq (Get-TreeRootKey)) { Get-CurrentKeys }
    )
    return (Select-DistinctNames -Names $names)
}

function Get-ClaimRememberedNames {
    param($Claim, $Current)
    # Names a stream only REMEMBERS: the branch got renamed, and the session announced again, which
    # rewrote the claim wholesale. Without this memory, a finding ALREADY ACCEPTED under the old name
    # wouldn't arrive and wouldn't hold up release — it would just vanish silently.
    #
    # ‼️ Remembering isn't the same as carrying: these names have different rights — see
    # `Resolve-ClaimNames`.
    #
    # `-Current` is the claim's carried names when the caller already has them: the registry loader
    # computes them for the record anyway, and asking a second time doubled its cost.
    if (-not $Claim) { return @() }
    # Nothing to remember — that's most claims: they have no former branch names at all, or the list is
    # empty.
    if ($null -eq $Claim.former_branches -or @($Claim.former_branches).Count -eq 0) { return @() }
    $current = if ($PSBoundParameters.ContainsKey('Current')) {
        @($Current)
    } else {
        @(Get-ClaimCurrentNames -Claim $Claim)
    }
    $names = foreach ($raw in @($Claim.former_branches)) {
        $key = Get-StreamKey -Raw ([string]$raw)
        if ($key -and $key -notin $current) { $key }
    }
    return (Select-DistinctNames -Names $names)
}

function Get-ClaimTakenFrom {
    param($Claim)
    # The succession field: the worktree folder this claim TOOK the address FROM. Empty means there
    # was no takeover.
    #
    # ‼️ A takeover is recorded in ONE'S OWN claim, not by editing someone else's file. The load-bearing
    # "one writer per file" invariant rests on that: someone else's claim already has a writer — that
    # folder's delivery hook — and it rewrites the document whole on every session move without
    # taking a lock. A mark in someone else's file would be erased by its next liveness update
    # AFTER we'd already reported success. The same choice buys compatibility: another folder's file
    # is untouched, so an older copy of the toolkit in a couple of dozen live worktrees sees exactly
    # what it saw yesterday.
    #
    # ‼️ The field name `taken_from` is a point of agreement with the test suite: it is declared there
    # as a constant, and the registry invariants look for a takeover by the same name. Let them drift
    # and the guard stops seeing takeovers and goes quiet in the very place it was built for.
    #
    # A missing field reads as "there was no takeover", not as corruption: previous-version claims
    # don't carry it at all, and copies of the toolkit of different ages are the norm, not the
    # exception.
    if (-not $Claim) { return '' }
    return (Get-FolderKey -Path ([string]$Claim.taken_from))
}

function Get-ClaimMoment {
    param($Raw)
    # A time out of a claim field: a date — as it is (JSON parsing turns the string into a date), a
    # string — by parsing, anything else — NOTHING. Nothing honestly means "we don't know", and any
    # decision resting on it has to pick the safe side itself rather than be handed an invented
    # value.
    if ($Raw -is [datetime]) { return $Raw }
    $parsed = [datetime]::MinValue
    if ([string]$Raw -and [datetime]::TryParse([string]$Raw, [cultureinfo]::InvariantCulture,
            [System.Globalization.DateTimeStyles]::None, [ref]$parsed)) {
        return $parsed
    }
    return $null
}

function Get-ClaimTakenAt {
    param($Claim)
    # The moment this claim TOOK the address — written next to the succession field and inherited
    # along with it. It, and it alone, decides whether a takeover edge applies.
    #
    # No field at all — that's how a claim from an unreleased interim version looks, which wrote only
    # the folder. Then the edge's moment is the moment this same claim was ANNOUNCED (takeover
    # parsing substitutes it itself), and failing that the edge applies unconditionally: not knowing
    # must not resurrect a ghost.
    if (-not $Claim) { return $null }
    return (Get-ClaimMoment -Raw $Claim.taken_at)
}

function Get-ClaimTakeovers {
    param($Claim)
    # EVERY takeover of this record: the current one (fields `taken_from` and `taken_at`) and each
    # past one from the `past_takeovers` list. Each carries ITS OWN address — the one it was taken
    # at — not the claim's current address: a past takeover's was a different one.
    #
    # ‼️ Why the list exists. The memory of a takeover lives in the claim of the TAKING folder, and a
    # folder has ONE claim: the moment that same folder took on the next stream, its file was
    # rewritten, the edge vanished — and the abandoned record of the previous folder became the
    # leader again. Silently: display didn't shout, accepting a finding reported "it'll get there",
    # the delivery hook carried the finding to an abandoned session. The same thing killed an A→B→C
    # chain the moment the MIDDLE folder re-announced. A takeover is an event in an ADDRESS'S
    # history, and reusing a folder doesn't undo it, any more than releasing does.
    #
    # ‼️ The names `past_takeovers` and the fields inside its records are a point of agreement with the
    # test suite: they are declared there as constants, and the registry invariants look for a
    # takeover by the same names. Let them drift and the guard stops seeing takeovers and goes quiet
    # in the very place it was built for.
    #
    # Duplicates of ONE takeover (the same address from the same folder) collapse, keeping the later
    # one by time: an earlier moment silences less than it should — a victim's claim filed between
    # two takeovers would slip out from under the edge. An unknown moment counts as the latest: an
    # edge without a moment applies unconditionally. But takeovers of one address from DIFFERENT
    # folders never collapse: those are different edges, and losing any of them resurrects its own
    # victim.
    if (-not $Claim) { return @() }
    $all = [System.Collections.Generic.List[object]]::new()
    $now = Get-ClaimTakenFrom -Claim $Claim
    if ($now) {
        $all.Add([pscustomobject]@{
                Wave   = (Get-WaveKey -Raw ([string]$Claim.wave))
                Stream = (Get-StreamNumberKey -Raw ([string]$Claim.stream))
                From   = $now
                At     = (Get-ClaimTakenAt -Claim $Claim)
            })
    }
    foreach ($past in @($Claim.past_takeovers)) {
        if (-not $past) { continue }
        $all.Add([pscustomobject]@{
                Wave   = (Get-WaveKey -Raw ([string]$past.wave))
                Stream = (Get-StreamNumberKey -Raw ([string]$past.stream))
                From   = (Get-FolderKey -Path ([string]$past.taken_from))
                At     = (Get-ClaimMoment -Raw $past.taken_at)
            })
    }
    $found = [ordered]@{}
    foreach ($move in $all) {
        # A takeover with no address is not a takeover: there's nothing to silence by it, and two
        # addressless neighbours would meet on an "address" made of two blanks. The test suite skips
        # them the same way.
        if (-not $move.Wave -or -not $move.Stream -or -not $move.From) { continue }
        $key = "$($move.Wave)/$($move.Stream)>$($move.From)"
        $known = $found[$key]
        if ($null -ne $known) {
            $a = if ($null -eq $known.At) { [datetime]::MaxValue } else { $known.At }
            $b = if ($null -eq $move.At) { [datetime]::MaxValue } else { $move.At }
            if ($a -ge $b) { continue }
        }
        $found[$key] = $move
    }
    return @($found.Values)
}

function Get-PastTakeoverLimit {
    # How many past takeovers a claim remembers. Twenty, with room to spare: over the registry's
    # whole live history takeovers happened in single digits, and the list travels from claim to
    # claim and only grows where one folder gets taken for new streams over and over. The limit
    # isn't about space but about making it impossible to inflate a claim file without end; the
    # excess is dropped from the oldest end.
    return 20
}

function Get-ClaimPastTakeovers {
    param($Previous, [string]$Wave, [string]$Stream, [string]$From, [ref]$Dropped)
    # The list of PAST takeovers for this folder's new claim: everything the previous claim
    # remembered, plus its own takeover. That's how the memory of a takeover survives the folder
    # being reused: a folder has one claim, and without this list the next stream would erase the
    # edge — the abandoned record of the previous folder would become the leader again, and silently
    # at that.
    #
    # `-Wave`, `-Stream` and `-From` name the takeover the new claim carries as its CURRENT one: we
    # keep that out of the list, or it would sit there twice. A duplicate does no harm (parsing
    # collapses them), but a human reads the claim file, and a repeat in it is one more question.
    $keep = [System.Collections.Generic.List[object]]::new()
    # ‼️ We normalize the folder in the comparison key. A claim stores it the way its author wrote it
    # (backslashes, its own letter case), while takeover parsing stores it normalized; comparing them
    # as-is, the current takeover wouldn't be recognized in the list and would land there a SECOND
    # time.
    $here = Get-FolderKey -Path $From
    $skip = if ($Wave -and $Stream -and $here) { "$Wave/$Stream>$here" } else { '' }
    foreach ($move in (Get-ClaimTakeovers -Claim $Previous)) {
        if ($skip -and "$($move.Wave)/$($move.Stream)>$($move.From)" -eq $skip) { continue }
        $keep.Add($move)
    }
    if ($keep.Count -eq 0) { return @() }
    # Ordered by the takeover's moment, oldest first; an unknown moment counts as the latest, as
    # everywhere else in takeover parsing. We drop from the top of the list, that is, the oldest: an
    # edge without a moment applies unconditionally, and losing it first would be the worst of the
    # choices.
    $sorted = @($keep | Sort-Object -Property @{ Expression = {
                if ($null -eq $_.At) { [datetime]::MaxValue } else { $_.At }
            }
        }, @{ Expression = { "$($_.Wave)/$($_.Stream)>$($_.From)" } })
    $limit = Get-PastTakeoverLimit
    if ($sorted.Count -gt $limit) {
        # ‼️ What was dropped gets named OUT LOUD — through the same `-Dropped` key that announcing
        # prints it by. There must be no silent losses in this mechanism: with every dropped edge the
        # abandoned record of the previous folder becomes the leader again, and display, accepting a
        # finding and the delivery hook won't say a word about it. The scene is practically
        # unreachable (it takes a twenty-first takeover by one folder), but being unreachable is no
        # reason to stay quiet.
        if ($Dropped) { $Dropped.Value = @($sorted[0..($sorted.Count - $limit - 1)]) }
        $sorted = @($sorted[($sorted.Count - $limit)..($sorted.Count - 1)])
    }
    return @($sorted | ForEach-Object {
            $entry = [ordered]@{
                wave       = $_.Wave
                stream     = $_.Stream
                taken_from = $_.From
            }
            # There may be no moment at all: that's how a takeover inherited from a previous-version
            # claim looks. An empty field would be read differently by different copies — so we don't
            # write it at all.
            if ($null -ne $_.At) { $entry.taken_at = $_.At.ToString('s') }
            $entry
        })
}

function Compare-ClaimTakeover {
    param($LeftAt, [string]$LeftPath, $RightAt, [string]$RightPath)
    # Who took the address LATER. Needed where several applicable edges point at one record: the
    # leader is whoever took it last — the address is with them. An unknown moment counts as the
    # latest, or a previous-version claim would silently yield the name to a current one.
    #
    # ‼️ The moment is taken from THE TAKEOVER ITSELF, not from the claim's current fields: the same
    # record's past takeover happened at another time, and measuring it by the current ones would be
    # measuring the wrong thing.
    $a = if ($null -eq $LeftAt) { [datetime]::MaxValue } else { $LeftAt }
    $b = if ($null -eq $RightAt) { [datetime]::MaxValue } else { $RightAt }
    if ($a -lt $b) { return -1 }
    if ($a -gt $b) { return 1 }
    return [string]::CompareOrdinal($LeftPath, $RightPath)
}

function Set-ClaimSupersessions {
    param($Entries)
    # ‼️ THE SECOND PASS of the registry loader: we silence records whose address another folder took.
    # Without it a takeover would be no more than a mark in one file, while the address would still
    # be run by two records — and who gets a finding would be decided by the order of a directory
    # listing.
    #
    # An edge runs from the claim that TOOK the address to the claim it was taken from: an open claim
    # names someone else's worktree folder, and both share one address. The silenced one loses its
    # names and its right to answer along with its state — handing out names comes next and counts it
    # as closed.
    #
    # ‼️ An edge applies by TIME, not by topology: it fails to apply exactly when it is PROVEN that the
    # victim folder's claim started LATER than the moment of the takeover. The old rule ("a takeover
    # by an already-superseded record doesn't apply") was a crutch against cycles and cost two holes
    # at once: an A↔B circle (the mechanism itself prints the loser a command to take the address
    # back, and both records started pointing at each other) left neither with a zero wait count — so
    # NOBODY was silenced and the address was run by two again; and an A→B→C chain of takeovers
    # resurrected the first record.
    #
    # The time rule also closes a third, hidden case: the address was released properly and the
    # FORMER folder announced on it again — its fresh claim would have been silenced by the old edge,
    # silently, with a success code.
    #
    # ‼️ No takeover moment — we take the moment the taking record was ANNOUNCED. Before, such an edge
    # applied unconditionally, and that locked the address behind the victim forever: however many
    # times it announced again, a momentless edge silenced each fresh claim of its too. There was no
    # way out at all — the printed takeover key answered "not needed", because by then there was
    # nobody left to run the address. Nothing is lost by the substitution: a succession field WITHOUT
    # a moment could only have been written by the unreleased interim version (old copies write
    # neither), and that one wrote both fields at the same instant of announcing.
    #
    # The taking record has no announce moment either — then, as before, unconditionally: not knowing
    # must not resurrect a ghost. The victim's announce time is unknown — the same: we silence until
    # proven otherwise.
    $records = @($Entries)
    $count = $records.Count
    if ($count -lt 2) { return $records }
    # ‼️ We build lists with an ORDINARY loop, not a pipeline: a pipeline unrolls anything enumerable,
    # and an empty list doesn't come out of it at all — the edge set came out empty and the tool
    # crashed on the very first use of it.
    $edges = [System.Collections.Generic.List[object]]::new()
    $drawn = @{}
    # We parse each record's takeovers ONCE: both the edges and the chain walk below read them.
    # ‼️ We lay them out with an ORDINARY loop into pre-sized slots, not with a pipeline: a pipeline
    # unrolls nested lists, and every record's takeovers would fuse into one.
    $moves = [object[]]::new($count)
    for ($i = 0; $i -lt $count; $i++) {
        # The claim has neither of the two succession fields — there's nothing to parse, and such claims
        # are the overwhelming majority of the registry. We only ask whether the field IS THERE: what in
        # it counts as a takeover is decided by the parsing itself.
        $claim = $records[$i].Record
        if ($null -eq $claim.taken_from -and $null -eq $claim.past_takeovers) {
            $moves[$i] = @()
            continue
        }
        $when = Get-ClaimMoment -Raw $claim.claimed_at
        $mine = [System.Collections.Generic.List[object]]::new()
        foreach ($move in (Get-ClaimTakeovers -Claim $claim)) {
            $mine.Add([pscustomobject]@{
                    Wave   = $move.Wave
                    Stream = $move.Stream
                    From   = $move.From
                    # The moment this edge lives by: its own, or failing that the moment the taking
                    # record was announced (see the write-up above).
                    At     = if ($null -eq $move.At) { $when } else { $move.At }
                })
        }
        $moves[$i] = @($mine)
    }
    # Every record's folder is the key the loader normalized — and the records are grouped by folder in
    # registry order. A record the loader didn't assemble carries no ready key: we normalize its folder
    # here, and everyone who compares records by folder does the same.
    # A takeover names the folder it took from, so its victims are looked up by that folder instead of
    # walking the whole registry for every takeover: takeovers times records, with every released
    # claim kept forever, only grows.
    $folders = [string[]]::new($count)
    $byFolder = New-FolderKeyMap
    for ($i = 0; $i -lt $count; $i++) {
        $folders[$i] = $records[$i].FolderKey ?? (Get-FolderKey -Path $records[$i].Record.worktree)
        $byFolder[$folders[$i]] += @($i)
    }
    for ($i = 0; $i -lt $count; $i++) {
        # ‼️ A RELEASED claim still holds its takeover. The temptation to skip it is strong ("the session
        # is gone, so there's nobody to take from"), but that's exactly the costliest consequence of
        # the defect: a stream moved, worked honestly and released — and the abandoned record in the
        # previous folder would become the leader again and keep the address looking alive. A finding
        # for such an address would be accepted with a cheerful success report, the sender would
        # relax and set up no fallback, and it could reach nobody at all. A takeover is an event in
        # an ADDRESS'S history, and releasing doesn't undo it.
        #
        # ‼️ And for the same reason edges are built from EVERY takeover of a record — the current one
        # and each past one. Each edge's address comes from THE TAKEOVER ITSELF: a past one's is
        # different, and the claim's current address has nothing to do with it.
        foreach ($move in $moves[$i]) {
            $same = $null
            if (-not $byFolder.TryGetValue([string]$move.From, [ref]$same)) { continue }
            foreach ($j in $same) {
                if ($i -eq $j) { continue }
                $loser = $records[$j]
                # The address must match in full: the field names a folder, not a stream, and the
                # NEXT stream may have announced in that same folder since — we have no right to
                # silence that one.
                if ($loser.WaveKey -ne $move.Wave -or $loser.StreamKey -ne $move.Stream) { continue }
                $started = Get-ClaimMoment -Raw $loser.Record.claimed_at
                if ($null -ne $move.At -and $null -ne $started -and $started -gt $move.At) { continue }
                $edges.Add([pscustomobject]@{ Taker = $i; Loser = $j; At = $move.At })
                $drawn["$i>$j"] = $true
            }
        }
    }
    $takenBy = @{}
    foreach ($edge in $edges) {
        if ($drawn.ContainsKey("$($edge.Loser)>$($edge.Taker)")) {
            # ‼️ The edges are MUTUAL: both claims took the address from each other, and neither is
            # proven to have started later than the other's takeover — that's what a take-back
            # circle closed within one second looks like. They must be told apart by the FULL
            # ordering key (announce time, tree path on a tie): by time alone, two claims of the
            # same second would line up differently for different sessions, and different sessions
            # would silence different records. The edge of the ELDER record survives — by the same
            # rule that settles a dispute over a stream number.
            if ((Compare-ClaimOrder -Left $records[$edge.Taker].Record `
                        -Right $records[$edge.Loser].Record) -gt 0) {
                continue
            }
        }
        $known = $takenBy[$edge.Loser]
        # There may be several takers: then the leader is the last one — the address is with them.
        if ($null -ne $known -and (Compare-ClaimTakeover -LeftAt $known.At `
                    -LeftPath $folders[$known.Taker] `
                    -RightAt $edge.At `
                    -RightPath $folders[$edge.Taker]) -ge 0) {
            continue
        }
        $takenBy[$edge.Loser] = $edge
    }
    foreach ($loser in @($takenBy.Keys)) {
        $entry = $records[$loser]
        $entry.Closed = $true
        # A released one we don't rename: it's closed without the takeover anyway, and it matters
        # more to a human that the stream was released properly than that its address was taken
        # afterwards.
        if ($entry.State -ne 'released') {
            $entry.State = 'superseded'
            # ‼️ The "address was taken" flag is ONE for the whole toolkit, like the closed-ness flag.
            # Before, three places (release, the delivery hook, display) compared the state against
            # the word "superseded" directly, and that same word was printed to a human: let someone
            # reword it in the display and release and delivery would go quiet without a hint.
            $entry.Superseded = $true
        }
        $entry.TakenBy = $records[$takenBy[$loser].Taker]
        $entry.TakenAt = $takenBy[$loser].At
    }
    # ‼️ Who runs the address NOW is a separate question from who took it from this record. In a chain
    # of takeovers a record is silenced by the middle folder while the last one runs the address; and
    # the middle one may have taken on another stream since. Telling the victim "the middle folder
    # took your address, and it's running something else now" would be only half true: the address IS
    # being run, just in a third place. So we look for the leader by ADDRESS, not by edge.
    $leaders = @{}
    foreach ($entry in $records) {
        if ($entry.Closed -or -not $entry.WaveKey -or -not $entry.StreamKey) { continue }
        $address = "$($entry.WaveKey)/$($entry.StreamKey)"
        # Two leaders on one address is a legacy of the defect, and choosing between them for a
        # human is not allowed: we stay quiet, and display is what shouts about the doubling.
        $leaders[$address] = if ($leaders.ContainsKey($address)) { $null } else { $entry }
    }
    # ‼️ Where the address ended up IN THE END is a separate question both from who took it from this
    # record and from who runs it now. There may be no leading record at all (the stream moved and
    # ended there), and then the human is told the last folder of the chain. Before, the chain broke
    # at the FIRST link whose record had changed address: the middle folder of an A→B→C chain, having
    # taken on the next stream, wasn't silenced — and the answer "folder B took the address" sent the
    # human where there is nothing about that address at all. Takeover memory is what lets us go
    # further: it remembers the address left B even when B's own claim is about another stream now.
    #
    # The pointer is built from EVERY takeover in the registry, not from applicable edges: an edge
    # says whether a record is silenced, while the chain says where the ADDRESS went, and the second
    # stays true even where the first isn't there.
    $passedTo = @{}
    for ($i = 0; $i -lt $count; $i++) {
        foreach ($move in $moves[$i]) {
            $key = "$($move.Wave)/$($move.Stream)>$($move.From)"
            $known = $passedTo[$key]
            # Several took from one folder — we take the last: the address is with them.
            if ($null -ne $known -and (Compare-ClaimTakeover -LeftAt $known.At `
                        -LeftPath $folders[$known.Index] `
                        -RightAt $move.At `
                        -RightPath $folders[$i]) -ge 0) {
                continue
            }
            $passedTo[$key] = [pscustomobject]@{ Index = $i; At = $move.At }
        }
    }
    foreach ($loser in @($takenBy.Keys)) {
        $entry = $records[$loser]
        $entry.AddressLedBy = $leaders["$($entry.WaveKey)/$($entry.StreamKey)"]
        # We walk the chain down to the record this address wasn't taken from any further. A circle
        # is broken by the "already seen" clause: the registry will survive this change dirty too.
        $address = "$($entry.WaveKey)/$($entry.StreamKey)"
        $seen = @{ "$($entry.File)" = $true }
        $at = $records[$takenBy[$loser].Taker]
        while ($null -ne $at -and -not $seen.ContainsKey([string]$at.File)) {
            $seen[[string]$at.File] = $true
            $next = $passedTo["$address>$($at.FolderKey ?? (Get-FolderKey -Path $at.Record.worktree))"]
            if ($null -eq $next -or $seen.ContainsKey([string]$records[$next.Index].File)) { break }
            $at = $records[$next.Index]
        }
        $entry.AddressChainEnd = $at
    }
    return $records
}

function Resolve-ClaimNames {
    param($Entries)
    # ‼️ Who answers to which name is decided FOR THE WHOLE REGISTRY AT ONCE, not per claim
    # separately. Otherwise one name legitimately points to two streams, and closing a finding with
    # a named address becomes GLOBAL instead of PERSONAL: whoever closed it first snuffs it out for
    # everyone.
    #
    # What happened once name memory shipped without this rule (reproduced on the real repository):
    # branch names get reused in a live tree, and a new session took a name a neighbour merely
    # remembered. The finding went to both, both were told "acted on — go ahead and close it," and
    # the one that only remembered the name closed the other one's finding. The true recipient never
    # saw anything, released green with an empty inbox, and the author got an "acknowledged" — from a
    # stream it never named. Before name memory existed, this never happened at all: a finding always
    # reached exactly the right session.
    #
    # It all follows from a single rule: NO MORE THAN ONE STREAM ANSWERS TO ANY GIVEN NAME.
    #   • whoever carries the name right now — always answers to it;
    #   • whoever only remembers it — only if NO ONE ELSE carries or remembers it either;
    #   • a CLOSED stream doesn't answer at all: there's no session left (released) or its address
    #     was taken away (superseded), and a closed stream's memory shouldn't take a name away from a
    #     live neighbour and snuff out someone else's findings. ‼️ We ask for closed-ness with the
    #     single flag: supersession is visible only in the registry as a whole, and were we to read
    #     the file's field, the losing session would go on answering to names that have already
    #     passed to the address's new owner — that is, it would intercept its mail.
    # A name remembered by two and carried by no one belongs to neither: accepting such a finding
    # refuses out loud (no recipient), and that's more honest than silently delivering it at random.
    $carried = @{}
    $recalled = @{}
    foreach ($entry in $Entries) {
        if ($entry.Closed) { continue }
        foreach ($name in $entry.Current) { $carried[$name] = 1 + [int]$carried[$name] }
        foreach ($name in $entry.Remembered) { $recalled[$name] = 1 + [int]$recalled[$name] }
    }
    foreach ($entry in $Entries) {
        if ($entry.Closed) {
            $entry.Keys = @()
            $entry.Silenced = @($entry.Current + $entry.Remembered | Select-Object -Unique)
            continue
        }
        $keys = [System.Collections.Generic.List[string]]::new()
        $silenced = [System.Collections.Generic.List[string]]::new()
        foreach ($name in $entry.Current) { $keys.Add($name) }
        foreach ($name in $entry.Remembered) {
            if ([int]$carried[$name] -eq 0 -and [int]$recalled[$name] -eq 1) {
                $keys.Add($name)
            } else {
                $silenced.Add($name)
            }
        }
        $entry.Keys = @($keys | Select-Object -Unique)
        $entry.Silenced = @($silenced)
    }
    return $Entries
}

function Get-NameRememberers {
    param($Claims, [string]$Name)
    # Who REMEMBERS this name, carried by no one right now. Needed by exactly one refusal: a name
    # remembered by two and carried by no one deliberately belongs to neither (see
    # `Resolve-ClaimNames`), and the human needs to be told exactly that, not left guessing about
    # worktrees.
    if (-not $Name) { return @() }
    $live = @($Claims | Where-Object { -not $_.Closed })
    if (@($live | Where-Object { $Name -in $_.Current }).Count -gt 0) { return @() }
    return @($live | Where-Object { $Name -in $_.Remembered })
}

function Get-StreamNames {
    param($Claim, $Claims)
    # The names a stream answers to RIGHT NOW, taking the whole registry into account. The single
    # answer to "what is this stream called" — used by all three: accepting a finding, the delivery
    # hook, and releasing a stream.
    #
    # The registry is mandatory: without it there's no way to know whether a live neighbour carries
    # the remembered name — and that's exactly what the "no more than one stream per name" rule
    # rests on.
    if (-not $Claim) { return @(Get-CurrentKeys) }
    $here = Get-FolderKey -Path $Claim.worktree
    foreach ($entry in @($Claims)) {
        if (($entry.FolderKey ?? (Get-FolderKey -Path $entry.Record.worktree)) -ne $here) {
            continue
        }
        return @($entry.Keys)
    }
    # No claim found in the registry (it was just filed, the registry was read earlier) — answer at
    # least to the names it carries: those aren't in dispute by construction.
    return @(Get-ClaimCurrentNames -Claim $Claim)
}

function Get-ClaimFiles {
    param([string]$Dir, [switch]$Strict)
    # A listing of the claims directory — the FIRST read of the registry, and it must fail honestly.
    #
    # ‼️ This is where the quietest hole in the whole mechanism used to sit. Listing through the
    # shell with a name pattern, when access to the folder's contents is closed off, RETURNS AN
    # EMPTY LIST and reports no error (verified; three other listing methods in the same experiment
    # fail honestly). There was nothing to catch: since no exception was thrown, neither retries nor
    # a loud refusal ever fired, and the strict guard further up the code simply never got called.
    # In practice it looked like this: a neighbour is running the first stream, a second session
    # announces and gets the SAME number with a success code; "who owns this" answers "nobody took
    # it"; a finding for the live stream gets "this stream never announced."
    #
    # Hence the rule for the whole toolkit: ask the file system only in ways where "couldn't" is
    # distinguishable from "empty". Here that means an exception, not an empty answer.
    #
    # ‼️ "No folder" is a legitimate answer of "no claims yet": the first session to announce is the
    # one that creates the registry. But a DEAD PATH answers with the exact same failure — a dropped
    # drive, a vanished network share — and that's real trouble, and passing it off as an empty
    # registry is wrong: on a dead drive, "who owns this" would answer "nobody took the task," and
    # release would answer "this session has no claim," both with a success code. So we tell them
    # apart: is there AT LEAST ONE existing folder further up the path. There is — the path is alive,
    # the registry just doesn't exist yet. There isn't — we say so out loud.
    #
    # Everything else (no permission, access closed off) is trouble right away, no further questions asked.
    #
    # We hand out not paths but file descriptions: the system puts each one's length and times into the
    # same listing, and by them the claim cache recognizes an unchanged claim without opening it.
    $deadline = (Get-Date).AddMilliseconds((Get-ClaimReadTimeoutMs -Strict:$Strict))
    $reason = 'reason unknown'
    while ($true) {
        try {
            return @([System.IO.DirectoryInfo]::new($Dir).GetFiles('*.json', [System.IO.SearchOption]::TopDirectoryOnly))
        } catch {
            if (Test-MissingPathFailure -Failure $_) {
                if (Test-PathReachable -Path $Dir) { return @() }
                $reason = "the path is unreachable altogether: $(Get-FailureReason -Failure $_)"
                break
            }
            $reason = Get-FailureReason -Failure $_
        }
        if ((Get-Date) -ge $deadline) { break }
        Start-Sleep -Milliseconds 30
    }
    if ($Strict) {
        throw "couldn't list the claim registry ($Dir), and deciding on it blind isn't an option — a stream number would collide with a neighbour's, and someone else's task would look unclaimed. Reason: $reason"
    }
    return @()
}

function Get-ClaimTextFields {
    param($Claim, $GitNamed)
    # The fields of a registry record that follow from THE CLAIM'S TEXT ALONE: while the file hasn't
    # changed they are the same whenever they're computed. Everything that depends on the clock, on git
    # and on neighbouring claims is added by the loader — afresh on every read. That's why the state of
    # an unreleased claim isn't here: it depends on the clock.
    #
    # ‼️ Names that came from git never appear here. Git knows the folder (`-GitNamed`, see
    # `Get-GitNamedFolders`) — we take only those recorded in the claim, and the loader picks up the
    # current ones; it doesn't — `Get-ClaimCurrentNames` answers exactly the recorded ones. That way
    # it's called once per claim read.
    $folder = Get-FolderKey -Path $Claim.worktree
    $current = @(if ($GitNamed[$folder]) {
            Select-DistinctNames -Names (Get-ClaimRecordedNames -Claim $Claim)
        } else {
            Get-ClaimCurrentNames -Claim $Claim
        })
    $released = [string]$Claim.state -eq 'released'
    return [pscustomobject]@{
        WaveKey    = Get-WaveKey -Raw ([string]$Claim.wave)
        StreamKey  = Get-StreamNumberKey -Raw ([string]$Claim.stream)
        FolderKey  = $folder
        Current    = $current
        # The carried names are handed to the remembered ones ready-made: asking for them a second
        # time there doubled the cost of every record.
        Remembered = @(Get-ClaimRememberedNames -Claim $Claim -Current $current)
        State      = $(if ($released) { Get-ClaimState -Claim $Claim } else { '' })
        Closed     = $released
    }
}

function New-ClaimEntry {
    param([string]$File, $Record, $Fields, $GitNamed)
    # A registry record. Assembled in ONE place, wherever the claim came from — its own file or the
    # cache: let two places assemble it and one day the records would differ by a field, and the
    # deciding places would never see it.
    #
    # `-Fields` is what follows from the claim's text alone (`Get-ClaimTextFields`). Here the rest is
    # added to it: the current names from git and the state by the clock. ‼️ Neither is in the cache
    # nor can be: the claim file doesn't change meanwhile, and a remembered answer would look right
    # forever.
    $current = $Fields.Current
    $remembered = $Fields.Remembered
    if ($GitNamed[$Fields.FolderKey]) {
        $current = @(Get-ClaimCurrentNames -Claim $Record)
        $remembered = @(Get-ClaimRememberedNames -Claim $Record -Current $current)
    }
    return [pscustomobject]@{
        File            = $File
        Record          = $Record
        WaveKey         = $Fields.WaveKey
        StreamKey       = $Fields.StreamKey
        Current         = $current
        Remembered      = $remembered
        Keys            = @()
        Silenced        = @()
        State           = $(if ($Fields.Closed) { $Fields.State } else { Get-ClaimState -Claim $Record })
        # ‼️ The SINGLE "this record is closed" flag — EVERY deciding place in the toolkit rests
        # on it: rivals for a number, handing out names, the recipient check, a finding's
        # fate, release, closing a finding, both liveness marks and the delivery hook.
        # Before, each of them asked in its own way, and some read the `state` field of
        # THEIR OWN file directly, bypassing the parsed registry. A takeover isn't reflected
        # in the loser's file at all (its file is never touched), so it would go on getting
        # the mail of the address's new owner and snuffing it out for them — the same
        # trouble as a doubled address, only from the other side.
        Closed          = $Fields.Closed
        # Separate from closed-ness: "the address was taken" and "the stream was released"
        # are cured differently and told to a human differently. Filled in by the second
        # pass below, as is `TakenBy`.
        Superseded      = $false
        # The record that took this one's address: filled in by the second pass below.
        TakenBy         = $null
        # The moment of THE VERY takeover that silenced this record. The taking record may
        # have several takeovers (its current one and each past one), and its current fields
        # would speak of a different event — while the human is told about this one.
        TakenAt         = $null
        # Who runs this address NOW. Not the same as the taking record: in a chain of
        # takeovers the middle folder silences and the last one runs.
        AddressLedBy    = $null
        # The last folder in this address's chain of takeovers — where it ended up in the
        # end. Needed where no leading record is left at all: sending a human to the middle
        # folder of the chain is wrong, there's nothing about that address there any more.
        AddressChainEnd = $null
        # The worktree folder normalized for comparison. Takeover parsing, the search for one's own
        # claim and the display ordering all compare against every record's folder — we normalize it
        # once.
        FolderKey       = $Fields.FolderKey
    }
}

# ─── Claim cache ─────────────────────────────────────────────────────────────────────────────────
#
# Every claim stays in the registry forever, and the registry is read whole on every move of a session
# and on every commit. At a thousand claims, opening, parsing and computing each one costs more than
# a hook's time limit, and a hook that's cut off does nothing at all — and says nothing about it.
# Between two reads, though, only a few of them change. So a derived file lies next to the registry:
# every claim's text and what follows from it.
#
# ‼️ The cache NEVER answers the question of which claims exist. The directory listing decides that,
# and a cache entry is good only while the claim file's length, times and attributes are exactly the
# same. Copies of earlier versions of the toolkit write claims knowing nothing about the cache, and
# the file itself is the only thing to believe here.
#
# ‼️ Trouble with the cache isn't a slow answer, it's a wrong or a missing one. The hooks run in the
# "an error stops" mode and end on "anything unexpected — exit with zero": an exception that got out
# of here would switch the guard off without a single word. So everything that's wrong with the cache
# means one thing: there is no cache, we read the claims as we did without it. A strict reader's
# refusal about a CLAIM itself is a different matter: it goes out in the same words.
#
# The numbers are small functions: the tests replace them and don't wait.

function Get-ClaimCacheSaveSeconds {
    # How often a long read sets aside what it has done. Less often — and a read cut off by a hook
    # would lose a noticeable part of its limit; more often — and writing the file would itself become
    # a noticeable cost.
    return 2
}

function Get-ClaimCacheRewriteCount {
    # This many claims read afresh isn't yet a reason to rewrite the file: opening three dozen is
    # cheaper than writing everything again on every move of every session. A registry no bigger than
    # this lives without a cache altogether.
    return 32
}

function Get-ClaimCacheSettleSeconds {
    # A claim written just now is read but not remembered. Within the same clock tick it may be
    # rewritten once more with the same length (reproduced: eight times out of five hundred), and the
    # earlier text would look right forever. A remembered one is older than this margin, and any
    # rewrite of it gets a different time.
    return 10
}

function Get-ClaimCacheKeepDays {
    # How long a cache nobody has touched lives: every version of the toolkit has a file of its own,
    # and the earlier ones pile up.
    return 30
}

function Get-ClaimCacheMark {
    # The first words of the file. Cleanup recognizes its own by them, so a new layout of the file
    # changes the number after the mark, not the mark itself.
    return 'parallel-streams claim cache'
}

function Get-BytesDigest {
    param([byte[]]$Bytes, [int]$From = 0)
    # A digest of the bytes starting at the given place. By means the earliest seven already has: the
    # short calls for the same thing only appeared in 7.1, and the toolkit promises to work from 7.0.
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $hash = [System.BitConverter]::ToString($sha.ComputeHash($Bytes, $From, $Bytes.Length - $From))
    } finally {
        $sha.Dispose()
    }
    return ($hash -replace '-', '').ToLowerInvariant()
}

function Get-ClaimCacheRecipe {
    # By which recipe what's stored was computed. A different recipe means a different file: versions
    # of the toolkit, the Russian and the English tree, different shells don't use each other's cache
    # and don't overwrite it.
    #
    # ‼️ The recipe is a digest of the WHOLE text of the library, not of a list of "functions the
    # stored data depends on": one day someone would forget to extend such a list, and a new version
    # would answer with what was computed the old way. The price is one full read after any edit, even
    # an edit of a comment.
    #
    # ‼️ We take the text from the LOADED code, not from disk: an update changes the file under a hook
    # that's already running, and that one would put records of the old shape under the new one's name.
    #
    # Culture and time zone are hidden inputs of the same computation: repeated names are weeded out by
    # the run's culture, and a name that looks like a time with a zone is turned into local time by the
    # JSON parser.
    $ast = ${function:Get-Claims}.Ast
    while ($ast.Parent) { $ast = $ast.Parent }
    $said = @(
        Get-ClaimCacheMark
        [string]$PSVersionTable.PSVersion
        [cultureinfo]::CurrentCulture.Name
        [System.TimeZoneInfo]::Local.Id
        $ast.Extent.Text
    ) -join "`n"
    return (Get-BytesDigest -Bytes ([System.Text.Encoding]::UTF8.GetBytes($said))).Substring(0, 16)
}

function Get-ClaimCacheShape {
    # The shape of one WHOLE cache record: which fields, in what order, of what kind each — and nothing
    # beyond that.
    #
    # ‼️ A correct digest says nothing about the shape of a record, and the shell doesn't stumble on a
    # missing field — it answers with emptiness: a released claim without the closed-ness flag would
    # read as open. In a trial build a file of an earlier shape with a correct digest was once accepted
    # — and the commit guard went silent. So the shape is checked before records are believed, and on
    # every record.
    #
    # With one pattern over the text, not by walking the parsed fields: on a thousand records a walk by
    # the shell's means would eat up what the cache exists for. The claim's own text stands last, and
    # we find its end by the brackets — otherwise an extra field behind it would pass for its
    # continuation.
    $text = '"(?>[^"\\]+|\\.)*"'
    $list = "\[(?:$text(?:, ?$text)*)?\]"
    $claim = '\{(?>[^"{}\[\]]+|"(?>[^"\\]+|\\.)*"|(?<deep>[{\[])|(?<-deep>[}\]]))*(?(deep)(?!))\}'
    $fields = @(
        "`"Name`": ?$text"
        "`"Stamp`": ?$text"
        "`"WaveKey`": ?$text"
        "`"StreamKey`": ?$text"
        "`"FolderKey`": ?$text"
        "`"Current`": ?$list"
        "`"Remembered`": ?$list"
        "`"State`": ?$text"
        '"Closed": ?(?:true|false)'
        "`"Record`": ?$claim"
    )
    return "\A\{$($fields -join ', ?')\}\z"
}

function Get-ClaimCacheLine {
    param([string]$Name, [string]$Stamp, [string]$Text, $Fields)
    # The cache line for one claim; empty — it mustn't be remembered.
    #
    # What's stored is the claim's TEXT, not the parsed and reassembled form: a reassembled one would
    # differ in how dates and numbers look. It's later parsed by the same parser as the file, and the
    # answer comes out the same down to the last type.
    #
    # ‼️ Only strict JSON with one object on top. The shell's parser forgives more — comments, trailing
    # commas — while here the text goes onto one line, and an "up to the end of the line" comment would
    # eat everything after it. In strict JSON a line break only ever stands BETWEEN words and folds
    # into a space without consequences.
    $document = $null
    try {
        $document = [System.Text.Json.JsonDocument]::Parse($Text)
        if ($document.RootElement.ValueKind -ne [System.Text.Json.JsonValueKind]::Object) { return '' }
    } catch {
        return ''
    } finally {
        if ($document) { $document.Dispose() }
    }
    # Characters outside ASCII go as codes: half of a composite character that ended up alone in a name
    # doesn't go into a file otherwise, and the name would come back from the cache different.
    $counted = [ordered]@{
        Name       = $Name
        Stamp      = $Stamp
        WaveKey    = $Fields.WaveKey
        StreamKey  = $Fields.StreamKey
        FolderKey  = $Fields.FolderKey
        Current    = $Fields.Current
        Remembered = $Fields.Remembered
        State      = $Fields.State
        Closed     = $Fields.Closed
    } | ConvertTo-Json -Compress -EscapeHandling EscapeNonAscii
    # ‼️ Spaces and line breaks at the edges are cut off: the shape check expects the braces side by
    # side, and one line that fails it cancels the whole file — and nobody would have a cache, silently
    # and on every read.
    return "$($counted -replace '\}\z', ''),`"Record`":$($Text.Trim() -replace '[\r\n]\s*', ' ')}"
}

function Open-ClaimCacheFile {
    param([string]$Path)
    # We open without keeping a neighbour from replacing the file with their own. Busy — we try twice
    # more: it's held for fractions of a second, and there's no point waiting longer — without the
    # cache the reader manages on its own.
    for ($try = 1; $true; $try++) {
        try {
            return [System.IO.File]::Open($Path, 'Open', 'Read', 'ReadWrite, Delete')
        } catch {
            if ($try -ge 3) { throw }
            Start-Sleep -Milliseconds 30
        }
    }
}

function Open-ClaimCache {
    param([string]$Dir, [string]$Prefix, $Files, [datetime]$Moment, [long]$Began)
    # The cache for this read: which records are good right now and what of the freshly read may be
    # remembered. Never fails.
    #
    # We judge validity for the whole listing AT ONCE, not as the reading goes: what's half done is set
    # aside into the same file, and good records the reading hasn't reached yet would be lost from it.
    $cache = [pscustomobject]@{
        # The cache file and the start of its first line; empty — this read has no cache at all.
        Path     = ''
        Head     = ''
        # The first line of the file as this read saw or left it: by it we know whether a neighbour has
        # put their own file there since.
        Seen     = ''
        # Claim file name → the signs it's recognized by next time. Only for those that may be
        # remembered.
        Stamps   = [hashtable]::new([System.StringComparer]::Ordinal)
        # Claim file name → the ready registry record.
        Ready    = @{}
        # The file's records and their lines, place for place: the good ones go into the new file as is.
        Items    = @()
        Lines    = @()
        # The lines of the freshly read and how many of them aren't saved yet.
        Fresh    = @()
        Unsaved  = 0
        # What the time until the next save is counted from.
        Since    = $Began
        # The folders git knows about. Asked once per read and only when there is at least one claim in
        # the registry.
        GitNamed = $null
    }
    # A registry holding no more claims than the threshold can never get a file: that many freshly
    # read ones don't write it. We leave BEFORE the signs and the recipe: the recipe is a digest of the
    # whole library text, and a small project would pay for it on every move and get nothing. A file
    # left over from times when there were more claims isn't looked at here either: three dozen claims
    # can be opened without it.
    if ($Files.Count -le (Get-ClaimCacheRewriteCount)) { return $cache }
    try {
        # A folder next to the registry, as with the tabs. ‼️ Not inside the registry: earlier versions
        # list `*.json` there, and any slip with a name would become a broken claim to them.
        $parent = [System.IO.Path]::GetDirectoryName($Dir.TrimEnd('/', '\'))
        if (-not $parent) { return $cache }
        $settled = $Moment.AddSeconds(-(Get-ClaimCacheSettleSeconds)).Ticks
        foreach ($file in $Files) {
            $written = $file.LastWriteTimeUtc.Ticks
            $created = $file.CreationTimeUtc.Ticks
            # A link isn't remembered: the listing speaks of the link itself, and an edit of the file
            # behind it can't be seen from the listing.
            if ($written -lt $settled -and $created -lt $settled -and
                -not ($file.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
                $cache.Stamps[$file.Name] = "$($file.Length):${written}:${created}:$([int]$file.Attributes)"
            }
        }
        $recipe = Get-ClaimCacheRecipe
        $cache.Head = "$(Get-ClaimCacheMark) 1 $recipe"
        $cache.Path = [System.IO.Path]::Combine($parent, 'streams-cache', "claims-$recipe.txt")
    } catch {
        return $cache
    }
    try {
        if (-not [System.IO.File]::Exists($cache.Path)) { return $cache }
        $stream = Open-ClaimCacheFile -Path $cache.Path
        try {
            $memory = [System.IO.MemoryStream]::new()
            $stream.CopyTo($memory)
            $bytes = $memory.ToArray()
        } finally {
            $stream.Dispose()
        }
        $whole = [System.Text.Encoding]::UTF8.GetString($bytes)
        $end = $whole.IndexOf([char]10)
        if ($end -lt 0) { return $cache }
        $cache.Seen = $whole.Substring(0, $end)
        if ($cache.Seen -cnotmatch "\A$($cache.Head) ([0-9]{1,9}) ([0-9a-f]{64})\z") { return $cache }
        $count = [int]$Matches[1]
        $digest = $Matches[2]
        # The first line holds only ASCII characters, so it ends at the same place in bytes as in text.
        if ((Get-BytesDigest -Bytes $bytes -From ($end + 1)) -cne $digest) { return $cache }
        $lines = $whole.Substring($end + 1) -split "\n"
        if ($lines.Count -ne $count) { return $cache }
        if (@($lines -cnotmatch (Get-ClaimCacheShape)).Count -gt 0) { return $cache }
        $items = ("{`"All`":[$($lines -join ',')]}" | ConvertFrom-Json).All
        $known = [hashtable]::new([System.StringComparer]::Ordinal)
        foreach ($item in $items) { $known[$item.Name] = $item }
        if ($known.Count -ne $count) { return $cache }
        $ready = [hashtable]::new([System.StringComparer]::Ordinal)
        foreach ($file in $Files) {
            $name = $file.Name
            $item = $known[$name]
            if ($null -eq $item -or $item.Stamp -cne $cache.Stamps[$name]) { continue }
            if ($null -eq $cache.GitNamed) { $cache.GitNamed = Get-GitNamedFolders }
            $ready[$name] = New-ClaimEntry -File "$Prefix$name" -Record $item.Record -Fields $item `
                -GitNamed $cache.GitNamed
        }
        $cache.Items = $items
        $cache.Lines = $lines
        $cache.Ready = $ready
    } catch {
        # A stumble amid records already accepted is the same trouble as a file that didn't read: we
        # believe none of them.
        $cache.Ready = @{}
    }
    return $cache
}

function Test-ClaimCacheYields {
    param($Cache, [int]$Count)
    # Whether to give way to the file lying there now. Only what's half done asks: a neighbour may have
    # read to the end meanwhile, and their file is fuller than ours.
    #
    # ‼️ A file this read opened itself doesn't count as a neighbour's, however many records it
    # promises: after all the times changed at once it's big and wholly useless, and were we to give
    # way to it, what's done would never get set aside.
    if (-not [System.IO.File]::Exists($Cache.Path)) { return $false }
    $reader = [System.IO.StreamReader]::new((Open-ClaimCacheFile -Path $Cache.Path))
    try { $first = $reader.ReadLine() } finally { $reader.Dispose() }
    if ($first -ceq $Cache.Seen) { return $false }
    return ($first -cmatch "\A$($Cache.Head) ([0-9]{1,9}) [0-9a-f]{64}\z" -and [int]$Matches[1] -ge $Count)
}

function Save-ClaimCache {
    param($Cache, [switch]$Midway)
    # Puts into the file everything known to be good: the accepted records and the freshly read ones.
    # Didn't work — we keep quiet: the next read will try again, and this one's answer no longer
    # depends on the file.
    #
    # We write alongside and move into place: a reader sees the old file or the new one, never half.
    # There's deliberately no lock — a hook would wait for it inside its own time limit. Each one writes
    # a good file whole, the last one stays, and what a neighbour lost costs a few extra reads.
    $side = "$($Cache.Path).tmp-$PID"
    try {
        $lines = @(
            for ($i = 0; $i -lt $Cache.Items.Count; $i++) {
                if ($null -ne $Cache.Ready[$Cache.Items[$i].Name]) { $Cache.Lines[$i] }
            }
            $Cache.Fresh
        )
        if ($Midway -and (Test-ClaimCacheYields -Cache $Cache -Count $lines.Count)) { return }
        $body = [System.Text.Encoding]::UTF8.GetBytes(($lines -join "`n"))
        $first = "$($Cache.Head) $($lines.Count) $(Get-BytesDigest -Bytes $body)"
        $head = [System.Text.Encoding]::UTF8.GetBytes("$first`n")
        $folder = [System.IO.Path]::GetDirectoryName($Cache.Path)
        $null = [System.IO.Directory]::CreateDirectory($folder)
        $stream = [System.IO.File]::Open($side, 'Create', 'Write', 'None')
        try {
            $stream.Write($head, 0, $head.Length)
            $stream.Write($body, 0, $body.Length)
        } finally {
            $stream.Dispose()
        }
        for ($try = 1; $true; $try++) {
            try {
                [System.IO.File]::Move($side, $Cache.Path, $true)
                break
            } catch {
                if ($try -ge 3) { throw }
                Start-Sleep -Milliseconds 30
            }
        }
        $Cache.Seen = $first
        $Cache.Unsaved = 0
        Remove-StaleClaimCaches -Dir $folder
    } catch {
        try { [System.IO.File]::Delete($side) } catch { $null = $_ }
    } finally {
        # After a failure too: trying on every following claim would cost more than the read itself.
        $Cache.Since = [System.Environment]::TickCount64
    }
}

function Remove-StaleClaimCaches {
    param([string]$Dir)
    # Cleanup of caches nobody uses. Silent on any failure.
    #
    # ‼️ Deletion is irreversible, so only what's RECOGNIZED as our own gets deleted, as with the tabs
    # (`Remove-StaleTabRecords`): the folder turned out to be a link or a folder junction — no cleanup
    # at all; a cache — only if its first line starts with our mark; the leftover of a write cut off
    # between "wrote alongside" and "moved" may carry no mark and is recognized by the exact shape of
    # its name. Such a file lives for an instant, and after a day it's certainly abandoned.
    try {
        $folder = [System.IO.DirectoryInfo]::new($Dir)
        if (($folder.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -or $folder.LinkTarget) {
            return
        }
        $now = [datetime]::UtcNow
        $stale = $now.AddDays(-(Get-ClaimCacheKeepDays))
        $torn = $now.AddDays(-1)
        foreach ($file in $folder.GetFiles('claims-*')) {
            try {
                if ($file.Name -cmatch '\Aclaims-[0-9a-f]{16}\.txt\.tmp-[0-9]+\z') {
                    if ($file.LastWriteTimeUtc -lt $torn) { $file.Delete() }
                    continue
                }
                if ($file.LastWriteTimeUtc -ge $stale) { continue }
                if ($file.Name -cnotmatch '\Aclaims-[0-9a-f]{16}\.txt\z') { continue }
                $reader = [System.IO.StreamReader]::new((Open-ClaimCacheFile -Path $file.FullName))
                try { $first = $reader.ReadLine() } finally { $reader.Dispose() }
                if ($first -cmatch "\A$(Get-ClaimCacheMark) ") { $file.Delete() }
            } catch {
                continue
            }
        }
    } catch {
        return
    }
}

function Add-ClaimToCache {
    param($Cache, [string]$Name, [string]$Text, $Fields)
    # Remembers a freshly read one, and in a long read also sets aside what's done. Never fails: this
    # read's answer no longer depends on the cache here.
    #
    # ‼️ We set aside as we go, not only at the end. A full read costs more than a hook's time limit: a
    # cut-off one would leave nothing behind, the next would be cut off at the same place — and so on
    # until the first calm minute, that is, the hooks would stay silent exactly when they're needed.
    try {
        $line = Get-ClaimCacheLine -Name $Name -Stamp $Cache.Stamps[$Name] -Text $Text -Fields $Fields
        if (-not $line) { return }
        $Cache.Fresh += $line
        $Cache.Unsaved++
        if ($Cache.Unsaved -gt (Get-ClaimCacheRewriteCount) -and
            [System.Environment]::TickCount64 - $Cache.Since -ge 1000 * (Get-ClaimCacheSaveSeconds)) {
            Save-ClaimCache -Cache $Cache -Midway
        }
    } catch {
        $null = $_
    }
}

function Read-ClaimEntries {
    param($Files, [string]$Prefix, $Cache, [switch]$Strict)
    # Registry records in the order of the listing: the unchanged ones from the cache, the rest from
    # their own files.
    foreach ($info in $Files) {
        $name = $info.Name
        $ready = $Cache.Ready[$name]
        if ($null -ne $ready) {
            $ready
            continue
        }
        $file = "$Prefix$name"
        $read = Read-ClaimRecord -Path $file -Strict:$Strict
        # ‼️ For the strict reader, ANY outcome besides "read it" is a refusal out loud. To whoever
        # is choosing a number or looking up a task's owner, "file busy" and "file broken" are the
        # same thing: the file is right there, but the stream vanishes from the list. Before, only
        # the first one refused out loud, while the second passed silently — and an empty file, one
        # truncated midway, or one left by a different version of the toolkit gave TWO STREAMS THE
        # SAME ADDRESS without a single warning (reproduced across all four kinds of corruption).
        #
        # No point retrying on a broken file — it's broken for good; but staying quiet is even less
        # of an option — unlike busy, this won't fix itself.
        if ($Strict -and $read.State -eq 'unreadable') {
            throw "couldn't read a neighbour's claim ($file), and choosing a stream number blind isn't an option — it would collide with a neighbour's. Reason: $($read.Reason). Try again in a few seconds."
        }
        if ($Strict -and $read.State -eq 'broken') {
            throw "a neighbour's claim is broken and won't parse ($file) — while it stays this way its stream is invisible, and its number would get handed out a second time. Reason: $($read.Reason). Remove the file or fix it."
        }
        $record = $read.Record
        if (-not $record) { continue }
        if ($null -eq $Cache.GitNamed) { $Cache.GitNamed = Get-GitNamedFolders }
        $fields = Get-ClaimTextFields -Claim $record -GitNamed $Cache.GitNamed
        New-ClaimEntry -File $file -Record $record -Fields $fields -GitNamed $Cache.GitNamed
        if ($Cache.Path -and $null -ne $Cache.Stamps[$name]) {
            Add-ClaimToCache -Cache $Cache -Name $name -Text $read.Text -Fields $fields
        }
    }
    if ($Cache.Unsaved -gt (Get-ClaimCacheRewriteCount)) { Save-ClaimCache -Cache $Cache }
}

function Complete-ClaimList {
    param($Entries)
    # What can only be decided over the WHOLE registry at once: takeovers, names and ordering. None of
    # it is in the cache: the answer depends on neighbouring claims, not on one's own.
    #
    # ‼️ Names are handed out in a SECOND pass, once the whole registry is assembled: which stream a
    # name answers to depends on whether anyone else carries or remembers it too. That question
    # can't be settled one claim at a time, and a wrong answer to it hands the same finding to two
    # streams at once.
    #
    # ‼️ The ordering is FULL: wave, number, announce time, tree path. Two records on one address don't
    # happen in a healthy registry, but the change ships onto a dirty one — and there wave-and-number
    # weren't enough, and the order of two such records was settled by the directory listing.
    # Everything else followed from that: display served them up one way one run and another the
    # next, and a human couldn't compare two runs by eye. The key's tail is the same one that settles
    # a dispute over a number (`Get-ClaimOrder`) — otherwise display and dispute resolution would
    # name different records as the elder.
    # ‼️ Address takeovers are parsed BEFORE names are handed out: a silenced record loses its right to
    # answer to names along with its address, and handing out names looks at the closed-ness flag.
    # Swap the passes and the losing session would take the branch name away from the address's new
    # owner.
    #
    # The ordering keys are laid out beforehand and we sort by ready values: a code block per key of
    # every record cost more than the sorting itself. The announce time is the same as in
    # `Get-ClaimOrder`: almost always it's already parsed into a date, and there's no need to ask for
    # it. The tree path there is the folder key, and the record has it ready.
    $rows = foreach ($entry in (Resolve-ClaimNames -Entries (Set-ClaimSupersessions -Entries $Entries))) {
        $when = $entry.Record.claimed_at
        if ($when -isnot [datetime]) { $when = (Get-ClaimOrder -Claim $entry.Record).When }
        [pscustomobject]@{
            Wave   = $entry.WaveKey
            Stream = $entry.StreamKey
            When   = $when
            Path   = $entry.FolderKey
            Entry  = $entry
        }
    }
    return @(foreach ($row in ($rows | Sort-Object -Property Wave, Stream, When, Path)) { $row.Entry })
}

function Get-Claims {
    param([string]$Dir, [switch]$Strict)
    # The whole registry, with computed state. Ordered by wave and stream number, so display doesn't
    # jump around from run to run.
    #
    # ‼️ `-Strict` is for whoever uses this list to CHOOSE A STREAM NUMBER, look up a task's owner, or
    # decide a finding's fate. It cannot afford to miss a neighbour: a skipped claim gives two streams
    # the same address, an answer of "nobody took this task," and a finding accepted by an already-
    # released stream — all silently and permanently. Tolerant readers (the delivery hook on every
    # move, board display) stay quiet and work with what they got: there, a miss costs one invisible
    # line, not an address.
    #
    # We do NOT check whether the folder exists separately: an existence check answers "no" in cases
    # where it's really "not visible," and that's exactly the substitution every hole of this class
    # rested on. The listing answers instead — it tells "no folder" apart from "couldn't check."
    $began = [System.Environment]::TickCount64
    # ‼️ The moment is taken BEFORE the listing: a claim rewritten during it must count as written just
    # now.
    $moment = [datetime]::UtcNow
    $files = @(Get-ClaimFiles -Dir $Dir -Strict:$Strict)
    # A claim's path is put together as a string, exactly the way one's own claim's name calls it
    # (`Get-ClaimPath`).
    $prefix = [System.IO.Path]::Combine($Dir, ' ').TrimEnd(' ')
    $cache = Open-ClaimCache -Dir $Dir -Prefix $prefix -Files $files -Moment $moment -Began $began
    $entries = @(Read-ClaimEntries -Files $files -Prefix $prefix -Cache $cache -Strict:$Strict)
    if ($cache.Ready.Count -gt 0) {
        # The last barrier. The shape of every cache record is already checked, but should the common
        # passes stumble on even one, the exception would go out to the hooks, and they'd keep silent.
        # We start over without the cache: if the trouble was in the claims themselves, the same
        # stumble comes out from there, as it did before.
        try {
            return @(Complete-ClaimList -Entries $entries)
        } catch {
            $cache.Ready = @{}
            $cache.Fresh = @()
            $cache.Unsaved = 0
        }
        $entries = @(Read-ClaimEntries -Files $files -Prefix $prefix -Cache $cache -Strict:$Strict)
    }
    return @(Complete-ClaimList -Entries $entries)
}

function Find-Claims {
    param($Claims, [string]$Raw)
    # Who a finding is addressed to. First try it as "wave/stream" — that's the main form of
    # address, because that's how the stream is named in the plan; failing that, as a branch or
    # folder name.
    $address = Get-StreamAddress -Raw $Raw
    if ($address) {
        return @($Claims | Where-Object {
                $_.WaveKey -eq $address.Wave -and $_.StreamKey -eq $address.Stream
            })
    }
    $key = Get-StreamKey -Raw $Raw
    if (-not $key) { return @() }
    return @($Claims | Where-Object { $key -in $_.Keys })
}

function Get-CurrentClaim {
    param([string]$Dir, [switch]$Strict)
    # ‼️ `-Strict` is for whoever needs "no claim" and "the file happens to be busy right now" to
    # mean different things. Releasing a stream against a busy file would answer "this session has
    # no claim — nothing to release," and the session would close without releasing: neighbours would
    # go on addressing findings to a stream that, as far as they know, is still alive. Same root
    # cause as choosing a number — a single read attempt and emptiness standing in for the truth.
    #
    # The key is the worktree ROOT, not the current folder: otherwise a session that has stepped into
    # a subfolder looks for its claim somewhere other than where it put it, and gets an emptiness
    # indistinguishable from "there is no claim".
    $path = Get-ClaimPath -Dir $Dir -TreePath (Get-TreeRoot)
    $read = Read-ClaimRecord -Path $path -Strict:$Strict
    if ($Strict -and $read.State -eq 'unreadable') {
        throw "couldn't read this session's claim ($($read.Reason)) — releasing the stream blind isn't an option, or it would stay listed as yours. Try again in a few seconds."
    }
    # ‼️ Broken is a refusal too. Otherwise the owner of a broken claim is invisible TO THEMSELVES:
    # release answers "this session has no claim, nothing to release" and succeeds, the session
    # closes, and neighbours keep addressing findings to a stream they believe is alive.
    if ($Strict -and $read.State -eq 'broken') {
        # ‼️ Name the path IN FULL, and give a way out that actually works. Before, the refusal
        # didn't name the file at all and suggested announcing again — and announcing reads the
        # whole registry strictly, hits the same file, and refuses too. A human would read their own
        # refusal and have no way out of it.
        throw "this session's claim is broken and won't parse ($path) — while it stays this way the stream is invisible, both to neighbours and to you. Reason: $($read.Reason). Remove this file, then announce again."
    }
    return $read.Record
}

function Find-ClaimByWorktree {
    param($Claims, [string[]]$Paths)
    # The second route to ONE'S OWN claim — by an exact match on the worktree folder recorded in it.
    #
    # Why. A claim file's name is derived from the path, and claims filed by a PREVIOUS version from
    # a subfolder of the tree sit under that subfolder's key. They aren't found by the canonical key
    # (the tree root), and release would answer "nothing to release" with a success code — that is,
    # it would orphan exactly the streams this change is being made for.
    #
    # ‼️ This is READING, not migration: not a single file is created or deleted, and a record found is
    # edited in place. And the match is EXACT only — not "starts with", not "sits inside": otherwise
    # a session would take over the claim of a neighbouring tree nested in its folder.
    if (-not $Claims) { return $null }
    $wanted = @($Paths | ForEach-Object { Get-FolderKey -Path $_ } |
            Where-Object { $_ } | Select-Object -Unique)
    if ($wanted.Count -eq 0) { return $null }
    $mine = @(foreach ($entry in @($Claims)) {
            if (($entry.FolderKey ?? (Get-FolderKey -Path $entry.Record.worktree)) -in $wanted) { $entry }
        })
    # We ask for open-ness with the SINGLE flag: a superseded record looks open in its own file (its
    # file is never touched), and were we to read the field directly, a session whose address was
    # taken would treat it as its own live claim — releasing it and closing other people's findings
    # by it.
    $open = @($mine | Where-Object { -not $_.Closed })
    # Two open claims on one folder don't happen, by the registry's rule. Should it happen anyway —
    # choosing for the human isn't allowed: we'd release one at random while the other went on
    # keeping the address alive.
    if ($open.Count -gt 1) {
        $names = @($open | ForEach-Object { $_.File }) -join ', '
        throw "there are $($open.Count) open claims on this worktree folder in the registry at once ($names) — which of them to release is not the mechanism's call. Remove the spare one and try again."
    }
    if ($open.Count -eq 1) { return $open[0] }
    if ($mine.Count -eq 1) { return $mine[0] }
    return $null
}

function Get-ClaimEntry {
    param($Claims, $Claim, [string]$Path)
    # The PARSED registry record matching this claim. Needed where all we have is the claim file
    # itself while the question is about state: a takeover lives not in the file but in the registry
    # as a whole, and a session will never learn of it from its own file.
    #
    # We look by file first (that's exact even where the claim sits under a non-canonical name), then
    # by the recorded worktree folder.
    if (-not $Claims) { return $null }
    if ($Path) {
        # First the path AS IS: the directory listing and one's own claim's name put it together the same
        # way, and there's usually no need to normalize the path of every registry record. Letter case
        # isn't told apart here, as the comparison by normalized path below doesn't either: of two files
        # differing only in case, both will name the same one — the first in registry order.
        foreach ($entry in @($Claims)) {
            if ($entry.File -eq $Path) { return $entry }
        }
        $wanted = Get-FolderKey -Path $Path
        foreach ($entry in @($Claims)) {
            if ((Get-FolderKey -Path $entry.File) -eq $wanted) { return $entry }
        }
    }
    if ($Claim -and $Claim.worktree) {
        $here = Get-FolderKey -Path $Claim.worktree
        # An open one is preferred: in a reused folder a released record sits alongside.
        $mine = @(foreach ($entry in @($Claims)) {
                if (($entry.FolderKey ?? (Get-FolderKey -Path $entry.Record.worktree)) -eq $here) { $entry }
            })
        $open = @($mine | Where-Object { -not $_.Closed })
        if ($open.Count -eq 1) { return $open[0] }
        if ($mine.Count -eq 1) { return $mine[0] }
    }
    return $null
}

function Test-ClaimClosed {
    param($Claims, $Claim, [string]$Path)
    # Is the record closed — ONE answer for the whole toolkit. Released-ness is visible in the file
    # itself, a takeover only in the parsed registry; so we ask for both, and the registry isn't
    # required: without it we answer exactly as before (released or not).
    if ($Claim -and [string]$Claim.state -eq 'released') { return $true }
    $entry = Get-ClaimEntry -Claims $Claims -Claim $Claim -Path $Path
    if (-not $entry) { return $false }
    return [bool]$entry.Closed
}

function Get-RegistryLockPath {
    param([string]$Dir)
    # The lock lives INSIDE the claim registry itself: it guards exactly that, and travels with it
    # (tests supply their own board — the registry and the lock follow it automatically).
    #
    # ‼️ The name deliberately doesn't end in `.json`: claim listing reads by that pattern, and the
    # lock would show up in it as a ghost stream — no wave, no number, yet still taking a slot in the
    # neighbour list and the wave's stream count.
    #
    # Joined with plain string ops: joining paths through the shell dies outright on a missing drive.
    return [System.IO.Path]::Combine($Dir, '.claim.lock')
}

function Get-RegistryLockWaitSeconds {
    # How long we wait for a neighbour's lock in total before moving on without it (saying so out
    # loud). The critical section is a few folder reads and writing one file — a fraction of a
    # second — so even a dozen sessions announcing at once fit within the limit with room to spare.
    return 30
}

function Get-RegistryLockSpeakAfterSeconds {
    # After this long, a silent wait starts to look like the tool hanging: a human is waiting on a
    # response to their command and, seeing nothing, starts hammering the keyboard.
    return 2
}

function Get-PathState {
    param([string]$Path)
    # What sits at a path: `container` — a folder, `leaf` — a file, `none` — nothing, `unknown` —
    # couldn't tell. Its own function, because the path check itself CAN THROW: on a missing drive
    # it doesn't answer "no", it throws an error, and under strict shell mode that error used to leak
    # the tool a raw English message about a drive that doesn't exist.
    # ‼️ We ask the system ONE question, not two in a row. The world changes between two answers:
    # sessions of a wave create the registry folder at the same moment, and if a neighbour managed to
    # create it between the question "is this a folder?" and the question "does it exist at all?",
    # the result was a confident but FALSE "there's a file here, not a folder." What was dangerous
    # wasn't the wrong answer itself, but the advice built on it: it pointed to deleting the folder
    # where neighbours' claims live. Under load, the lie showed up on every fifth run.
    #
    # A path's properties come from a single system answer: has a folder — it's a folder; exists
    # without the folder flag — it's a file; doesn't exist at all — its own kind of failure says so.
    try {
        $attributes = [System.IO.File]::GetAttributes($Path)
        $kind = if ($attributes -band [System.IO.FileAttributes]::Directory) { 'container' } else { 'leaf' }
        return [pscustomobject]@{ Kind = $kind; Reason = '' }
    } catch {
        if (Test-MissingPathFailure -Failure $_) {
            return [pscustomobject]@{ Kind = 'none'; Reason = '' }
        }
        return [pscustomobject]@{ Kind = 'unknown'; Reason = (Get-FailureReason -Failure $_) }
    }
}

function Test-PathReachable {
    param([string]$Path)
    # Is the path alive at all: is there at least one existing folder somewhere above it. Needed to
    # tell "the registry doesn't exist yet" (normal: the first session to announce creates it) apart
    # from "the path doesn't exist at all" (a dropped drive or network share) — the system answers
    # both cases with the exact same failure.
    #
    # This check only lies toward "no," and that's the safe direction: doubt leads to a refusal out
    # loud, not a quiet "there are no claims."
    $current = [System.IO.Path]::GetDirectoryName($Path)
    while ($current) {
        if ((Get-PathState -Path $current).Kind -eq 'container') { return $true }
        $parent = [System.IO.Path]::GetDirectoryName($current)
        if ($parent -eq $current) { break }
        $current = $parent
    }
    return $false
}

function Get-BlockingAncestor {
    param([string]$Path)
    # The nearest ancestor of the path that exists and is NOT a folder. Needed for exactly one
    # honest refusal: when a file occupies the board's folder, the registry folder can't be created,
    # but the file above it up the path is to blame, not the registry itself — and that's the one
    # that needs naming, or a human has nothing to go look for.
    # The path is cut with plain string ops, not shell parsing: that dies on a missing drive, and
    # here is exactly where we're figuring out what's wrong with the path.
    $current = [System.IO.Path]::GetDirectoryName($Path)
    while ($current) {
        $state = Get-PathState -Path $current
        if ($state.Kind -eq 'container') { return '' }
        if ($state.Kind -eq 'leaf') { return $current }
        if ($state.Kind -eq 'unknown') { return '' }
        $parent = [System.IO.Path]::GetDirectoryName($current)
        if ($parent -eq $current) { break }
        $current = $parent
    }
    return ''
}

function Assert-RegistryDir {
    param([string]$Dir)
    # The registry folder must actually BE a folder, and that needs saying right away — in plain
    # words, with the real reason.
    #
    # ‼️ Three traps live here, and all three have fired for real.
    #
    # First: the "does this path exist" check answers "yes" for a file too, and `New-Item -ItemType
    # Directory -Force` on top of a file quietly does nothing and reports success. From there, the
    # lock would honestly wait half a minute, print a scary "lock wasn't released, the neighbouring
    # session must have crashed" — and still fail one line down, while writing the claim.
    #
    # Second: judge by the OUTCOME, not by two separate probes ("no folder" + "path busy" =
    # "there's a file there"). Probe-then-probe is a race: sessions of a wave create the registry
    # folder at the same moment, and a neighbour can create it between the two probes. The very first
    # session would accuse its neighbour of putting a file where the folder should be, and announcing
    # would fail with a confident but false refusal.
    #
    # Third: a silent success report left the refusal WITHOUT a reason — "reason unknown" — even
    # though the reason is known and nameable: the path is blocked by a file further up the tree.
    # And on a missing drive, things never even got this far: the path check itself threw first.
    $state = Get-PathState -Path $Dir
    if ($state.Kind -eq 'container') { return }
    if ($state.Kind -eq 'leaf') {
        throw "the path meant for the claims folder is occupied: there's a file there, not a folder ($Dir). While it stays there, no session can announce — take a look at what it is and clear the path"
    }
    if ($state.Kind -eq 'unknown') {
        throw "couldn't check the claims folder ($Dir). Reason: $($state.Reason)"
    }
    $reason = ''
    try {
        New-Item -ItemType Directory -Path $Dir -Force -ErrorAction Stop | Out-Null
    } catch {
        # A neighbour might have created the folder at the very same instant — that's not a failure,
        # it's business as usual; we judge below, by the outcome. But we keep the reason: if it
        # didn't work out, the human needs THAT reason, not our guess.
        $reason = Get-FailureReason -Failure $_
    }
    $state = Get-PathState -Path $Dir
    if ($state.Kind -eq 'container') { return }
    if ($state.Kind -eq 'leaf') {
        throw "the path meant for the claims folder is occupied: there's a file there, not a folder ($Dir). While it stays there, no session can announce — take a look at what it is and clear the path"
    }
    if ($state.Kind -eq 'unknown') {
        throw "couldn't check the claims folder ($Dir). Reason: $($state.Reason)"
    }
    # No folder, and creating it didn't report any trouble. So we look further up the path — most
    # often there's a file there.
    $blocking = Get-BlockingAncestor -Path $Dir
    if ($blocking) {
        throw "the path to the claims folder is blocked by a file ($blocking) — remove or rename it, or no session will be able to announce"
    }
    if (-not $reason) { $reason = 'creating the folder reported no trouble, but the folder is not there' }
    throw "couldn't set up the claims folder ($Dir). Reason: $reason"
}

function Enter-RegistryLock {
    param([string]$Dir)
    # A cross-process lock on CHOOSING A STREAM NUMBER. Returns an open file handle for the lock —
    # hand it back to `Exit-RegistryLock` later; $null means "couldn't take the lock."
    #
    # ‼️ What it protects against (without this, it'll get "cleaned up" as dead weight). Choosing a
    # number reads a snapshot of the whole registry, and without a lock that isn't atomic. Six
    # sessions opened at once: all read the still-empty registry and take number 1; in the
    # dispute-resolution loop, two of them count the next free number from the very same snapshot at
    # the same time — and both take 2; whichever re-reads the registry before the other manages to
    # write its own shift never sees its rival and exits the loop with number 2, while the other,
    # comparing itself to the "elder," also stays at 2. Retrying doesn't save this: sessions exit the
    # loop based on a STALE snapshot. Under the lock, the second session reads a registry that
    # already has the first one's claim recorded, and the numbers diverge properly.
    #
    # The lock is a HELD FILE HANDLE, opened with no shared access. Not a named mutex (the toolkit
    # gets dropped into any project, and cross-process mutexes don't work outside Windows) and not
    # "the file exists, so it's taken."
    #
    # ‼️ Why not go by whether the file exists — this is the crux of it. Then a crashed session
    # leaves the file behind, and to keep the board from locking up forever you'd need a staleness
    # threshold and a takeover. And a takeover can't be made safe with off-the-shelf means: the
    # decision "the lock is stale, I'm taking it" is made based on ONE file state, while a DIFFERENT
    # one gets taken away — the holder may have already left, a neighbour may have already set a fresh
    # lock, and that's the one taken away while the neighbour is working inside it. Verified on a rig
    # with eight processes: double entry gets caught. A held handle has none of this problem at all —
    # the system closes it itself when the process dies, and the lock frees up at that very instant
    # (verified by killing the holder: the next one got in immediately, no need to wait out a
    # threshold).
    #
    # ‼️ The lock file is NEVER deleted — not on exit, not during cleanup. The handle holds the lock,
    # not the file — delete it, and a second process would create the file anew and take the lock on
    # the NEW file, while the first one still holds the old one. Both would end up inside at once. An
    # empty file in the registry folder is a trivial price, and it doesn't show up in claim listings
    # (see the name, above).
    #
    # ‼️ How reliable this actually is — honestly, with no promises made. On Windows, mutual
    # exclusion between processes is enforced by the OS itself, and this has been verified in
    # practice here. On other systems, .NET fakes shared access with advisory kernel locks, and
    # those don't work everywhere: some network filesystems don't support them at all, and they can
    # be turned off by a runtime setting. There's no way to test this on the development machine.
    #
    # The mutual-exclusion rig in the test suite catches this class of breakage, but it can't be
    # relied on as a guarantee: it only runs where THIS repository's tests get run — on one machine.
    # A toolkit dropped into someone else's project doesn't run tests and doesn't need Python.
    #
    # Hence the rule for whoever carries this toolkit onward: the claim registry must live on an
    # ordinary local disk. If it ends up on a network share, run the mutual-exclusion rig there
    # before trusting the lock to work.

    # ‼️ The lock does NOT allow re-entry: a second attempt by the same process gets rejected exactly
    # like a foreign one. There's no nested entry today, and none should be added: a session would
    # lock itself out, wait out the limit, and move on without the lock, printing a warning about a
    # stuck neighbour that doesn't exist. If nested entry is ever needed, pass the already-held handle
    # in — don't take the lock a second time.
    Assert-RegistryDir -Dir $Dir
    $path = Get-RegistryLockPath -Dir $Dir
    $started = Get-Date
    $deadline = $started.AddSeconds((Get-RegistryLockWaitSeconds))
    $spoke = $false
    while ($true) {
        try {
            $stream = [System.IO.File]::Open($path, 'OpenOrCreate', 'Write', 'None')
            try {
                # Who's holding it — for a human who peeks inside the file. None of the lock's actual
                # workings depend on this: the handle holds the lock, not what's written inside.
                $stream.SetLength(0)
                $note = [System.Text.Encoding]::UTF8.GetBytes(
                    "process $PID@$([System.Environment]::MachineName), taken $((Get-Date).ToString('s'))")
                $stream.Write($note, 0, $note.Length)
                $stream.Flush()
            } catch {
                # The note didn't get written — no big deal, the lock is already ours. No reason to
                # fail the announcement over it: nothing about how the lock works depends on this note.
            }
            if ($spoke) { [Console]::Out.WriteLine('The claim registry lock is free now — continuing the announcement.') }
            return $stream
        } catch {
            # ‼️ A contested lock and an unfixable obstacle look identical here — a failed file open —
            # but the fix is the opposite in each case: a contest should be waited out, an obstacle is
            # pointless to wait for (half a minute of waiting, a story about a neighbouring session,
            # and it still fails one line down, while writing the claim; before the lock existed, the
            # refusal here was instant and honest).
            #
            # We tell them apart by the kind of error: "file locked by another process" arrives as an
            # ordinary I/O error, while a bad path and missing permissions come as their own kinds
            # (verified). Trying "is the file still there" instead won't work — that check is
            # inherently racy — the holder can leave between the failure and the check, and an
            # ordinary contest gets mistaken for an obstacle.
            $failure = $_.Exception
            while ($failure.InnerException) { $failure = $failure.InnerException }
            #
            # ‼️ The directory check below is NOT the racy "is the file still there" check warned
            # about above, and the difference matters: a lock file may appear and vanish under a
            # normal contest, but a DIRECTORY never sits at the lock's path during normal work —
            # the lock is always a file. So a directory there is an obstacle, not a contest, in any
            # order of events. It is checked explicitly because the systems disagree about the
            # exception: Windows reports opening a directory as an access error (already hopeless
            # by the kind test), while Linux reports it as an ordinary I/O error — indistinguishable
            # from a neighbour holding the lock. Without this, a Linux session waits out the full
            # limit, blames a neighbour that does not exist, and then picks a number with no lock at
            # all. Caught by this repository's own CI, on Linux, where the development machine could
            # never have seen it.
            $hopeless = ($failure -isnot [System.IO.IOException]) -or
                ($failure -is [System.IO.DirectoryNotFoundException]) -or
                (Test-Path -LiteralPath $path -PathType Container)
            if ($hopeless) {
                throw "couldn't set up the claim registry lock ($path). Reason: $(Get-FailureReason -Failure $_)"
            }
        }
        if ((Get-Date) -ge $deadline) { return $null }
        if (-not $spoke -and ((Get-Date) - $started).TotalSeconds -ge (Get-RegistryLockSpeakAfterSeconds)) {
            # A silent wait reads to a human as the tool hanging. Write to the normal output stream,
            # not the error stream — in this tool, only refusals live there. And not through the
            # shell's regular output either — that would come back to the caller instead of the lock
            # handle.
            $spoke = $true
            [Console]::Out.WriteLine("Waiting for the claim registry lock: another session is announcing right now ($path). Will wait up to $(Get-RegistryLockWaitSeconds)s.")
        }
        # Randomized pause: an identical one would sync sessions into lockstep, and they'd keep
        # bumping into each other in unison.
        Start-Sleep -Milliseconds (20 + (Get-Random -Maximum 40))
    }
}

function Exit-RegistryLock {
    param($Handle)
    # Releasing the lock means closing the handle. The file stays put on purpose — see the write-up
    # in `Enter-RegistryLock`: deleting it would let a second process in.
    #
    # Stay silent on any failure: even if the handle fails to close here, the system will close it
    # when the process exits, and there's no reason to fail an announcement that already succeeded
    # over this.
    if (-not $Handle) { return }
    try {
        $Handle.Dispose()
    } catch {
        return
    }
}

function Write-ClaimFile {
    param([string]$Path, $Claim)
    # Write through a temp file next to it: a reader will never see a half-written claim. There's
    # only one writer for the file (this session itself), so no locks or retries are needed.
    # The path is cut with plain string ops, for the same reason as on the board: shell parsing dies
    # outright on a missing drive with a raw English message.
    $dir = [System.IO.Path]::GetDirectoryName($Path)
    if ($dir -and -not (Test-Path -LiteralPath $dir -PathType Container)) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
    }
    # ‼️ The temp file's name does NOT contain `.json`: the registry listing takes files by that
    # pattern, and a write cut short would otherwise land in the registry as a scrap — and a scrap
    # now stops everything that depends on the address. Clean it up on failure too: we don't need
    # litter in the registry folder.
    $temp = [System.IO.Path]::ChangeExtension($Path, ".tmp-$PID")
    try {
        [System.IO.File]::WriteAllText($temp, ($Claim | ConvertTo-Json -Depth 5), [System.Text.UTF8Encoding]::new($false))
        [System.IO.File]::Move($temp, $Path, $true)
    } catch {
        Remove-Item -LiteralPath $temp -Force -ErrorAction SilentlyContinue
        throw
    }
}

# Whether the delivery hook changed the session in its own claim during this run: then the tab record is
# rewritten at the end of the turn even if nothing in it changed.
$script:WaveBoardClaimSessionChanged = $false

function Update-ClaimSeen {
    param([string]$Dir, [string]$TreePath, [string]$Path, $Claims, [string]$Session, [string]$Stage, [string]$TabsDir, [string]$Tree)
    # The "session is active" mark. Called by the delivery hook on every move and has to stay quiet:
    # a failed mark update is no reason to get in the way of work.
    #
    # `-Path` — for when the claim file has already been found and it is NOT the canonical one: that's
    # how claims filed by a previous version from a subfolder of the tree sit. Without this, such a
    # claim got mail but never once got a liveness mark: a day later it landed in the owner's stuck
    # summary, and neighbours stopped counting the session as alive. ‼️ No second writer appears here:
    # it was found by an EXACT match on the worktree folder, so it belongs to this same session. The
    # ban on writing into SOMEONE ELSE'S claim file stands.
    #
    # ‼️ `-Claims` — the parsed registry, if the caller already has it. Stamping a record in ANY closed
    # state is not allowed, not just a released one: a superseded record looks open in its own file,
    # and any new session opened in the old folder would resurrect a ghost on its very first move — a
    # fresh mark gives it back the look of a working stream, along with its address and its mail.
    try {
        if (-not $Path) { $Path = Get-ClaimPath -Dir $Dir -TreePath $TreePath }
        $claim = Read-ClaimFile -Path $Path
        if (-not $claim) { return }
        if (Test-ClaimClosed -Claims $Claims -Claim $claim -Path $Path) { return }
        # Through `Add-Member -Force`, not assignment: a previous-version claim may have no mark
        # field at all, and assignment would fail — that is, such a claim would stay silent forever.
        $claim | Add-Member -NotePropertyName seen_at -NotePropertyValue ((Get-Date).ToString('s')) -Force
        # Which session runs the claim: adopting a claim without a session and handing it over to the
        # same tab's new id — as part of the same mark, so the file isn't written twice per turn. The
        # rules and their reasons are at `Update-ClaimSessionFromTab` (`lib/tab-titles.ps1`). The
        # expensive checks there run only when the claim's session isn't this one, which is rare.
        #
        # ‼️ `-Tree` is the worktree of the folder the hook received in its input, and `-TreePath` is the
        # claim's key. If they differ (the hook process didn't start in the session's folder), the
        # session is left alone entirely: deciding about one worktree's claim by a tab of another isn't
        # allowed.
        if ($Session -and $Tree -and $TreePath -and (Get-FolderKey -Path $Tree) -eq (Get-FolderKey -Path $TreePath) -and
            (Update-ClaimSessionFromTab -Claim $claim -Session $Session -Stage $Stage -TabsDir $TabsDir -Tree $Tree)) {
            $script:WaveBoardClaimSessionChanged = $true
        }
        Write-ClaimFile -Path $Path -Claim $claim
    } catch {
        return
    }
}

function Get-ProfilePlansFolder {
    param([string]$StartDir)
    # Where wave plans live in THIS project: the `.parallel-streams.md` profile, `## Plans` section,
    # a path in backticks. Parsed ONCE for the whole toolkit, called by two consumers — the
    # hint hook (deciding what counts as editing the wave plan) and the selection of places streams
    # edit jointly. Let them drift apart and the hook would consider one thing "the plan" while the
    # overlap list means another.
    #
    # The heading is matched CASE-INSENSITIVELY: a human writes the profile by hand, and "## plans"
    # is the same section.
    #
    # ‼️ No folder named — answer empty, no defaults tied to one particular project's path. A
    # hardcoded path would never match in someone else's project: the hook would silently come back
    # with zero, and the wave plan would land in the overlap list — both indistinguishable from
    # working correctly.
    try {
        $text = Get-ProfileText -StartDir $StartDir
        if (-not $text) { return '' }
        $section = [regex]::Match($text, '(?msi)^##\s+Plans\s*$(.*?)(?=^##\s|\z)')
        if (-not $section.Success) { return '' }
        foreach ($found in [regex]::Matches($section.Groups[1].Value, '`([^`]+)`')) {
            $value = ($found.Groups[1].Value.Trim() -replace '\\', '/') -replace '^\./', ''
            if ($value -match '\s') { continue }
            # A file name is never the plans folder: the section also marks up files in backticks.
            if ($value -notmatch '/$' -and $value -match '\.[A-Za-z0-9]{1,5}$') { continue }
            if (-not $value.EndsWith('/')) { $value += '/' }
            return $value
        }
        return ''
    } catch {
        return ''
    }
}

function Get-ProfileText {
    param([string]$StartDir)
    # The project profile's text — found the same way for every reader of it: climb from the given
    # folder and take the first `.parallel-streams.md` on the way. Empty means there is no profile.
    # A profile that cannot be read throws: each reader decides for itself what its silence means.
    if (-not $StartDir) { $StartDir = $PWD.Path }
    $dir = $StartDir
    while ($dir) {
        $profilePath = Join-Path $dir '.parallel-streams.md'
        if (Test-Path -LiteralPath $profilePath -PathType Leaf) {
            return [System.IO.File]::ReadAllText($profilePath, [System.Text.UTF8Encoding]::new($false))
        }
        # We don't climb above the repository root: someone else's project with its own profile starts there.
        if (Test-Path -LiteralPath (Join-Path $dir '.git')) { break }
        $dir = Split-Path -Parent $dir
    }
    return ''
}

function Split-RepoAddress {
    param([string]$Address)
    # A repository address taken apart: what kind it is, the host, and the path on the host.
    #   • `remote` — `scheme://[user@]host[:port]/path`, or the short ssh form `[user@]host:path`;
    #   • `local`  — a folder on disk: `file://…`, a drive or a network path, any other path.
    # That is how git itself tells them apart: whatever is neither a URL nor the short ssh form is a
    # path. A bare `owner/name` lands in `local` too — in a profile it is the usual way to name a
    # repository, in an origin it is a folder next door, and each caller knows which one it reads.
    # The user and the port are dropped, and the host keeps no letter case.
    $value = (([string]$Address).Trim()) -replace '\\', '/'
    if (-not $value) { return $null }
    if ($value -match '^(?i:file)://') {
        return [pscustomobject]@{ Kind = 'local'; Host = ''; Path = ($value -replace '^(?i:file)://', '') }
    }
    if ($value -match '^[A-Za-z][A-Za-z0-9+.-]*://([^/]*)(/.*)?$') {
        $authority = [string]$Matches[1]
        $path = [string]$Matches[2]
        $hostName = ($authority -replace '^.*@', '') -replace ':[0-9]*$', ''
        return [pscustomobject]@{ Kind = 'remote'; Host = $hostName.ToLowerInvariant(); Path = $path }
    }
    if ($value -match '^(?:[^@/\s]+@)?([^@/:\s]{2,}):(.+)$') {
        # The host is longer than one letter: `C:/folder` is a Windows drive, not a host.
        return [pscustomobject]@{ Kind = 'remote'; Host = $Matches[1].ToLowerInvariant(); Path = $Matches[2] }
    }
    return [pscustomobject]@{ Kind = 'local'; Host = ''; Path = $value }
}

function ConvertTo-RepoSlug {
    param([string]$Address, [switch]$WithHost)
    # A repository address in ONE form, for comparison only: the path on the host, without the
    # scheme, the user, the host, the port, the `.git` tail and the trailing slash, and without
    # letter case. `https://github.com/Owner/Name.git`, `git@github.com:owner/name` and
    # `ssh://git@github.com:22/owner/name/` all come out as `owner/name`; a bare `owner/name` stays
    # as it is. The host is dropped on purpose: the profile names a repository the way people say it
    # out loud, and the same repository is reached over https by one person and over ssh by another.
    # `-WithHost` keeps the host in front (`github.com/owner/name`) — for a profile line written that
    # way; an address that names no host then comes out empty.
    #
    # ‼️ Each part of the path is made of what hosts allow in a name — letters, digits, `.`, `_`, `~`,
    # `-`, and a percent-encoded character (`%20`: Azure DevOps writes a space in a project name that
    # way) — and nothing else. Anything else — prose, quotes, bold, brackets, `#main`, `@v1`, a
    # placeholder in angle brackets, a single word — comes out EMPTY, so it can never be mistaken for
    # an address. The old check let through everything but blanks, slashes and angle brackets, and
    # `"owner/name"` became an address no origin would ever match: the guard stood aside at home.
    $parts = Split-RepoAddress -Address $Address
    if (-not $parts) { return '' }
    $value = ($parts.Path.Trim('/') -replace '(?i)\.git$', '').TrimEnd('/').ToLowerInvariant()
    if ($WithHost) {
        if ($parts.Kind -ne 'remote' -or -not $parts.Host) { return '' }
        $value = "$($parts.Host)/$value"
    }
    if ($value -cnotmatch '^(?:[a-z0-9._~-]|%[0-9a-f]{2})+(?:/(?:[a-z0-9._~-]|%[0-9a-f]{2})+)+$') { return '' }
    return $value
}

function Remove-AddressMarkup {
    param([string]$Text)
    # What a person puts AROUND an address writing it by hand, taken off: a trailing comma, period,
    # semicolon, colon, `!` or `?`, and a pair of wrappers — the same run of `*`, `_` or quotes at both
    # ends, brackets, typographic quotes. Only PAIRS come off: a lone `_` at the end may belong to
    # the name itself. Whatever is left is checked by `ConvertTo-RepoSlug` as usual.
    $value = ([string]$Text).Trim()
    do {
        $before = $value
        $value = ($value -replace '[.,;:!?]+$', '').Trim()
        if ($value -match '^([*_"''])\1*') {
            $run = $Matches[0]
            if ($value.Length -gt 2 * $run.Length -and $value.EndsWith($run)) {
                $value = $value.Substring($run.Length, $value.Length - 2 * $run.Length).Trim()
            }
        }
        foreach ($pair in @('()', '[]', '{}', '«»', '“”', '„“', '‘’')) {
            if ($value.Length -gt 2 -and $value[0] -eq $pair[0] -and $value[-1] -eq $pair[1]) {
                $value = $value.Substring(1, $value.Length - 2).Trim()
            }
        }
    } while ($value -ne $before)
    return $value
}

function Get-ProfileHomeRepos {
    param([string]$StartDir)
    # The project's home repositories: the profile's `## Home` section, one address per line, as
    # `owner/name` (a full address works too — see `ConvertTo-RepoSlug`). A list marker — `-`, `*`,
    # `+`, `1.`, `1)` — and backticks are tolerated: a person writes this section by hand, and the
    # installer never writes an address into it (its scaffold carries only a placeholder).
    #
    # ‼️ Only what reads as an address counts. A line is taken whole, or — when it carries backticks —
    # only what sits inside them; prose and placeholders in angle brackets are dropped before that,
    # and notes in `<!-- -->` and fenced code blocks are dropped from the whole profile before the
    # heading is even looked for. A placeholder taken for an address would be the worst kind of
    # failure here: the section would count as filled, no clone's origin would ever match it, and
    # the commit guard would stand aside in the home repository too, in silence. What the shape of a
    # line cannot settle (`N/A`, `and/or`) is made visible instead: see `Get-StandAsideNotice`.
    #
    # The heading is matched CASE-INSENSITIVELY, like every other section. Empty means no section, or
    # nothing in it that reads as an address — and then everything behaves as it did before the
    # section existed.
    $text = Get-ProfileText -StartDir $StartDir
    if (-not $text) { return @() }
    # A code block is an example, never the section itself: the docs show `## Home` in exactly such a
    # block, and pasted into the profile with its fence it would otherwise switch the guard on with
    # the example's address. A note in `<!-- -->` is no section either: a `## Home` left inside one —
    # an old version kept for reference, or the whole section switched off — would otherwise be found
    # first and take the real section's place. Both are cut in ONE pass, so whichever opens first
    # swallows the other's marks, the way Markdown reads them; one left open runs to the end of the
    # profile.
    $text = [regex]::Replace($text,
        '(?ms)^[ ]{0,3}(?<fence>`{3,}(?=[^`\n]*$)|~{3,})[^\n]*(?:\n|\z).*?(?:^[ ]{0,3}\k<fence>[`~]*[ \t]*\r?$|\z)|<!--.*?(?:-->|\z)', '')
    $section = [regex]::Match($text, '(?msi)^##[ \t]+Home[ \t]*\r?$(.*?)(?=^#{1,2}[ \t]|\z)')
    if (-not $section.Success) { return @() }
    $body = [regex]::Replace($section.Groups[1].Value, '<[^<>]*>', '')
    $found = [System.Collections.Generic.List[string]]::new()
    foreach ($line in ($body -split "`r?`n")) {
        $line = $line.Trim() -replace '^(?:[-*+]|[0-9]+[.)])[ \t]+', ''
        if (-not $line) { continue }
        $quoted = @([regex]::Matches($line, '`([^`]+)`') | ForEach-Object { $_.Groups[1].Value })
        $candidates = if ($quoted.Count -gt 0) { $quoted } else { @($line) }
        foreach ($candidate in $candidates) {
            # As written AND with the markup around it taken off: `"owner/name",` reads as
            # `owner/name`, and a name that really ends in `.` or `_` is not lost either — an extra
            # address on the list can only make the guard refuse, never fall silent.
            foreach ($form in @($candidate, (Remove-AddressMarkup -Text $candidate))) {
                $slug = ConvertTo-RepoSlug -Address $form
                if (-not $slug) { continue }
                # A line with the host in front (`github.com/owner/name`) counts by its path alone as
                # well: origin reached through an ssh host alias, `ssh.github.com:443` or `www.` names
                # another host, and the exact host would make home read as somewhere else. A host is
                # told by a dot in the first part, and only on a line written without a scheme — a
                # full address has had its host dropped already. Same rule as above: the extra
                # address can only make the guard refuse.
                $bare = ''
                if ($slug -match '^[^/]*\.[^/]*/' -and (Split-RepoAddress -Address $form).Kind -eq 'local') {
                    $bare = ConvertTo-RepoSlug -Address ($slug -replace '^[^/]*/', '')
                }
                foreach ($one in @($slug, $bare)) {
                    if ($one -and -not $found.Contains($one)) { $found.Add($one) }
                }
            }
        }
    }
    return @($found)
}

function Get-CloneStanding {
    param([string]$StartDir)
    # Whose clone this is, as the commit guard sees it: `Foreign` — the guard stands aside here;
    # `Why` — the reason, one word; `Homes` — what `## Home` names; `Origin` — the origin as compared,
    # host in front, for saying it out loud (the user and anything secret in the address never go in).
    #
    #   • `no-home`   — the profile names no home: every clone is treated the same, exactly as before;
    #   • `home`      — origin matches the list; or there is NO origin at all (`no-origin`): that is
    #                   a clear answer from git, not a failure to find out, and a fork clone always has
    #                   one — `git clone <fork>` and `gh repo fork --clone` both name the fork origin.
    #                   A home repository with its main remote renamed, or not yet pushed anywhere,
    #                   is the case that actually has none;
    #   • `local`     — origin is a folder on this disk or a `file://` address: no hosted address can
    #                   match it, and standing aside would lift the guard in a local copy of home.
    #                   Guarded as before the section existed;
    #   • `elsewhere` — origin reads and points somewhere else: a fork clone, the guard stands aside;
    #   • `unknown`   — git did not answer, or the address does not read: the guard stands aside too,
    #                   its rule for anything it cannot find out.
    #
    # ‼️ origin is read TWICE: as written in the clone's settings and as git resolves it
    # (`url.<base>.insteadOf` applied). A mirror rewrite with a path of its own would make home read
    # as somewhere else; either reading matching is enough — the error falls toward a refusal, never
    # toward silence at home.
    #
    # ‼️ The sign is the remote named `origin`. A clone of the home repository that pushes to a fork
    # through another remote still counts as home.
    $at = if ($StartDir) { $StartDir } else { $PWD.Path }
    $homes = @()
    try {
        # A profile that cannot be read is "couldn't find out" — the same rule as `unknown`.
        $homes = @(Get-ProfileHomeRepos -StartDir $at)
        if ($homes.Count -eq 0) {
            return [pscustomobject]@{ Foreign = $false; Why = 'no-home'; Homes = @(); Origin = '' }
        }
        $written = @(& git -C $at config --get-all remote.origin.url 2>$null)
        $writtenCode = $LASTEXITCODE
        $resolved = @(& git -C $at remote get-url origin 2>$null)
        $resolvedCode = $LASTEXITCODE
        # Exit codes measured on git 2.53: `config --get-all` answers 1 for a key that is not there,
        # `remote get-url` answers 2 for "No such remote". Outside a repository the second one is 128 —
        # that is not an answer, and it is left to `unknown`. Before git 2.30 `remote get-url` answered
        # a missing remote with that same 128, so there "no origin" is left to `unknown` as well.
        if ($writtenCode -eq 1 -and $resolvedCode -eq 2) {
            return [pscustomobject]@{ Foreign = $false; Why = 'no-origin'; Homes = $homes; Origin = '' }
        }
        $addresses = @(@(
                if ($resolvedCode -eq 0) { $resolved }
                if ($writtenCode -eq 0) { $written }
            ) | ForEach-Object { ([string]$_).Trim() } | Where-Object { $_ })
        $said = ''
        foreach ($address in $addresses) {
            $parts = Split-RepoAddress -Address $address
            if ($parts -and $parts.Kind -eq 'local') {
                return [pscustomobject]@{ Foreign = $false; Why = 'local'; Homes = $homes; Origin = '' }
            }
            $forms = @((ConvertTo-RepoSlug -Address $address), (ConvertTo-RepoSlug -Address $address -WithHost) |
                    Where-Object { $_ })
            foreach ($form in $forms) {
                if ($homes -contains $form) {
                    return [pscustomobject]@{ Foreign = $false; Why = 'home'; Homes = $homes; Origin = $form }
                }
            }
            if (-not $said -and $forms.Count -gt 0) { $said = $forms[-1] }
        }
        if ($said) {
            return [pscustomobject]@{ Foreign = $true; Why = 'elsewhere'; Homes = $homes; Origin = $said }
        }
        return [pscustomobject]@{ Foreign = $true; Why = 'unknown'; Homes = $homes; Origin = '' }
    } catch {
        return [pscustomobject]@{ Foreign = $true; Why = 'unknown'; Homes = @($homes); Origin = '' }
    }
}

function Test-ForeignClone {
    param([string]$StartDir)
    # Is this a clone of someone's own copy of the project (a fork) rather than of its home
    # repository? A contributor who works from a fork sends pull requests from there; the project's
    # wave board lives in the home repository's folders and is not theirs, so a stream in such a
    # clone has nowhere to announce. The reasons, case by case: `Get-CloneStanding`.
    return [bool](Get-CloneStanding -StartDir $StartDir).Foreign
}

function Get-StandAsideNotice {
    param([string]$StartDir)
    # One line for the session's context at start, when the commit guard stands aside in this clone.
    # In a fork clone that is the design, and the line says so. In the home repository it is a
    # mistake in `## Home` that the shape of a line could not catch — `N/A`, `TODO/TBD`, `and/or`
    # read as addresses no origin will ever match — and without this line the guard would stand
    # aside there in silence, indistinguishable from "every stream announced itself". Empty when
    # the guard stands guard, and on any failure: the delivery hook that prints it must stay mute.
    #
    # When origin could not be read, the line points at git, not at the section: git did not answer,
    # or the address does not read — and an older git answers "no origin" that way too (see
    # `Get-CloneStanding`). The section may well be right then, and "fix the section" would send a
    # person to correct a correct one.
    try {
        $standing = Get-CloneStanding -StartDir $StartDir
        if (-not $standing.Foreign -or @($standing.Homes).Count -eq 0) { return '' }
        $homes = @($standing.Homes) -join ', '
        $start = "The channel's commit guard stands aside in this clone:"
        if ($standing.Origin) {
            return "$start origin $($standing.Origin) is not among the home repositories the profile's ``## Home`` names ($homes). That is meant for a clone of a contributor's own copy (a fork); if this is the home repository itself, fix the section — until then a stream here commits without announcing itself."
        }
        return "$start its origin could not be read, so it cannot be matched with the home repositories the profile's ``## Home`` names ($homes). The section is not the cause, and fixing it will not help: check what ``git remote get-url origin`` answers here. Until the guard can read origin, a stream here commits without announcing itself."
    } catch {
        return ''
    }
}

function Get-SharedByDesignPattern {
    # Places streams edit JOINTLY by design, not by oversight: every session touches the wave plan
    # (a status line, adding a finding). Counting that as an overlap would make the hint noisy, and a
    # noisy hint is a useless one.
    #
    # The plans folder comes from the same profile parsing the hint hook uses. Empty means the
    # project has no plans, and therefore no places that are shared by design either: then we filter
    # out NOTHING. An empty pattern would match any name at all and hide every real overlap at once.
    $plans = Get-ProfilePlansFolder
    if (-not $plans) { return '' }
    return "/$plans"
}

function Get-TouchedFiles {
    # Files a stream has already touched: its own branch against the common ancestor with main, plus
    # anything uncommitted. This shows an overlap with a neighbour BEFORE it turns into a merge
    # conflict — and, more importantly, before a session offers the owner someone else's task.
    $files = [System.Collections.Generic.List[string]]::new()
    try {
        $base = (& git merge-base HEAD origin/main 2>$null)
        if ($LASTEXITCODE -eq 0 -and $base) {
            foreach ($name in @(& git diff --name-only $base.Trim() HEAD 2>$null)) { $files.Add($name) }
        }
        # The machine-readable form of the summary names paths from the tree ROOT, not from the
        # launch folder (verified from a subfolder): for a session that stepped into a subfolder the
        # touched-files list lines up with its neighbours', and there's nothing to fix here.
        foreach ($line in @(& git status --porcelain 2>$null)) {
            if ($line.Length -le 3) { continue }
            $name = $line.Substring(3).Trim().Trim('"')
            # A rename comes as "was -> became": we care about what's there now.
            if ($name -match ' -> ') { $name = ($name -split ' -> ')[-1].Trim().Trim('"') }
            $files.Add($name)
        }
    } catch {
        return @()
    }
    $shared = Get-SharedByDesignPattern
    $clean = foreach ($name in $files) {
        if (-not $name) { continue }
        $normalized = ($name -replace '\\', '/').Trim().ToLowerInvariant()
        if (-not $normalized) { continue }
        # An empty pattern means "no plans in this project": then we filter out nothing, otherwise
        # it would match any name at all and the touched-files list would come out empty for everyone.
        if ($shared -and "/$normalized" -like "*$shared*") { continue }
        $normalized
    }
    # A ceiling: this list goes into the claim that every neighbour reads on every move. A sweeping
    # edit across a thousand files would already overlap within the first couple hundred.
    return @($clean | Select-Object -Unique | Select-Object -First 200)
}

function Update-ClaimFiles {
    param([string]$Dir, [string]$TreePath, [string]$Path, $Claims, [int]$MaxAgeMinutes = 5)
    # The touched-files list is recomputed no more than once every few minutes: the hook gets called
    # on EVERY session move, and two git calls per move would be a cost for nothing.
    #
    # `-Path` — the same second route as for the liveness mark: a previous-version claim from a
    # subfolder sits under a non-canonical name, and without this a neighbour would never see its
    # overlaps by file.
    try {
        if (-not $Path) { $Path = Get-ClaimPath -Dir $Dir -TreePath $TreePath }
        $path = $Path
        $claim = Read-ClaimFile -Path $path
        if (-not $claim) { return }
        # ‼️ Closed in ANY sense — don't touch it, by the same single flag and for the same reason as the
        # liveness mark: a fresh touched-files list on a superseded record looks like the work of a
        # live session and brings the ghost back into neighbours' overlaps.
        if (Test-ClaimClosed -Claims $Claims -Claim $claim -Path $path) { return }
        $when = [datetime]::MinValue
        if ($claim.files_at -and [datetime]::TryParse([string]$claim.files_at, [cultureinfo]::InvariantCulture,
                [System.Globalization.DateTimeStyles]::None, [ref]$when)) {
            if (((Get-Date) - $when).TotalMinutes -lt $MaxAgeMinutes) { return }
        }
        $claim | Add-Member -NotePropertyName files -NotePropertyValue (Get-TouchedFiles) -Force
        $claim | Add-Member -NotePropertyName files_at -NotePropertyValue ((Get-Date).ToString('s')) -Force
        Write-ClaimFile -Path $path -Claim $claim
    } catch {
        return
    }
}

function Get-Overlaps {
    param($Claims, $MyClaim)
    # Neighbors editing the same files. Exactly the case the owner has no way to notice: a session
    # offers them "let's also do this while we're at it," they don't know it's a piece of another
    # stream, and they say yes. An overlap by file is visible mechanically, in advance.
    if (-not $MyClaim -or -not $MyClaim.files) { return @() }
    # Filter out the places shared by design here too, not only when the list was built: the claim
    # might have been written by an older version of the hook, and then the wave plan would count as
    # an overlap all over again.
    $shared = Get-SharedByDesignPattern
    $mine = [System.Collections.Generic.HashSet[string]]::new()
    foreach ($name in @($MyClaim.files)) {
        $text = [string]$name
        if (-not $text) { continue }
        if ($shared -and "/$text" -like "*$shared*") { continue }
        [void]$mine.Add($text)
    }
    if ($mine.Count -eq 0) { return @() }
    $here = Get-FolderKey -Path $MyClaim.worktree
    $found = [System.Collections.Generic.List[object]]::new()
    foreach ($claim in $Claims) {
        if ($claim.State -ne 'live') { continue }
        if ((Get-FolderKey -Path $claim.Record.worktree) -eq $here) { continue }
        $common = @(@($claim.Record.files) | Where-Object { $_ -and $mine.Contains([string]$_) })
        if ($common.Count -eq 0) { continue }
        $found.Add([pscustomobject]@{ Claim = $claim; Files = @($common) })
    }
    return @($found)
}

function Get-StuckRecords {
    param($Records, $Claims, [string[]]$KnownKeys)
    # Entries with nowhere to go. Right now NOBODY sees them: there's no recipient, and the sender
    # already got told it succeeded. The mechanism's silence is indistinguishable from "the neighbour
    # has nothing to say."
    $stuck = [System.Collections.Generic.List[object]]::new()
    $deadline = (Get-Date).AddDays(-(Get-SilentDaysBeforeStuck))
    foreach ($record in $Records) {
        $raw = [string]$record.to
        # An "everyone" entry doesn't land here: it has its own shelf life and its own meaning —
        # it might simply not have been acted on by everyone yet. An "acknowledged" notice, even
        # more so: there's no one to chase it down for, and no reason to.
        if ((Get-StreamKey -Raw $raw) -in @('*', '**')) { continue }
        if ([string]$record.kind -eq 'ack') { continue }
        $addressed = @(Find-Claims -Claims $Claims -Raw $raw)
        $live = @($addressed | Where-Object { $_.State -eq 'live' })
        if ($live.Count -gt 0) { continue }
        $when = [datetime]::MinValue
        $parsed = [datetime]::TryParse([string]$record.at, [cultureinfo]::InvariantCulture,
            [System.Globalization.DateTimeStyles]::None, [ref]$when)
        $reason = ''
        # Which tab ran the stream — right next to the reason: that's the tab the owner goes to sort
        # things out in, and hunting for it through transcripts takes minutes. Session unknown — the
        # line stays uncluttered.
        $releasedEntries = @($addressed | Where-Object { $_.State -eq 'released' })
        if ($releasedEntries.Count -gt 0) {
            # Released is a case with nothing left to wait for at all: the session is gone and won't be back.
            $reason = 'the stream was released'
            $tab = @($releasedEntries | ForEach-Object { Get-ClaimTabText -Claim $_ } | Where-Object { $_ })
            if ($tab.Count -gt 0) { $reason += ", $($tab[0])" }
        } elseif (@($addressed | Where-Object { $_.Closed }).Count -eq $addressed.Count -and
            $addressed.Count -gt 0) {
            # Every record on the address is superseded, and no leader is left. The chain of
            # takeovers no longer leads here (all but the last are silenced in it), so what we have
            # is a circle: the records took the address from each other, and there is nothing to wait
            # for on it. The reason is not "released", and lying about a release is not allowed — the
            # human would go looking for the outcome of a released stream that nobody ever wrote.
            $reason = 'the address was handed on, and no record leads it any more'
            $tab = @($addressed | ForEach-Object { Get-ClaimTabText -Claim $_ } | Where-Object { $_ })
            if ($tab.Count -gt 0) { $reason += ", $($tab[0])" }
        } elseif ($addressed.Count -gt 0) {
            if ($parsed -and $when -gt $deadline) { continue }
            $reason = "the stream has been silent since $(Format-Stamp -Raw $addressed[0].Record.seen_at)"
            $tab = Get-ClaimTabText -Claim $addressed[0]
            if ($tab) { $reason += ", $tab" }
        } else {
            if ($parsed -and $when -gt $deadline) { continue }
            # The keys passed in here are ones that CHECKED IN: a tree by itself doesn't make a
            # recipient — the session behind it might have closed a week ago, while a finding
            # addressed by branch name still waits for it.
            if ((Get-StreamKey -Raw $raw) -in $KnownKeys) { continue }
            $reason = 'no claim for this stream, and no fresh check-in from the tree either'
        }
        $stuck.Add([pscustomobject]@{ Record = $record; Reason = $reason })
    }
    return @($stuck)
}

function Format-Stamp {
    param($Raw)
    # A claim's timestamp is stored as a string, but JSON parsing turns it into a date, and then
    # `[string]` prints it in the system locale's format ("08/21/2026 23:34:13"). We show the human
    # the same look regardless of which path the value arrived by.
    if ($Raw -is [datetime]) { return $Raw.ToString('yyyy-MM-dd HH:mm') }
    $text = [string]$Raw
    if (-not $text) { return 'no timestamp' }
    $when = [datetime]::MinValue
    if ([datetime]::TryParse($text, [cultureinfo]::InvariantCulture,
            [System.Globalization.DateTimeStyles]::None, [ref]$when)) {
        return $when.ToString('yyyy-MM-dd HH:mm')
    }
    return $text
}

function Get-ClaimFolderMarks {
    param($Claim)
    # Evidence about a record's WORKTREE FOLDER — the very evidence both refusals ("folder taken",
    # "address taken") are explained by. A refusal names someone else's folder to a human, and today
    # there's nowhere for them to see it: display printed the address, the name and the branch, but
    # not the folder. So the evidence and the marks live in one place with the display — having read
    # the refusal, a human finds that same folder in the list and decides in a second.
    $marks = [System.Collections.Generic.List[string]]::new()
    $here = Get-FolderKey -Path $Claim.Record.worktree
    if (-not $here) { return @($marks) }
    # "This is you" comes first, because it's a human's first question to a refusal: "is this about
    # me?" We check against the tree ROOT, not the current folder: a claim records the root, and a
    # session launched from a subfolder would otherwise not recognize its own record in the list.
    if ($here -eq (Get-FolderKey -Path (Get-TreeRoot))) { $marks.Add('this is you') }
    # We say "folder is gone" only when the path is REACHABLE at the same time. A dropped drive and a
    # vanished network share answer with the same failure as a deleted folder — and that's "not
    # visible", not "not there", and passing one off as the other is wrong: the decision of whether
    # someone else's record may be touched rests on that difference. We don't know — we stay quiet.
    $state = Get-PathState -Path $here
    if ($state.Kind -eq 'none' -and (Test-PathReachable -Path $here)) { $marks.Add('folder is gone') }
    # "No check-in for a long time" — the mark is older than the SHARED liveness threshold. An open
    # record's state says the same thing ("silent"), but the mark sits here deliberately: a human
    # reads a refusal's evidence next to the folder, not gathered from different corners of the line.
    if (-not $Claim.Closed) {
        $seen = [datetime]::MinValue
        $raw = [string]$Claim.Record.seen_at
        $known = $raw -and [datetime]::TryParse($raw, [cultureinfo]::InvariantCulture,
            [System.Globalization.DateTimeStyles]::None, [ref]$seen)
        if (-not $known -or ((Get-Date) - $seen).TotalHours -ge (Get-AliveHours)) {
            $marks.Add('no check-in for a long time')
        }
    }
    return @($marks)
}

function Get-DoubledAddresses {
    param($Claims)
    # Addresses run by several open records at once. This is a legacy of the "a takeover doubles the
    # address" defect: the change ships onto a dirty registry, and such pairs are already lying there.
    #
    # ‼️ This has to be said OUT LOUD and on a line of its own. While the doubling shows up only as two
    # similar-looking lines in a list, the choice of "which of the two is the real one" is made not by
    # a human but by the order of a directory listing — and it is made by accepting a finding,
    # silently.
    #
    # A superseded record doesn't count as a doubling: its address was taken by an explicit key, there
    # is one leader on it, and there's nothing to shout about.
    $seen = [ordered]@{}
    foreach ($entry in @($Claims)) {
        if ($entry.Closed) { continue }
        if (-not $entry.WaveKey -or -not $entry.StreamKey) { continue }
        $address = "$($entry.WaveKey)/$($entry.StreamKey)"
        if (-not $seen.Contains($address)) { $seen[$address] = [System.Collections.Generic.List[object]]::new() }
        $seen[$address].Add($entry)
    }
    $doubled = [System.Collections.Generic.List[object]]::new()
    foreach ($address in $seen.Keys) {
        if ($seen[$address].Count -lt 2) { continue }
        $doubled.Add([pscustomobject]@{ Address = $address; Claims = @($seen[$address]) })
    }
    return @($doubled)
}

function Get-ClaimAddressHolder {
    param($Claim)
    # Where the address ended up IN THE END: the chain of takeovers is walked by registry parsing
    # (it has every record at once there) and it puts the end of the chain into the record itself. An
    # A→B→C chain is legitimate, and telling the victim A "superseded by B" is a half-truth: that
    # stream isn't in B any more.
    if ($Claim.AddressChainEnd) { return $Claim.AddressChainEnd }
    # ‼️ The fallback — by silencing edges alone, for records assembled without registry parsing. It
    # breaks at the first link whose record changed address, which is why the main route is above.
    $seen = @{}
    $at = $Claim
    while ($at.TakenBy -and -not $seen.ContainsKey([string]$at.File)) {
        $seen[[string]$at.File] = $true
        $at = $at.TakenBy
    }
    return $at
}

function Get-ClaimAddressFate {
    param($Claim)
    # The fate of a silenced record's address — ONE answer for the whole toolkit: display, release,
    # the delivery hook and accepting a finding speak about it in the same words and by the same
    # signal.
    #
    # ‼️ "Handed on to folder X" holds exactly when X RUNS THAT SAME ADDRESS. The taking folder may
    # have released the stream since, or taken on the next one — then "handed on to X" lies twice:
    # the human will go and send a finding to X, and nobody there runs that address. Such an address
    # has no leading record left at all, and that is the RIGHT outcome (the stream moved and ended),
    # but it must be visible rather than look like a handover to a live session.
    # We look for the leader BY ADDRESS, not by edge: in a chain of takeovers this record is silenced
    # by the middle folder while the address is run by the last — and that's the one the human needs.
    if ($Claim.AddressLedBy) {
        return [pscustomobject]@{
            Holder   = $Claim.AddressLedBy
            StillLed = $true
            Text     = "handed on to $([string]$Claim.AddressLedBy.Record.worktree)"
        }
    }
    $holder = Get-ClaimAddressHolder -Claim $Claim
    if (-not $holder -or $holder -eq $Claim) {
        return [pscustomobject]@{
            Holder = $null; StillLed = $false; Text = 'the address was taken by another worktree folder'
        }
    }
    $folder = [string]$holder.Record.worktree
    $text = if ($holder.State -eq 'released') {
        "folder $folder took the address, and that stream has since been released"
    } elseif ($holder.WaveKey -and $holder.StreamKey) {
        "folder $folder took the address, but it is running a different stream now ($($holder.WaveKey)/$($holder.StreamKey))"
    } else {
        "folder $folder took the address"
    }
    return [pscustomobject]@{ Holder = $holder; StillLed = $false; Text = $text }
}

function Get-ClaimTakenAwayText {
    param($Claim)
    # One line about the address's fate — for the places where the fork "is it still being run or
    # not" doesn't change the rest of the text.
    return (Get-ClaimAddressFate -Claim $Claim).Text
}

function Get-LeaderlessAddresses {
    param($Claims)
    # Addresses that have records open IN THEIR OWN FILES but not a single leader. That's what a
    # session that doesn't exist from the outside looks like: its claim file is open, it believes it
    # is running the stream, yet accepting a finding for that address will refuse and the delivery
    # hook will bring nothing.
    #
    # ‼️ In itself this isn't corruption but a legitimate end to an address's history: the stream moved
    # and ended. But staying quiet about it is not allowed, for exactly the reason we don't stay quiet
    # about a doubled address: a human can't make the "is this session alive" call until they've been
    # told about it.
    $records = @($Claims | Where-Object { $_.WaveKey -and $_.StreamKey })
    $byAddress = [ordered]@{}
    foreach ($entry in $records) {
        $address = "$($entry.WaveKey)/$($entry.StreamKey)"
        if (-not $byAddress.Contains($address)) {
            $byAddress[$address] = [System.Collections.Generic.List[object]]::new()
        }
        $byAddress[$address].Add($entry)
    }
    $found = [System.Collections.Generic.List[object]]::new()
    foreach ($address in $byAddress.Keys) {
        $group = @($byAddress[$address])
        if (@($group | Where-Object { -not $_.Closed }).Count -gt 0) { continue }
        # A released record raises no questions: the stream is finished, and there's nobody to ask
        # about it. We're after the one whose file is open — a session that believes it is leading
        # stands behind it.
        $orphans = @($group | Where-Object { $_.State -ne 'released' })
        if ($orphans.Count -eq 0) { continue }
        $found.Add([pscustomobject]@{ Address = $address; Claims = $orphans })
    }
    return @($found)
}

function Format-ClaimLine {
    param($Claim)
    $record = $Claim.Record
    $name = if ($record.name) { " `"$($record.name)`"" } else { '' }
    $tasks = if ($record.tasks) { ", tasks $($record.tasks)" } else { '' }
    # ‼️ We show remembered names. A stream answers to more than just the name it carries now — and
    # until these names were visible anywhere, a human couldn't notice either that a finding would go
    # to the old address, or that a name had been taken away from the stream. Names taken away get
    # marked separately: a finding will NOT arrive at those, because someone else carries or
    # remembers that name.
    $kept = @($Claim.Remembered | Where-Object { $_ -in $Claim.Keys })
    $lost = @($Claim.Silenced)
    $memory = ''
    if ($kept.Count -gt 0) { $memory += ", remembers names: $($kept -join ', ')" }
    if ($lost.Count -gt 0) { $memory += ", names taken away: $($lost -join ', ')" }
    # The worktree folder goes next to the branch, not at the end of the line: both refusals name
    # exactly it to a human, and they should find it by eye in the same place they looked for the
    # branch.
    $folder = if ($record.worktree) { ", folder $($record.worktree)" } else { '' }
    foreach ($mark in (Get-ClaimFolderMarks -Claim $Claim)) { $folder += ", $mark" }
    # ‼️ For a superseded record we name WHERE the address went. Without that, "superseded" is a dead
    # end: a human sees the record is silenced but doesn't know which folder to look for the stream
    # in or whom to send a finding to. The taking folder may have moved on further, released, or
    # taken on the next stream — then we say so plainly rather than pass it off as a handover to a
    # live session on the same address.
    $state = if ($Claim.TakenBy -and $Claim.Superseded) {
        Get-ClaimTakenAwayText -Claim $Claim
    } else {
        $Claim.State
    }
    # Which tab runs the stream — right after the state: that answers "where is it being run", the
    # question the listing gets opened for. Session unknown (a previous-version claim) — add nothing.
    $tab = Get-ClaimTabText -Claim $Claim
    if ($tab) { $state = "$state, $tab" }
    return "  $($record.wave)/$($record.stream)$name$tasks — $state (checked in $(Format-Stamp -Raw $record.seen_at), branch $($record.branch)$folder$memory)"
}
