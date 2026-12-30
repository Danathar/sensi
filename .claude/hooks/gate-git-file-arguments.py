#!/usr/bin/env python3
r"""Refuse the `git` arguments that read and write files the tool rules deny.

Wired to PreToolUse for `Bash` in `.claude/settings.json`. `git diff`, `git log`
and `git show` are on the allow list, so they run with no permission prompt, and
three of their arguments do file I/O that has nothing to do with the repository:

* `--no-index PATH PATH` diffs two paths on disk, inside the repository or not,
  and prints both files' contents. It reads `secrets.yaml`, `.env` and
  `config/**` straight past the `Read` deny rules, which bind the `Read` tool
  and not a shell command. Git also enters `--no-index` mode implicitly when
  `git diff` names at least one path outside the working tree, even when the
  option is omitted, so any path pointing outside the repository is refused too.
* `--output PATH` (and `--output=PATH`) creates or truncates any path before it
  writes the diff into it, which reaches every `Edit` deny rule the same way -
  `.claude/settings.json`, `.claude/hooks/**`, `scripts/run_tests.py`,
  `docs/SECURITY-AI.md` and `.github/workflows/**`.
* `--orderfile PATH` / `-O PATH` makes git open a path to read sort patterns
  out of it.
* `<(true)` beside a path is `--no-index` again: bash substitutes a /dev/fd
  path, which is outside the repository, and git prints the other operand
  whole. The word reaches this script as a bare `<(`, so it is refused by
  that prefix along with `>(`.
* `git diff HEAD >.claude/settings.json` is `--output` in the shell's own
  spelling: bash opens the target for writing before git starts, so the file
  is truncated whatever git then prints, and `>>`, `>|`, `&>`, `2>err`,
  `>&file` and `<>file` each open a path the same way. Bash also lets the
  redirection precede the command name, so `>.claude/settings.json git diff
  HEAD` is the same command. An output redirection in a segment that runs
  git is refused wherever it is written, for every subcommand and not only
  the three gated ones, since `git status`, `git branch` and `git add` are
  allow-listed too and the write is the shell's, not git's; `2>&1`, an input
  redirection and a redirection on another command of the same string are
  left alone.
* An assignment written before git is the same approval by another route, and
  git reads program names out of its environment.
  `GIT_EXTERNAL_DIFF=prog git diff HEAD~1 HEAD` runs `prog` once per changed
  path, with the two versions of the file in its arguments;
  `GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=diff.external GIT_CONFIG_VALUE_0=prog`
  sets the same program through the config, and `LD_PRELOAD=lib.so` loads a
  library into git itself. An assignment before a git segment is refused the
  way one before the other allow-listed commands already was. Five spellings
  of the same assignment are refused with it: bash's `NAME+=value` append
  form, which creates the variable when it is unset; the export family
  (`export NAME=value`, `declare -x`, `typeset -x`, `readonly`), which bash
  applies to every command it runs later in the same string; the bare
  `export NAME` (or `declare -x NAME`) that arms a name a *later* command
  assigns to - but not `declare NAME`, `readonly NAME` or `export -n NAME`,
  which export nothing; `set -a` or `shopt -so allexport`, which makes every
  later assignment an exported one without naming a builtin at all; and
  `env -S`, which hides the whole invocation inside one word. The same
  environment reaches git inside a string a shell runs, so `NAME=value bash
  -c 'git diff'`, `export NAME=value; bash -c 'git diff'` and `bash -a -c
  'NAME=value; git diff'` are refused too (#806). The rule is ordered, which was decided
  in #256: an export reaches only the commands after it in the string, so
  `git diff HEAD; export FOO=1` is not refused.

  What this refusal does *not* rest on: Claude Code's own permission matcher
  documents that "an allow rule won't match past an assignment of any other
  variable" than a fixed set of known-safe ones, and that set is not
  published. So most of these spellings prompt on their own account today,
  and this gate is the layer that does not have to change when the safe set
  does. It is a backstop by design rather than by accident - a PreToolUse
  hook runs *before* permission rules are evaluated, and an exit 2 blocks the
  call even where an allow rule would have approved it. Nothing here assumes
  a Bash tool call's shell outlives the call: it does not (verified on Claude
  Code 2.1.267 - `export X=1` in one call, `echo ${X:-UNSET}` in the next,
  prints UNSET), and every rule below reads one command string only.
* `~/secrets.yaml` is `$HOME/secrets.yaml` to bash and, to a check that read
  the word as typed, a directory called `~` inside the repository. A word
  that begins with `~` is outside the repository by definition here, whatever
  `HOME` happens to be.
* The redirection is not git's alone. Nine other allow rows in
  `.claude/settings.json` carry a trailing `:*` - "this command with any
  arguments" - and an output redirection is part of the string that rule
  matches, so `python3 scripts/run_tests.py >.claude/settings.json`
  truncated the settings file before a test was collected (bash opens the
  target first, so the file is emptied even when the command then fails)
  and `gh run view 1 --log >scripts/run_tests.py` overwrote the wrapper
  that carries the test rules, both with no prompt; the wrapper's own
  refusal list covers pytest options, never a redirection it is never
  passed. Those commands are named in `_GATED_PREFIXES`, and an output
  redirection in a segment that runs one of them is refused the way one on
  a git segment is. Descriptor forms, input redirections on these commands,
  pipes and a command no allow rule covers are left alone - that one prompts
  on its own. The rows with no `:*` (`ruff check .`, `ruff format --check .`,
  `python3 scripts/check_requirements_sync.py` and the seven branch-listing
  forms of `git branch`) are gated the same way; see `_EXACT_ROWS`.
* gh's `--jq` (`-q`) filter reads the environment. gh evaluates it with
  gojq, whose `env` builtin is the whole process environment, so
  `gh pr view 1 --json number --jq env` printed `GH_TOKEN` and every other
  exported variable under the `gh` allow rows with no prompt (gh 2.101.0),
  and no `Read` deny rule stands in front of a variable. `$ENV` carries a
  `$` and is already refused as a substitution; a filter that names the
  bare `env` is refused in every pflag spelling (`--jq F`, `--jq=F`, `-q F`,
  `-qF`, `-q=F`, `-wq F`), and so is a filter word bash would rewrite first
  (a brace, a glob), since `{e,}nv` reaches gh as `env`. A string literal
  `"env"` inside a filter is refused too; telling it apart means parsing jq.
  Filters that name fields (`--jq .title`, `.env`) are left alone, and gh's
  `--template` has no function that reads the environment.
* `xargs` hides the operands altogether. It appends the words it reads from
  standard input, or from the file `-a FILE` names, to the command it runs,
  so `xargs git diff <list.txt` is `git diff /dev/null ./secrets.yaml` when
  list.txt says so, and no scan of the string sees either path. The
  permission matcher's `:*` test accepts `xargs <prefix>` as readily as
  `<prefix>` (Claude Code 2.1.267), so nothing prompts either. `xargs` is
  refused in front of any command an allow row approves - git's rows, the
  `:*` prefixes and the exact rows - wherever it stands in the wrapper chain
  (`timeout 5 xargs git diff`, `nice xargs gh pr view`). `xargs -r git diff`
  does not begin `xargs git diff` and would prompt, and is refused with the
  rest, because the prompt would ask about operands it cannot show. In front
  of a command no rule covers (`git diff --name-only | xargs echo`) xargs
  prompts on its own and is left alone.
* A wrapper can be written as a path. The matcher cuts the first word at its
  last slash or backslash and steps over it when a wrapper's name is left, so
  `/usr/bin/timeout 5 ruff check . >out` is approved on `ruff check .` and is
  gated here like `timeout 5`. It steps over `./shim/nohup` just as readily,
  and bash then runs ./shim/nohup, so any spelling ending in a wrapper's name
  in front of an approved command is refused unless it is the bare name or
  the system's copy (`/usr/bin/<name>`, `/bin/<name>`); see `_spelled_wrapper`.
* `git checkout -b NAME START` is not only a new branch. Git writes START's
  tree over the working tree, and that tree carries its own
  `.claude/settings.json`, `.claude/hooks/` and `scripts/run_tests.py`: the
  `Edit` deny rows bind the Edit tool, not git. `git checkout -b x 00ff1e2`
  put back that commit's allow list (`ruff check` and `ruff format` with any
  arguments) and its test wrapper (which forwarded `--junitxml=PATH`), and
  deleted this file, which did not exist yet. The hook command is read from
  disk on every call, and one that fails to start is a non-blocking error,
  so every refusal here went with it. Any remote branch - an unreviewed PR head
  included - is a start point too. `git checkout -b NAME` with nothing after
  the name leaves the files alone and is still approved.
* `git add --pathspec-from-file=PATH` reads its pathspecs out of PATH, which
  can be any file on disk, and the first line that matches no file comes
  back in git's error (`fatal: pathspec 'SECRET=value' did not match any
  files`). Creating a file named after that line and running it again
  gives the next one, so the whole of `secrets.yaml` or `.env` is readable
  a line at a time past the `Read` deny rows.
* `git add -f` stages a file `.gitignore` leaves out, and once a file is in
  the index `git diff --cached` and `git show :PATH` print it whole, naming
  nothing this hook could check. `git add -f secrets.yaml .env config`
  followed by `git diff --cached` printed all three. So the file is stopped
  where it enters the index: `git add` is refused `--force` (and its
  abbreviations and any short cluster holding `f`) and any operand shaped
  like a file the `Read` deny rows withhold; the other withheld shapes are
  in `.gitignore`, so a plain `git add .` leaves them out; see
  `_stages_a_withheld_file`.
* git reads standard input too. Under `--stdin`, `git log`, `git show` and
  `git diff` take revisions from it, one per line, and the first line that
  is not a revision ends the run with `fatal: bad revision '<that line>'`,
  so `git log --stdin <.env` printed the first line of `.env` (issue #273).
  The target of a bare `<` on an allow-listed git command must be inside the
  repository, carry none of the names the `Read` deny rows withhold (plus
  the secret shapes the sibling gates refuse on sight), and be spelled out.
  `</dev/null`, here-strings, `<&N` and a revision list inside the
  repository (`git log --stdin <revs.txt`) are left alone; see
  `_reading_redirection`.

A command can also arrive as one quoted word that a program hands to a shell:
`bash -c 'git diff --no-index /dev/null .env'`, `sh -c`, `su -c`,
`script -qc '...'`, `flock FILE -c '...'`, or the value glued to an option
(`script -qc'git diff ...'`, `script --command='git diff ...'`). No word of
the string is `git` to the scans below, so the gated options inside it were
never read. In bypass and auto permission modes nothing prompts for the
program in front, and the owner's ruling on atomic-image-builder#772 is that
every gate refuses the protected action behind any wrapper whether or not
Claude Code would prompt. So each word that carries more than one word of its
own, or an option value, and names git, gh, python3 or ruff, is checked here
as a command line of its own, and a refusal there refuses the whole string;
see `_command_strings`. A string can turn extglob on for its own next line
(`bash -c $'shopt -s extglob\n/usr/bin/g@(i)t diff ...'`), so its extglob
groups are read as the `*` they match no more than when deciding whether it
names one (`_extglob_flattened`); the string is then refused for the pattern
as a top-level command is. That over-refuses a commit message which quotes a
refused option (`git commit -m "drop git diff --output"`), which is an `ask`
row and prompts anyway. Strings nested deeper than `_MAX_STRING_DEPTH`, or
more than `_MAX_STRING_CHECKS` of them in one call, are refused unread,
because Claude Code runs a command whose hook times out.

A shell with no script takes its commands from standard input. So when one in
the string reads a pipe or a redirection, each here-document body and what each
`echo` or `printf` prints is read as a command line as well (#809); see
`_printed_text`. What a file or another program feeds it cannot be read here.

A program in front that is neither a wrapper nor a gated command reaches the
same way without a string at all: `setarch x86_64 gh pr view 1 --json number
--jq env` and `strace -o /dev/null gh ... -q '$ENV'` run gh with the words
after them, and printed `GH_TOKEN` (#645). git was already read there, since
`_runs_git` counts a `git` anywhere in a segment; the other gated rows are
now read from every later word of such a command too (see `_gated_prefix`),
so `setarch x86_64 gh pr view 1 --json number --jq .number` still passes and
the same command with `--jq env` does not.

Two shapes of the corpus in issue #250 are decided here as *not reachable*
rather than refused, so that a later pass does not have to work them out again.
Each rests on a documented property of the permission matcher, not on a guess:

* Anything behind `env`. `env -i`, `env -C DIR` / `env --chdir=DIR`,
  `env --split-string=`, and `env -u NAME` all reach the tool, but `env` is
  not one of the wrappers the matcher steps over (`timeout`, `time`, `nice`,
  `nohup`, `stdbuf`, `command`, `builtin` and `noglob` are, and a `:*` row
  also matches `xargs <prefix>`), so a string beginning `env ` matches no
  allow row and prompts. `_splits_a_string` still refuses the `env -S`
  spelling, because that one hides a whole invocation inside a single word
  and a gate that cannot see the words cannot be said to have decided
  anything about them. `env -i`, `env -u GIT_CONFIG_*` and bash's `exec -c`
  in front of git are refused too, as are `unset`, `export -n` and
  `declare +x` of a `GIT_CONFIG_*` name before git (#705): each takes away
  the `safe.bareRepository=explicit` the settings env sets, which is the
  ruling on atomic-image-builder#772 that #699 applied to `-c safe.*`.
  `env -C DIR` / `--chdir=DIR` in front of git is refused as the `cd` it is
  (`_env_changes_directory`), whatever the folder, and so is `unshare -w DIR`
  / `-R DIR` / `--wd=DIR` / `--root=DIR` and any unique prefix of those long
  options (`_unshare_changes_directory`). `bwrap --chdir`, `nsenter --wd` /
  `-w` / `--wdns` / `-W`, `flatpak-spawn --directory` and any `systemd-run`
  (whose command starts in the home folder unless told otherwise) are refused
  the same way (`_wrapper_moves_git`), and so are the options that set, drop
  or swap git's environment: `bwrap --setenv` / `--unsetenv` / `--clearenv`,
  `flatpak-spawn --env` / `--unset-env` / `--clear-env` and `nsenter --env` /
  `-e`. When the payload's `cwd` is outside the
  checkout, git, gh, the test wrapper and ruff are refused, even after a
  `cd` back in the same string.
* git's own global options - `git -c diff.external=prog diff`,
  `--config-env`, `--exec-path` - which do reach git and do load a program.
  `Bash(git diff:*)` is `Bash(git diff *)`: the space is part of the rule, so
  the rule matches only a string that *begins* `git diff `. A global option
  stands before the subcommand, so `git -c ... diff` begins `git -c` and
  matches nothing. That holds in the default permission mode only, and
  the global options that undo `safe.bareRepository=explicit` are refused
  anyway (#699): `--git-dir` (either spelling), `--work-tree` and `--bare`
  name a repository outright, which the setting allows by design, and
  `-c` / `--config-env` with a key in the `safe` section (any case) override
  the settings env for one command. Each of those let a bare folder a branch
  commits run its `diff.*.textconv` program from `git log -p` with the env
  block set (git 2.47.3). Bypass and auto modes prompt for nothing, and the
  ruling on atomic-image-builder#772 is that a gate refuses the protected
  action however it is reached, as for the brace-built names below; see
  `_names_another_repository`. `GIT_DIR=` in front of git is the assignment
  refused above. Every other `-c` / `--config-env` key is refused as well,
  since `diff.external` and `core.fsmonitor` name a program themselves (the
  shared corpus rows `config-override-*`).

A brace-built command name (`{,git} diff`) begins `{,git}` and matches no
allow row either, and was once decided here as not reachable with them. It is
refused now (#650), with the other spellings of a name bash reads differently
from the way it is typed, because bypass and auto modes prompt for nothing and
the ruling on atomic-image-builder#772 is that a gate refuses the protected
action however it is reached. bash expands a brace group (`{git,}` is `git`,
`{git,diff}` is `git diff`), matches a wildcard path against the disk
(`/usr/bin/g?t` is /usr/bin/git) and decodes the escapes of `$'...'` (a hex
escape `x67` is `g`) before it looks a name up. `$'...'` is decoded before the
command is split (`_drop_quote_dollars`), so every check reads the word bash
passes on. A word holding a wildcard is read as each guarded command it can
match (`_glob_names`), so `/usr/bin/g?t diff ...` meets the git rules and
`ls /usr/bin/g*` still passes. That holds for a word with no `/` too
(#653): with a file named `git` in the working directory, `g?t` expands to
the word `git`, and bash looks that word up on PATH and runs /usr/bin/git,
not the file. A command word made of nothing but wildcards (`*`, `???`) runs
whichever file sorts first, so it is refused (`_wildcard_command`). A path
to gh, python3 or ruff (`/usr/bin/gh`) starts their rows as the bare name
does (`_gated_row`), as a path to git already did. A word whose unquoted
braces can make a guarded name is refused wherever it stands
(`_brace_built_name`), since the words a brace adds are not modelled;
`cat {a,b}.txt` makes none and passes.

The three rows with no `:*` were an open question in #250 and were decided in
#256: they are gated like the `:*` rows. A rule with no wildcard matches one
exact string. If the matcher compares the string with the redirection in it,
`ruff check . >path` matches nothing and prompts. But the matcher is also
documented to check a redirect target against the `Read`/`Edit` rules on its
own, which reads as the command half being matched *without* the redirection.
On that reading `ruff check . >custom_components/sensi/client.py` matches the
exact row, and the target is governed only by the `Edit` deny rows, which do
not name it. Refusing the redirection costs almost nothing, because nobody
needs lint output in a file, while the other reading leaves a live write. So
an output redirection on these commands is refused, and so are
`RUFF_OUTPUT_FILE=` in front of ruff and ruff's `--output-file`/`-o`.

No permission rule can close the rest. `deny` matching is by command prefix,
and every one of these is an option that can be written anywhere in the
argument list, so a rule can only ever name one spelling of one position.

Exit 2 blocks the call and returns the message on stderr to the agent. Every
other path exits 0: a gate that fails closed on its own bugs would make an
unparseable payload look like an attack. The one exception is time: Claude
Code runs the command when a hook outlives its timeout, so a decision still
being worked out after `_BUDGET_SECONDS` is a refusal, not a pass. A
`git diff --no-index /dev/null .env; true git git ...` padded to 200 KB used
to take minutes here and then run.
"""

from collections.abc import Iterator
import contextlib
import fnmatch
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import signal
import sys

_REPO = Path(__file__).resolve().parents[2]

# Whether the payload's `cwd`, the directory the Bash tool is in, lies outside
# the checkout. The tool keeps a `cd` from an earlier call, so a command that
# never says `cd` can still start outside any repository, where `git diff --
# notes.txt .env` falls back to --no-index and prints both files
# (Danathar/atomic-image-builder#949). Set once per call by `main`; read by
# every level of `_decide`.
_SESSION_OUTSIDE = False

# The allow-listed read-only subcommands. `git commit`, `git add` and the rest
# take none of the options below, and denying a brace or a glob inside a commit
# message would be a refusal with no threat behind it.
_GATED_SUBCOMMANDS = frozenset({"diff", "log", "show"})

# Compared against the name of a long option with any `=value` removed. The
# match is "this dangerous name starts with what was typed", so every
# abbreviation git would accept - `--no-inde`, `--outpu`, `--o` - is refused
# too, without this file having to track which abbreviations are ambiguous in
# which git version.
_REFUSED_LONG = ("no-index", "output", "orderfile")

# `-O` is `--orderfile` spelled short, and git accepts it clustered with other
# short options (`-tO/etc/passwd`), so the letter is looked for anywhere in the
# cluster rather than only at its head.
_REFUSED_SHORT = "O"

# shlex quotes and splits, and does nothing else: no brace expansion, no
# pathname expansion, no substitution. A word holding one of these characters
# is a word whose final form this script cannot see, and every one of them can
# rebuild a refused option out of pieces that are not refused -
# `--no-inde{x,x}`, `--outpu[t]`, `$F`, `$(printf -- --no-index)`. A brace is
# the one character here that bash sometimes leaves alone, so it is judged by
# `_brace_would_expand` below rather than by its presence.
_UNEXPANDED = "*?[]$`"

# Process substitution. bash replaces `<(command)` and `>(command)` with a
# /dev/fd path before git runs, so `git diff <(true) secrets.yaml` names a
# path outside the repository without spelling one, and git diff implies
# --no-index and prints secrets.yaml whole. shlex breaks the word at the `(`
# and hands back `<(` on its own, which carries none of `_UNEXPANDED` and
# resolves to a path inside the repository, so a word opening either way is
# refused by its prefix instead.
_PROCESS_SUBSTITUTION = ("<(", ">(")

# A `{`, then a `,` or a `..` somewhere after it, then a `}` somewhere after
# that. See `_brace_would_expand`.
_EXPANDING_BRACE = re.compile(r"\{.*(?:,|\.\.).*\}", re.DOTALL)

# A redirection operator as shlex hands it back: `punctuation_chars` glues a
# run of `<>&|` into one token, so `>`, `>>`, `>|`, `&>`, `&>>`, `>&`, `<`,
# `<<`, `<<<`, `<&` and `<>` each arrive whole, and the descriptor of `2>err`
# arrives as the token `2` before it. `|`, `|&`, `&&` and `||` carry no angle
# bracket and stay the separators they are; `<(` and `>(` carry a `(` and are
# the process substitutions above. See `_writing_redirection`.
_REDIRECTION = re.compile(r"^[<>&|]*[<>][<>&|]*$")

# The descriptor bash reads off the front of a redirection: the digits of
# `2>err`, or the `{name}` of `{fd}>file`, which allocates a descriptor into a
# variable. Named so the refusal can quote the spelling as typed.
_DESCRIPTOR = re.compile(r"^(?:[0-9]+|\{[A-Za-z_][A-Za-z0-9_]*\})$")

# What a `<` on git must not feed it. The names are the `Read` deny rows of
# .claude/settings.json (`secrets.yaml`, `.env`, `config/**`) plus the secret
# shapes the sibling repositories' gates refuse on sight, so a key dropped
# beside the checkout is not readable the day before a deny row names it.
_DENIED_READ_NAMES = frozenset(
    {"secrets.yaml", ".env", "cosign.key", "id_rsa", "id_ed25519"}
)
_DENIED_READ_SUFFIXES = (".pem", ".p12")
_DENIED_READ_DIRECTORY = "config"

# The tokens that end one simple command and begin the next, so that a
# redirection is charged to the command it is written in: `echo x >out; git
# diff HEAD` is echo's redirection, `git diff HEAD | jq . >out` is jq's. A
# newline is whitespace to shlex and never a token of its own, so
# `_newlines_to_separators` rewrites an unquoted one to `;` before the lexer
# runs. It used to be left alone, on the reading that merging two lines into
# one segment could only over-refuse; for a redirection that is true, and for
# an assignment it is the other way round -- `echo hi\nGIT_EXTERNAL_DIFF=prog
# git diff HEAD` put the assignment in the middle of a segment, where it is
# not a *leading* one and no rule below reads it.
_SEPARATORS = frozenset({";", "&", "&&", "|", "||", "|&", "(", ")"})

# The characters shlex glues into one word when they stand together; see
# `_punctuation_pieces`.
_PUNCTUATION = frozenset("();<>|&")

# The start of an extglob pattern in the quote-masked command: a run of word
# characters ending in an unquoted `@ + ! ? *` that touches a `(`. Group 1 is
# the word typed before the `(`, so the refusal can name it. Read off the
# masked string, not the lexed words, so `! (git diff HEAD)` - a negated
# subshell, with a space the lexer drops - is not one. The lookbehind starts
# the match only where a run begins: without it the search retried from every
# character of a long run and scanned to its end each time, and a 150 KB
# quoted word took longer than Claude Code's hook timeout, after which the
# command runs unchecked.
_EXTGLOB_START = re.compile(r"(?<![^\s;&|()<>])([^\s;&|()<>]*[@+!?*])\(")

# The allow rows of `.claude/settings.json` that carry a trailing `:*`, other
# than git's, which `_runs_git` covers: each is a command prefix the
# permission layer approves with any arguments after it, and a shell output
# redirection is part of "any arguments". `test_git_file_argument_gate.py`
# derives this list from the settings file rather than restating it, so a
# rule added there fails until it is listed here. None of these commands takes
# a flag that names a file to write: `scripts/run_tests.py` refuses the pytest
# options that do (see its header), `scripts/pr_metrics.py` takes `--limit`,
# `--since`, `--repo` and `--json`, and the `gh` read verbs print to stdout.
_GATED_PREFIXES = (
    ("python3", "scripts/run_tests.py"),
    ("python3", "scripts/pr_metrics.py"),
    ("gh", "pr", "view"),
    ("gh", "pr", "diff"),
    ("gh", "pr", "list"),
    ("gh", "issue", "view"),
    ("gh", "issue", "list"),
    ("gh", "run", "view"),
    ("gh", "run", "list"),
)

# The allow rows with no `:*`, each of which matches one exact string. They are
# gated the same way (decided in #256). If the permission matcher compares the
# string with a redirection in it, `ruff check . >path` matches no row and
# prompts, and refusing it costs nothing, because nobody needs lint output in
# a file. If the matcher checks the redirect target against the file rules on
# its own and compares only the command half, the same string matches the
# exact row and writes any path the `Edit` deny rows do not name. The
# documentation reads both ways, and refusing costs almost nothing, so the
# hook refuses. Ruff's own ways to write a file are refused with it: its
# `--output-file`/`-o` flag, and `RUFF_OUTPUT_FILE=` as a leading assignment,
# which the assignment rule for these prefixes already refuses. The
# `git branch` rows are exact so that `-D`, `-f` and `-M` prompt (#687); a
# redirection on them is refused by `_runs_git` as well, and listing them here
# keeps this tuple equal to the settings file's exact rows.
# `test_git_file_argument_gate.py` derives this list from the settings file
# too.
_EXACT_ROWS = (
    ("ruff", "check", "."),
    ("ruff", "format", "--check", "."),
    ("python3", "scripts/check_requirements_sync.py"),
    ("git", "branch"),
    ("git", "branch", "-a"),
    ("git", "branch", "-r"),
    ("git", "branch", "-v"),
    ("git", "branch", "-vv"),
    ("git", "branch", "--list"),
    ("git", "branch", "--show-current"),
)

# Words that stand before the name of the command they run and are not part
# of the prefix an allow rule matches, the way a leading `NAME=value` is not:
# `time python3 scripts/run_tests.py >out` is the wrapper's redirection.
#
# The list is Claude Code's own - the wrappers its permission matcher steps
# over before matching a rule (`timeout`, `time`, `nice`, `stdbuf`, `nohup`,
# `command`, `builtin`, `noglob`, in 2.1.267) - plus `xargs`, which its `:*`
# test accepts in front of a prefix (`xargs git diff` matches
# `Bash(git diff:*)`), and `env` and `exec`, which it does not step over.
# Keeping it narrower than the matcher's was the bug: `time` was here and
# `timeout` was not, so `time python3 scripts/run_tests.py >out` was refused
# while `timeout 5 python3 scripts/run_tests.py >out` was not, and the
# matcher steps over both. A wrapper this hook lists and the matcher does
# not costs nothing, because the string prompts anyway; one the matcher lists
# and this hook does not is a hole. `xargs` in front of an allow-listed
# command is refused outright, by `_xargs_runs`, since stepping over it is
# not enough: the operands it adds are not in the string.
#
# A wrapper is recognised by its last path component, as the matcher
# recognises it: 2.1.267 compares `n[0]?.replace(/^.*[\\/]/, "")`, cutting
# at a `\` as well as a `/`, so it steps over `/usr/bin/timeout 5` as it
# does `timeout 5`. Compared whole here, `/usr/bin/timeout 5 ruff check .
# >out` named no wrapper, the gated prefix behind it was never looked for,
# and the redirection passed. The matcher steps over *any* path that ends in
# a wrapper's name, though, and the file at that path is what bash runs:
# `./shim/nohup git diff HEAD` is approved as `git diff HEAD` and runs
# ./shim/nohup, which anything in the tree could have written. So only the
# system's own copies, `/usr/bin/<name>` and `/bin/<name>`, are stepped
# over; every other spelling that ends in a wrapper's name in front of an
# approved command is refused by `_spelled_wrapper`, whether a literal path,
# one the shell builds (`$D/timeout`), or one whose `\` bash removes before
# the matcher's cut would (`/usr/bin\timeout` runs `/usr/bintimeout`).
#
# A wrapper's own options are still not modelled. `env -i python3 ...` matches
# no allow rule (see the header: `env` is not a wrapper the matcher steps
# over), and a leading assignment written after a wrapper's operand -
# `timeout 5 PYTHONPATH=/evil python3 ...` - is itself what stops the rule
# matching, so neither needs a rule of its own here.
_COMMAND_WRAPPERS = frozenset(
    {
        "time",
        "timeout",
        "nice",
        "nohup",
        "stdbuf",
        "command",
        "builtin",
        "noglob",
        "xargs",
        "env",
        "exec",
    }
)

# The reserved words bash reads before the command of a compound statement:
# `if true; then HOME=planted; git diff; fi` runs `HOME=planted` as a command
# of its own, so the keyword is not the command name. Read as one, it hid the
# assignment, an `unset GIT_CONFIG_COUNT` or a `cd /tmp` from every check that
# reads a segment's command (`{ HOME=planted; git diff; }` ran a planted
# diff.external program, git 2.47.3). `for`, `select` and `case` are not here:
# the word after them is a loop variable or a subject, not a command.
_LEADING_RESERVED_WORDS = frozenset(
    {"!", "if", "elif", "then", "else", "while", "until", "do", "{"}
)
# Two more reserved words open a command with a word that is not its name.
# `function f { HOME=planted; }; f; git diff` defines `f` as `f() { ...; }`
# does, and `coproc HOME=planted git diff` (or `coproc C { ...; }`) runs the
# command in the background with the assignment still in front of git; both
# ran a planted diff.external program (#728). `_command_words` steps over
# `function` with the name after it, and `coproc` with a NAME before `{`.
#
# The options of the wrappers bash runs in the current shell, which
# `_command_words` steps over while no command word has been read. The `time`
# keyword takes `-p` (POSIX output) and `--`; `command` takes `-p` (default
# PATH) and `--`; `builtin` takes `--`. Read as the command name, the option
# hid what came after it: `time -p HOME=planted git diff` ran a planted
# diff.external program, and `command -p unset GIT_CONFIG_COUNT` took the
# settings env away before a later git (#728). `command -v` and `-V` only
# print, and the other wrappers exec a program, which cannot be a builtin.
_IN_SHELL_WRAPPER_OPTIONS = {
    "time": frozenset({"-p", "--"}),
    "command": frozenset({"-p", "--"}),
    "builtin": frozenset({"--"}),
}

# Everything up to the last `/` or `\` of a word: the matcher's own pattern.
_PATH_HEAD = re.compile(r"^.*[\\/]")


def _wrapper_name(word: str) -> str:
    """Return `word` as the matcher reads a wrapper: its last path component."""

    return _PATH_HEAD.sub("", word)


def _is_system_wrapper(word: str) -> bool:
    """Whether `word` is a wrapper's bare name or the system's own copy of it."""

    return any(
        word.startswith(directory) and word[len(directory) :] in _COMMAND_WRAPPERS
        for directory in ("", "/usr/bin/", "/bin/")
    )


# An assignment as bash's grammar spells it, which is wider than `NAME=value`:
# `NAME+=value` appends, and *creates* the variable when it is unset, so
# `GIT_EXTERNAL_DIFF+=prog git diff HEAD~1 HEAD` puts exactly the same program
# in git's environment. Splitting on the first `=` and asking whether the left
# half is an identifier answered no for that one, because the left half was
# `GIT_EXTERNAL_DIFF+`, and the word went on to be read as the command's name.
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\[[^\]]*\])?\+?=")

# `export NAME=value`, and the three builtins that spell the same thing with a
# flag. Bash applies what they set to every command it runs later in the same
# string, so the assignment reaches a git invocation that carries none of its
# own: `export GIT_EXTERNAL_DIFF=prog; git diff HEAD~1 HEAD` runs prog once per
# changed path. A builtin that assigns a value is refused whatever its options
# say, because a value given to a name that is already exported reaches every
# later command however the builtin was spelled (`readonly PATH=/x` included).
# Only a bare name - no value - has its options read, since what a bare name
# does depends on them: `export NAME`, `declare -x NAME` and `typeset -x NAME`
# export it for a later assignment, while `declare NAME`, `readonly NAME`,
# `export -n NAME` and `declare +x NAME` do not (bash 5.3).
#
# `local` is one of them: a `local HOME=/tmp` in a function keeps HOME
# exported to the git that function runs.
_EXPORT_BUILTINS = frozenset({"export", "declare", "typeset", "readonly", "local"})

# The git allow rows of `.claude/settings.json`, as the words after `git` that
# each rule approves with any arguments after them. `_GATED_SUBCOMMANDS` above
# is the narrower set whose *options* do file I/O; this is every prefix a rule
# approves, which is the set a substitution can ride in on. The whole prefix
# counts, not just the subcommand: `Bash(git checkout -b:*)` approves
# `git checkout -b topic` and not `git checkout $(...)`, which prompts, and a
# refusal there would take away the prompt the user could have answered.
# `test_git_file_argument_gate.py` derives this from the settings file, so a
# git row added there fails until it is here.
_ALLOWED_GIT_PREFIXES = (
    ("status",),
    ("diff",),
    ("log",),
    ("show",),
    ("add",),
    ("checkout", "-b"),
)

# `git add --pathspec-from-file=PATH` reads its pathspecs out of PATH, which
# can be any file on disk, and the first line that matches nothing comes back
# in git's own error: `fatal: pathspec 'SECRET=value' did not match any files`.
# Compared the way `_REFUSED_LONG` is, so `--pathspec-fr` is refused too. Of the
# allow-listed subcommands only `git add` takes the option (git 2.47.3).
_PATHSPEC_FILE = "pathspec-from-file"

# `git add --force` stages a gitignored file, and the index is readable by
# `git diff --cached` and `git show :PATH`, which name no path at all. Compared
# the way `_PATHSPEC_FILE` is, so `--fo` is refused too; git add has no short
# option that takes an argument, so an `f` anywhere in a short cluster is -f.
_FORCE = "force"

# `safe.bareRepository=explicit` in the `env` block of `.claude/settings.json`
# stops git from using a bare repository it finds by itself, which is how a
# branch that commits one gets its `diff.*.textconv` program run by `git log
# -p`. A repository named on the command line is allowed by design, and these
# global options name one: `git --git-dir=evil log -p` and `git --bare log -p`
# inside the folder both ran the program with the env block set (git 2.47.3,
# #699). `--work-tree` points git at files outside the checkout. git matches
# global options exactly, not by prefix, so these are compared whole, with
# any `=value` removed.
_NAMED_REPOSITORY = frozenset({"--git-dir", "--work-tree", "--bare"})

# `-c KEY=VALUE` and `--config-env KEY=ENVVAR` set config for one command, at
# the same level as the `GIT_CONFIG_*` variables of the settings file, and the
# later value wins: `git -c safe.bareRepository=all -C evil log -p` ran the
# program too. Other keys name a program for git to run as readily:
# `git -c diff.external=/tmp/evil diff` and `git -c core.fsmonitor=/tmp/evil
# status` run /tmp/evil, in any case of the key (the shared corpus rows
# `config-override-*`). Which keys are safe is not modelled, so every `-c`
# and `--config-env` among git's global options is refused.
_CONFIG_OPTIONS = frozenset({"-c", "--config-env"})

# git's global options that take their value as the next word, so the walk in
# `_global_override` steps over the value instead of reading it as the
# subcommand and stopping there (`git -C evil --bare log`).
_GIT_VALUE_OPTIONS = frozenset(
    {
        "-C",
        "-c",
        "--config-env",
        "--git-dir",
        "--work-tree",
        "--namespace",
        "--attr-source",
        "--super-prefix",
    }
)

# The variables the `env` block of `.claude/settings.json` sets are
# `GIT_CONFIG_COUNT`, `GIT_CONFIG_KEY_0` and `GIT_CONFIG_VALUE_0`. Taking them
# out of git's environment undoes `safe.bareRepository=explicit` as completely
# as `-c safe.bareRepository=all` does: `unset GIT_CONFIG_COUNT; git log -p`,
# `export -n GIT_CONFIG_COUNT; git log -p`, `env -u GIT_CONFIG_COUNT git log
# -p`, `env -i git log -p` and `exec -c git log -p` each ran the planted
# program inside the bare folder with the env block set (git 2.47.3, #705).
# Removing only the key or the value makes git fail ("unable to parse
# command-line config"), but every name with the prefix is refused: no
# ordinary command clears one, so over-refusing here costs nothing.
_SETTINGS_ENV_PREFIX = "GIT_CONFIG_"

# The names whose value decides which config git loads or which program a
# command name runs, and that are already exported when a Bash call starts:
# the settings env above, `HOME` and `PATH` in every session, and
# `XDG_CONFIG_HOME` wherever the desktop sets it. Giving one of them a value
# reaches every later command of the string with no export in sight, so
# `GIT_CONFIG_COUNT=0; git log -p` undoes `safe.bareRepository=explicit`,
# `HOME=planted; git diff HEAD~1 HEAD` loads `planted/.gitconfig`, and
# `PATH=planted; git log -1` runs `planted/git` (each ran a planted program on
# git 2.47.3, #713). A name outside the list is left alone, as the shared
# corpus asks (`TZ=UTC; git log -1` is allowed): a stand-alone assignment to a
# name nothing exported sets a shell variable no child sees, which is why
# `declare GIT_EXTERNAL_DIFF; GIT_EXTERNAL_DIFF=prog; git diff HEAD` stays
# allowed and only the `GIT_CONFIG_*` names of the settings env count.
_REACHING_NAMES = frozenset({"HOME", "PATH", "XDG_CONFIG_HOME"})

# The builtins that assign the name they are given, and so reach later
# commands as a stand-alone `NAME=value` does: `read -r HOME <<< planted`,
# `printf -v HOME %s planted`, `mapfile -t PATH < list`, `getopts o HOME`,
# `let HOME=1`, and the loop variable of `for` and `select`. Every operand of
# these is read as a name that may be assigned, whatever the options say;
# `read -p HOME` would be over-refused, and that is the cheap direction.
_ASSIGNING_BUILTINS = frozenset(
    {"read", "mapfile", "readarray", "printf", "getopts", "let", "for", "select"}
)

# `git --shallow-file FILE` reads FILE as the list of shallow commits and
# prints the first line it cannot parse: `git --shallow-file .env log -1`
# printed `fatal: bad shallow line: ` and the first line of .env (git 2.47.3,
# #713), past the `Read` deny rule. It is refused wherever it stands among
# git's global options.
_READS_A_FILE = frozenset({"--shallow-file"})

# The long options of GNU env that take their value as the next word, so the
# walk in `_env_clears_settings` steps over the value. A long option may be
# written as any unambiguous prefix of its name.
_ENV_VALUE_LONG = ("--chdir", "--split-string", "--argv0")

# `env -S "..."` (--split-string) splits a quoted string into a command of its
# own. The words inside it are one word to any scan of the string, so a git
# invocation written there is invisible to everything below.
_ENV_SPLIT_STRING = re.compile(r"^-S|^--split-string")

# The command names this hook gates, for the two tests that have to ask "would
# this string reach one of them" without being able to see the words.
_GUARDED_NAME = re.compile(r"\b(git|gh|python3|ruff)\b")
# What bash drops from a word before it looks the name up; see `_names_guarded`.
_UNQUOTE = re.compile(r"""[$"'\\]""")
# The same names, for the tests that read one word rather than search a string.
_GUARDED_NAMES = ("git", "gh", "python3", "ruff")
# What splits a command string into the words `_names_guarded` reads one at a
# time. Reading more words than the shell would can only over-refuse.
_STRING_WORD = re.compile(r"[\s;&|()<>`=]+")
# The characters that open an extglob group when a `(` touches them; see
# `_extglob_flattened`.
_EXTGLOB_OPENERS = frozenset("@?*+!")

# A command name the shell builds before it looks the name up (#650). bash
# expands a brace group in any unquoted word, so `{git,}` is `git`, `g{i,x}t`
# is `git gxt` and `{f..h}it` is `fit git hit`, and each of them runs git.
# `_BRACE_GROUP` finds an innermost group, one with no brace inside it; a group
# with no comma and no `..` sequence is literal to bash (`{x}`, `HEAD@{1}`),
# and its braces are swapped for the two stand-ins below so that the group
# around it can still be read. A word that would make more than
# `_MAX_BRACE_FORMS` words is not listed out; see `_brace_names`.
_BRACE_GROUP = re.compile(r"\{([^{}]*)\}")
_BRACE_SEQUENCE = re.compile(
    r"(-?[0-9]+|[A-Za-z])\.\.(-?[0-9]+|[A-Za-z])(?:\.\.-?[0-9]+)?"
)
# A number a wrapper takes before the command it runs: `timeout 5`,
# `timeout 1.5m`, `nice -n 5`; see `_wildcard_command`.
_WRAPPER_NUMBER = re.compile(r"[+-]?[0-9.]+[smhd]?")

_LITERAL_OPEN = "\ue000"
_LITERAL_CLOSE = "\ue001"
_MAX_BRACE_FORMS = 32

# A bracket expression of a wildcard: `[abc]`, `[!a]`, `[^a]`, `[[:alpha:]]`.
# Each matches one character, so `_glob_names` reads it as `?`, which matches
# every character bash's would and more.
_GLOB_BRACKET = re.compile(r"\[[!^]?\]?(?:\[:[a-z]+:\]|[^\]])*\]")

# The backslash escapes bash decodes inside `$'...'`: octal `\NNN`, `\xHH`,
# `\uHHHH`, `\UHHHHHHHH`, a control character `\cX`, and the one-letter forms
# below. Any other backslash is kept as typed, as bash keeps it.
_ANSI_C_ESCAPE = re.compile(
    r"\\(?:([0-7]{1,3})|x([0-9A-Fa-f]{1,2})|u([0-9A-Fa-f]{1,4})"
    r"|U([0-9A-Fa-f]{1,8})|c(.)|(.))",
    re.DOTALL,
)
_ANSI_C_LETTERS = {
    "a": "\a",
    "b": "\b",
    "e": "\x1b",
    "E": "\x1b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "v": "\v",
    "\\": "\\",
    "'": "'",
    '"': '"',
    "?": "?",
}

# A word that holds a command line of its own: the quoted string `bash -c`,
# `su -c`, `script -c` or `flock FILE -c` hands a shell. Whitespace, the
# shell's own punctuation and quotes all count; reading more words than the
# shell would can only over-refuse.
_COMMAND_STRING = re.compile(r"[\s;&|()<>`'\"]")

# A short-option cluster, whose letters may end in one that takes the rest of
# the word as its value (`script -qc'git diff ...'`). Which letter does is not
# modelled. The guarded name has to end at a word boundary, so inside a run of
# letters it can only end where the cluster does, and only a few cuts are read.
_SHORT_CLUSTER = re.compile(r"-[A-Za-z0-9]+")
_GUARDED_START = re.compile(r"(?:git|gh|python3|ruff)\b")

# How deep a string may sit inside another (`bash -c "sh -c '...'"`), and how
# many strings one call may hold, before the command is refused unread.
# Claude Code runs a command whose hook times out, so the work is bounded.
_MAX_STRING_DEPTH = 4
_MAX_STRING_CHECKS = 16

# How long one decision may take. Claude Code runs the command when the hook
# times out, so a command still being read when this runs out is refused.
_BUDGET_SECONDS = 10


class _OverBudget(Exception):
    """Raised by the alarm once a decision has run past `_BUDGET_SECONDS`."""


def _over_budget(signum: int, frame: object) -> None:
    raise _OverBudget


# Ruff's own file-writing flag, `--output-file PATH` / `--output-file=PATH`,
# and its short `-o`, which clap also takes attached (`-oPATH`) or at the end
# of a cluster of short flags (`-qo PATH`). The letter is looked for anywhere
# in a short cluster, as `-O` is for git.
_RUFF_OUTPUT_FLAG = re.compile(r"^--output-file(=|$)|^-[A-Za-z]*o")

# gojq's `env` builtin as a word of a jq filter: `env` with no identifier
# character on either side and no `.` before it, since `.env` is a field of the
# JSON gh fetched. A `$` before it is `$ENV`, which the substitution rule
# already refuses.
_JQ_ENV = re.compile(r"(?:^|[^A-Za-z0-9_.$])env(?![A-Za-z0-9_])")

# What bash rewrites in an unquoted word before gh reads it: a glob matches
# names on disk (a file called `env` turns `e?v` into `env`), and a brace is
# tested by `_brace_would_expand`.
_GLOB = frozenset("*?[")


def _gh_filter_reads_env(segment: list[str], twins: list[str]) -> str | None:
    """Return the gh `--jq` filter word in `segment` that can read the environment.

    gh parses its flags with pflag, so the filter is the word after `--jq` or
    `-q`, the rest of `--jq=F`, or whatever follows the `q` of a short cluster
    (`-qF`, `-q=F`, `-wq F`). A `q` behind a flag that takes a value (`-Rq`)
    is read as the filter too, which refuses a repository name only when it
    spells `env`. The quote-masked twin tells a brace or glob bash would
    expand from a quoted one gh receives as typed.
    """

    expecting = False
    for word, twin in zip(segment, twins, strict=True):
        text = None
        if expecting:
            text, expecting = word, False
        elif word == "--jq":
            expecting = True
        elif word.startswith("--jq="):
            text = word[len("--jq=") :]
        elif word.startswith("-") and not word.startswith("--") and "q" in word:
            text = word[word.index("q") + 1 :].removeprefix("=")
            if not text:
                expecting = True
                continue
        if text is None:
            continue
        if _JQ_ENV.search(text) or _brace_would_expand(twin) or _GLOB & set(twin):
            return word
    return None


def _brace_would_expand(word: str) -> bool:
    """Whether bash would brace-expand `word` before git sees it.

    The test is deliberately cruder than bash's own: a `{`, then a `,` or a
    `..` anywhere after it, then a `}` anywhere after that. Every expansion
    bash performs has that shape, so nothing bash would rewrite is called
    literal. Git's own revision syntax - `HEAD@{1}`, `main@{upstream}`,
    `@{-1}`, `@{2.days.ago}` - has no comma and no `..` inside the braces and
    stays allowed, as does a `{` that never closes, which bash leaves alone.

    No nesting or matching is tracked, on purpose. A depth counter that closes
    a brace at the first `}` misses the comma in `{--src-prefix=x},--no-index}`,
    which bash expands to `--src-prefix=x}` and `--no-index` (the `{` pairs
    with the *last* `}` it can), and every refinement toward bash's real
    matching rule is a chance to disagree with it in some other direction.
    Over-refusing is the safe direction: `HEAD@{2}..HEAD@{1}` is refused too,
    though bash would not expand it, and the refusal says to write
    `HEAD~2..HEAD~1`.

    `${VAR}` is refused as well - a runtime-built argument this script cannot
    inspect. The `$` in `_UNEXPANDED` refuses it first; this is the same
    answer by another route.

    The word checked is the shlex token: bash's word boundaries with the quote
    marks removed. Removing quotes never removes a brace, a comma or a dot, so
    a word bash would expand still has the shape here, and a quoted comma
    (`{a",",b}`) or a quoted operator (`{a';',b}`) cannot hide it. A fully
    quoted `"{a,b}"`, which bash leaves alone, is refused as the price of
    that.
    """

    return "${" in word or _EXPANDING_BRACE.search(word) is not None


def _mask_quotes(command: str) -> str:
    """Return the command with every quoted or escaped character replaced by `Q`.

    shlex removes the quotes as it splits, so the `;` of `git diff ';' >out`
    arrives as the same word as the `;` of `git diff; >out`, and a split that
    read it as a separator put the redirection in a segment with no git in it
    while bash handed git a literal `;` and truncated the file (review on
    #239). The masked copy keeps every quoted region the same length and free
    of shell syntax, so lexing it the same way gives one word per real word,
    and a word that is a separator in the masked copy is one bash would
    honour; a quoted one is not.
    """

    masked: list[str] = []
    quote = ""
    escaped = False
    for char in command:
        if escaped:
            escaped = False
            masked.append("Q")
        elif quote:
            if char == quote:
                quote = ""
            elif quote == '"' and char == "\\":
                escaped = True
            masked.append("Q")
        elif char == "\\":
            escaped = True
            masked.append("Q")
        elif char in "'\"":
            quote = char
            masked.append("Q")
        else:
            masked.append(char)
    return "".join(masked)


def _join_continuations(command: str) -> str:
    r"""Return the command with every backslash-newline removed as bash removes it.

    bash drops an unquoted `\<newline>` pair, and one inside double quotes, as
    it reads the line - before any word exists, before `_newlines_to_separators`
    would see a newline. shlex keeps the pair inside the word, so
    `git diff HEAD --outp\<newline>ut=cosign.pub` arrived here as two segments
    (`--outp` and `ut=cosign.pub`), neither a refused option, while bash handed
    git `--output=cosign.pub` and truncated the file (found on
    atomic-image-builder#481). Inside single quotes the pair is two literal
    characters and stays; the quote state is walked here rather than read off
    `_mask_quotes`, which masks the pair to `QQ` in every quoting.
    """

    kept: list[str] = []
    quote = ""
    index = 0
    length = len(command)
    while index < length:
        char = command[index]
        if quote == "'":
            if char == "'":
                quote = ""
            kept.append(char)
            index += 1
            continue
        if char == "\\" and index + 1 < length:
            if command[index + 1] == "\n":
                index += 2
                continue
            kept.append(char)
            kept.append(command[index + 1])
            index += 2
            continue
        if quote == '"':
            if char == '"':
                quote = ""
        elif char in "'\"":
            quote = char
        kept.append(char)
        index += 1
    return "".join(kept)


class _Unreadable(Exception):
    """A command this hook cannot read the way bash does; the message says why."""


# A `#` starts a comment where it begins a word after whitespace or at the
# start of the string. One straight after an operator (`;#`) is kept as a word,
# which can only over-refuse; one after a `)` may be inside a word
# (`$(date)#x`), where bash reads it as text.
_COMMENT_AFTER = " \t\n"
# The spellings that can make an unquoted `<<` something other than a
# here-document: arithmetic (`((`, `$((`, `$[`) reads it as a shift, and a
# `${...}` as text of a pattern. Telling those apart from a here-document is
# not modelled, so a string that has both is refused.
_SHIFT_CONTEXTS = ("((", "$[", "${")
# The characters that end the delimiter word of a `<<`.
_WORD_END = " \t\n;&|()<>"


def _strip_comments(command: str, documents: list[str] | None = None) -> str:
    r"""Return the command with every comment and here-document body removed.

    A `#` that begins a word starts a comment bash drops through the end of
    the line, so `python3 scripts/run_tests.py # output > file` opens nothing
    and must not be refused for the `>` in the comment. Inside a comment a
    quote opens nothing and a backslash joins no line: `git log -1 # it's`
    followed by a second line runs that line, and a reader that opened a
    quote at the apostrophe read the line as data. So this runs first, on the
    command as typed, walking the quote state itself; a `\<newline>` outside
    a comment is kept for `_join_continuations`, and a `#` after one still
    starts a comment, as it does once bash has joined the lines.

    A here-document body is the standard input of its command, not shell
    syntax: a quote or a `#` in it is text, and a line between two bodies runs
    (`git log -1 <<EOF`, `it's`, `EOF`, then a second git line). Each body is
    cut out through its delimiter line, and added to `documents` when given,
    since a shell that reads one runs it. An unquoted delimiter leaves `$(...)`
    and backticks in the body live, and their commands would be cut out with
    it, so a body that holds one is refused; with a quoted delimiter
    (`<<'EOF'`) the body is literal. A `<<` beside arithmetic or a `${` may be
    a shift rather than a here-document, and cutting out lines bash runs would
    hide them, so that string is refused too.
    """

    kept: list[str] = []
    bodies: list[tuple[str, bool, bool]] = []
    quote = ""
    last = "\n"
    index = 0
    length = len(command)
    # Where a `#` is no comment although a blank stands before it: inside a
    # `${...}` (a pattern, `${x# #}`) and inside `((...))` arithmetic. Inside
    # backticks a comment ends at the closing backtick, not at the newline.
    braces = 0
    arithmetic = 0
    backticks = False
    while index < length:
        char = command[index]
        if quote:
            step = 2 if quote == '"' and char == "\\" else 1
            if char == quote:
                quote = ""
            kept.append(command[index : index + step])
            index += step
            continue
        if char == "\\":
            kept.append(command[index : index + 2])
            if command[index + 1 : index + 2] != "\n":
                last = "\\"
            index += 2
            continue
        if char == "#" and last in _COMMENT_AFTER and not (braces or arithmetic):
            end = command.find("\n", index)
            tick = command.find("`", index) if backticks else -1
            if tick != -1 and (end == -1 or tick < end):
                end = tick
            index = length if end == -1 else end
            continue
        if char == "$" and command.startswith("{", index + 1):
            braces += 1
            kept.append("${")
            last = "{"
            index += 2
            continue
        if command.startswith("((", index) and not arithmetic:
            arithmetic = 2
            kept.append("((")
            last = "("
            index += 2
            continue
        if arithmetic and char in "()":
            arithmetic += 1 if char == "(" else -1
        if braces and char == "}":
            braces -= 1
        if char == "`":
            backticks = not backticks
        if char == "$" and command.startswith("'", index + 1):
            end = _ansi_c_end(command, index + 2)
            stop = length if end is None else end + 1
            kept.append(command[index:stop])
            last = "'"
            index = stop
            continue
        if (
            command.startswith("<<", index)
            and not command.startswith("<<<", index)
            and last != "<"
        ):
            if any(context in command for context in _SHIFT_CONTEXTS):
                raise _Unreadable(
                    "the command has a `<<` and also arithmetic or a `${`, where "
                    "`<<` is a shift and not a here-document. This hook cuts a "
                    "here-document's body out before it reads the command, and "
                    "cutting out lines bash runs would hide them. Run the two "
                    "parts as separate commands."
                )
            end, delimiter, quoted = _here_document_delimiter(command, index)
            strip_tabs = command.startswith("<<-", index)
            bodies.append((delimiter, strip_tabs, quoted))
            # The `-` of `<<-` belongs to the operator. Left in, the later
            # word split reads `-EOF` as an option of the command.
            kept.append("<<" + command[index + (3 if strip_tabs else 2) : end])
            index = end
            continue
        if char in "'\"":
            quote = char
        kept.append(char)
        last = char
        index += 1
        if char == "\n":
            index = _skip_here_documents(command, index, bodies, documents)
    return "".join(kept)


def _here_document_delimiter(command: str, start: int) -> tuple[int, str, bool]:
    """Read the delimiter of the `<<` or `<<-` at `start`.

    Return the index just past the delimiter word, the delimiter as bash
    compares it (quotes and backslashes removed), and whether any part of it
    was quoted, which makes the body literal.
    """

    index = start + 2
    if command.startswith("-", index):
        index += 1
    while index < len(command) and command[index] in " \t":
        index += 1
    delimiter: list[str] = []
    quoted = False
    quote = ""
    while index < len(command) and (quote or command[index] not in _WORD_END):
        char = command[index]
        index += 1
        if char == quote:
            quote = ""
        elif quote:
            delimiter.append(char)
        elif char in "'\"":
            quote = char
            quoted = True
        elif char == "\\":
            delimiter.append(command[index : index + 1])
            index += 1
            quoted = True
        else:
            delimiter.append(char)
    if not delimiter:
        raise _Unreadable(
            "a `<<` names no here-document delimiter, which bash reads as a "
            "syntax error. Rewrite the command."
        )
    return index, "".join(delimiter), quoted


def _skip_here_documents(
    command: str,
    index: int,
    bodies: list[tuple[str, bool, bool]],
    documents: list[str] | None = None,
) -> int:
    """Return the index past the bodies that start at `index`, in order.

    Each body runs through the line that is its delimiter (leading tabs
    dropped for `<<-`), or to the end of the string when no line is. `bodies`
    is emptied, and each body's text added to `documents` when given.
    """

    for delimiter, strip_tabs, quoted in bodies:
        lines: list[str] = []
        for line in command[index:].split("\n"):
            index += len(line) + 1
            if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                break
            lines.append(line.lstrip("\t") if strip_tabs else line)
        body = "\n".join(lines).replace("\\\n", "")
        if not quoted and ("$(" in body or "`" in body):
            raise _Unreadable(
                "a here-document with an unquoted delimiter runs the $(...) or "
                "backtick in its body, and this hook does not read a body. Quote "
                "the delimiter (`<<'EOF'`) or run the inner command on its own."
            )
        if documents is not None:
            documents.append(body)
    bodies.clear()
    return index


def _newlines_to_separators(command: str) -> str:
    r"""Return the command with every unquoted newline rewritten to `;`.

    bash ends a simple command at a newline exactly as it does at a `;`, and
    the Bash tool is handed multi-line strings routinely. shlex treats a
    newline as plain whitespace, so the words of both lines landed in one
    segment: an assignment on the second line stopped being a *leading*
    assignment and the rule that refuses one never saw it.

    A newline inside quotes, and the one of a `\\`-continuation, are `Q` in
    the masked copy and are left as they are -- the first is a character of
    its word, the second is not a command boundary at all.
    """

    masked = _mask_quotes(command)
    return "".join(
        ";" if masked[index] == "\n" else char for index, char in enumerate(command)
    )


def _drop_quote_dollars(command: str) -> str:
    r"""Return the command with each unquoted `$'...'` and `$"..."` read as bash does.

    bash reads `$'git'` as the word `git`, and `$"git"` as `"git"`. shlex keeps
    the `$` and hands back `$git`, so the command was never seen to run git:
    `$'git' diff --no-index /dev/null .env` passed. The `$` is removed only
    where bash would honour it, outside quotes and not after a backslash.

    Inside `$'...'` bash also decodes backslash escapes, so `$'\x67it'`,
    `$'\147it'` and `$'\u0067it'` are all `git`, and shlex read them as the
    word `\x67it` (#650). The body is decoded here and put back in plain
    single quotes, which shlex reads as typed, so every check after this one
    sees the word bash passes on. An unterminated `$'` loses its `$` as before
    and is refused as an unbalanced quote.
    """

    kept: list[str] = []
    quote = ""
    escaped = False
    index = 0
    while index < len(command):
        char = command[index]
        index += 1
        if escaped:
            escaped = False
        elif quote:
            if char == quote:
                quote = ""
            elif quote == '"' and char == "\\":
                escaped = True
        elif char == "\\":
            escaped = True
        elif char in "'\"":
            quote = char
        elif char == "$" and command[index : index + 1] == "'":
            end = _ansi_c_end(command, index + 1)
            if end is not None:
                body = _decode_ansi_c(command[index + 1 : end])
                kept.append("'" + body.replace("'", "'\\''") + "'")
                index = end + 1
            continue
        elif char == "$" and command[index : index + 1] == '"':
            continue
        kept.append(char)
    return "".join(kept)


def _ansi_c_end(command: str, start: int) -> int | None:
    r"""Return the index of the `'` that closes a `$'...'` body begun at `start`.

    A backslash takes the character after it, so `\'` does not close it.
    """

    index = start
    while index < len(command):
        if command[index] == "\\":
            index += 2
            continue
        if command[index] == "'":
            return index
        index += 1
    return None


def _decode_ansi_c(body: str) -> str:
    r"""Return the body of a `$'...'` with its backslash escapes decoded.

    bash's result is a C string, so it ends at the first NUL: `$'git\0x'` is
    `git`.
    """

    def one(match: re.Match[str]) -> str:
        octal, hexa, short, long, control, other = match.groups()
        if octal:
            return chr(int(octal, 8) & 0xFF)
        if hexa or short or long:
            code = int(hexa or short or long, 16)
            return chr(code) if code <= 0x10FFFF else match.group(0)
        if control:
            return chr(ord(control) & 0x1F)
        return _ANSI_C_LETTERS.get(other, match.group(0))

    return _ANSI_C_ESCAPE.sub(one, body).split("\0", 1)[0]


def _lex(command: str) -> list[str]:
    """Split a command into bash's words, with operators as words of their own."""

    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    # The default `#` comment character is why this is not `shlex.split`: bash
    # starts a comment only at the start of a word, shlex starts one mid-word,
    # so `--no-index a#b` would be read as `--no-index a` and the rest of the
    # command - the part doing the reading - would never be seen.
    lexer.commenters = ""
    words: list[str] = []
    for word in lexer:
        if len(word) > 1 and set(word) <= _PUNCTUATION:
            words.extend(_punctuation_pieces(word))
        else:
            words.append(word)
    return words


def _punctuation_pieces(run: str) -> list[str]:
    """Return a glued run of shell punctuation as the words bash reads it as.

    shlex glues a run of `();<>|&` into one word, so the `)` that closes a
    `$(...)` and the `;` after it arrive as `);`, which is neither the `)`
    that ends the nested command nor the separator that ends the outer one,
    and `x=$(gh pr list); echo $x` was read as one segment. Each paren is a
    word of its own, except that a `<` or `>` right before a `(` is the
    opening of a process substitution and stays with it; whatever lies
    between parens is kept whole, and is the separator or redirection it was.
    """

    pieces: list[str] = []
    for piece in re.split(r"([()])", run):
        if not piece:
            continue
        if piece == "(" and pieces and pieces[-1][-1] in "<>":
            piece = pieces[-1][-1] + piece
            pieces[-1] = pieces[-1][:-1]
            if not pieces[-1]:
                pieces.pop()
        pieces.append(piece)
    return pieces


def _segments(
    words: list[str], masked: list[str], piped: set[int] | None = None
) -> list[tuple[list[str], list[str]]]:
    """Split the words into simple commands at the separators bash honours.

    `masked` is the same list lexed from `_mask_quotes`; a word is a separator
    only when its masked twin is, so a quoted `;` or `|` stays a word of its
    command. Each segment is returned with its twins in the same order, so a
    check that needs to know what bash would quote can read the twin of the
    word it is judging. `piped`, when given, collects the `id` of the word list
    of each segment whose standard input is a pipe.
    """

    found: list[tuple[list[str], list[str]]] = [([], [])]
    outer: list[tuple[list[str], list[str]]] = []
    for word, twin in zip(words, masked, strict=True):
        # A `$(...)` is a nested command: its words become a segment of their
        # own, and the command around it goes on after the `)` with the `$`
        # still in place, so `python3 scripts/run_tests.py $(date) >out` is
        # one command whose redirection is its own, and `echo $(gh run view 1
        # --log >out)` is a gh command with a redirection. A split that
        # ended the outer command at the `(` put the redirection in a
        # segment with no command in it.
        if twin == "(" and found[-1][0] and found[-1][1][-1].endswith("$"):
            outer.append(found.pop())
            found.append(([], []))
            continue
        if twin in _PROCESS_SUBSTITUTION:
            # A process substitution is a nested command too, and its `<(`
            # stays in the outer command as the operand it becomes, so
            # `python3 scripts/run_tests.py <(true) >out` is one command
            # whose redirection is its own, and the `<(` refusal for a gated
            # git still sees the word.
            found[-1][0].append(word)
            found[-1][1].append(twin)
            outer.append(found.pop())
            found.append(([], []))
            continue
        if twin == ")" and outer:
            found.append(outer.pop())
            continue
        if twin in _SEPARATORS or (twin and set(twin) <= set(";&|")):
            # An empty segment passes the pipe on: `| (bash)`, and a newline
            # after the `|`, which arrives here as a `;`.
            carried = (
                piped is not None and not found[-1][0] and id(found[-1][0]) in piped
            )
            found.append(([], []))
            if piped is not None and (
                carried or (twin.startswith("|") and twin != "||")
            ):
                piped.add(id(found[-1][0]))
            continue
        found[-1][0].append(word)
        found[-1][1].append(twin)
    return [segment for segment in found if segment[0]]


# What an arithmetic command `(( ... ))`, an arithmetic expansion `$(( ... ))`
# and the `for (( ... ))` header assign: `NAME = 1`, `NAME += 1`, `NAME++` and
# `++NAME` all give NAME a value, with no `NAME=value` word in sight, and
# `==`, `!=`, `<=` and `>=` do not.
_ARITHMETIC_ASSIGNMENT = re.compile(
    r"(?:^|[\s,(;])(?:(?:\+\+|--)\s*([A-Za-z_]\w*)"
    r"|([A-Za-z_]\w*)\s*(?:\[[^\]]*\]\s*)?"
    r"(?:\+\+|--|(?:[-+*/%&^|]|<<|>>)?=(?!=)))"
)


def _arithmetic_assignments(
    words: list[str], masked: list[str]
) -> tuple[list[str], list[str]]:
    """Put a stand-alone assignment in front of each arithmetic that assigns.

    `(( PATH = 1 )); git log -1` gives PATH a value, and the name is already
    exported, so bash looks git up in a folder named 1. No word of it reads
    `NAME=value`, so the segment scan for #713 never saw it (the shared
    corpus rows `path-arithmetic`, `home-arithmetic` and
    `xdg-config-home-arithmetic-expansion`). Each `((` ... `))` region that
    assigns a name gets a segment `NAME=0` in front of the command it sits
    in: `git log $(( PATH = 1 ))` looks git up after the expansion, so the
    value reaches that command too. The words of the region stay where they
    are, so a command substitution inside it is still read. The over-refusing
    direction is the cheap one: `( ( PATH = 1 ) )` with a space is read as
    arithmetic as well.
    """

    out_words: list[str] = []
    out_masked: list[str] = []
    index = 0
    while index < len(masked):
        if masked[index] == "(" and masked[index + 1 : index + 2] == ["("]:
            depth, end = 0, len(masked)
            for pos in range(index, len(masked)):
                if masked[pos] == "(":
                    depth += 1
                elif masked[pos] == ")":
                    depth -= 1
                    if depth == 0:
                        end = pos + 1
                        break
            body = " ".join(
                word
                for word, twin in zip(words[index:end], masked[index:end], strict=True)
                if twin not in ("(", ")")
            )
            found = _ARITHMETIC_ASSIGNMENT.findall(body)
            names = [first or second for first, second in found]
            if names:
                start = len(out_masked)
                while start and not (
                    out_masked[start - 1] in _SEPARATORS
                    or set(out_masked[start - 1]) <= set(";&|")
                ):
                    start -= 1
                inserted = [f"{name}=0" for name in names] + [";"]
                out_words[start:start] = inserted
                out_masked[start:start] = inserted
        out_words.append(words[index])
        out_masked.append(masked[index])
        index += 1
    return out_words, out_masked


def _writing_redirection(segment: list[str]) -> str | None:
    """Return the first redirection in `segment` that opens a path for writing.

    Every operator with a `>` in it does - `>`, `>>`, `>|`, `&>`, `&>>`, and
    `<>`, which opens read-write and creates the file - and so does `>&` when
    its target is a path (`>&file` is bash's older `&>file`). The exception
    is a target that names a descriptor: `>&1`, `2>&1` and `>&-` duplicate
    or close a descriptor and touch no path. `<`, `<<`, `<<<` and `<&` open
    nothing for writing. The spelling returned is the one typed, descriptor
    included, so the refusal can name it.
    """

    for index, word in enumerate(segment):
        if not _REDIRECTION.match(word) or ">" not in word:
            continue
        target = segment[index + 1] if index + 1 < len(segment) else ""
        if word.endswith("&") and (target.isdigit() or target == "-"):
            continue
        descriptor = (
            segment[index - 1]
            if index and _DESCRIPTOR.match(segment[index - 1])
            else ""
        )
        return f"{descriptor}{word}{target}"
    return None


def _denied_read_shape(word: str) -> bool:
    """Whether `word` names a file the `Read` deny rows withhold, or one shaped like it.

    Judged on the name as typed and on the path it resolves to, so a link
    inside the repository (`revs.txt -> .env`) is judged by what it opens.
    """

    base = Path.cwd()
    if not base.is_relative_to(_REPO):
        base = _REPO
    try:
        resolved = (base / word).resolve()
    except (ValueError, RuntimeError):
        return True
    for path in (Path(word), resolved):
        name = path.name
        if (
            name in _DENIED_READ_NAMES
            or name.startswith(".env.")
            or name.endswith(_DENIED_READ_SUFFIXES)
        ):
            return True
    return resolved.is_relative_to(_REPO / _DENIED_READ_DIRECTORY)


def _reading_redirection(
    segment: list[str], twins: list[str], moved: bool
) -> str | None:
    """Return the target of a bare `<` in `segment` that git could print back.

    Only `<` opens a path for reading - with a descriptor before it (`0<`,
    `3<`) it still arrives as `<` - and its twin must be the operator too, so
    a quoted `'<'` is an argument, not a redirection. `<<` and `<<<` carry
    content, `<&` duplicates a descriptor and `<>` is a write
    (`_writing_redirection`). `/dev/null` has nothing to print back. Any other
    target must be inside the repository, carry none of the denied shapes,
    and be spelled out: a glob, a brace, a `$` or a backtick is a path bash
    builds after this has read it. After a `cd` earlier in the string
    (`moved`), the directory bash opens the target from is not the one this
    resolves against, so every target but `/dev/null` is refused
    (`cd config && git log --stdin <configuration.yaml`).
    """

    for index, twin in enumerate(twins):
        if twin != "<":
            continue
        target = segment[index + 1] if index + 1 < len(segment) else ""
        if target == "/dev/null":
            continue
        if (
            moved
            or not target
            or any(char in target for char in _UNEXPANDED)
            or _brace_would_expand(target)
            or target.startswith(_PROCESS_SUBSTITUTION)
            or _is_outside_repo(target)
            or _denied_read_shape(target)
        ):
            return f"<{target}"
    return None


def _changes_directory(segment: list[str]) -> bool:
    """Whether this segment is a `cd`, `pushd` or `popd`."""

    words = _command_words(segment)[0]
    return bool(words) and words[0] in {"cd", "pushd", "popd"}


def _directory_after(
    segment: list[str], here: Path | None, cdpath: bool, changed: bool
) -> Path | None:
    """Return where the `cd`, `pushd` or `popd` in `segment` leaves the shell.

    None means it may be outside the checkout. Every path check here resolves
    against the checkout, so after `cd /tmp` the operands of `git diff -- x
    .env` look like files of the repository while git, outside any
    repository, falls back to --no-index and prints /tmp/.env. Only one
    literal operand naming a directory inside the checkout, with no `..`, is
    followed: no operand (HOME), `-` (OLDPWD), `~`, `+N` and options, a word
    bash expands, any `popd` with no operand, and a relative name while
    CDPATH is set or named in the string all count as leaving.

    `changed` is whether a command other than a `cd` or a plain git read ran
    earlier in the string. This reads the disk before any of the string has
    run, so `ln -s / t && cd t` finds no `t` and sees a folder of the checkout,
    while bash follows the link `ln` has just made to /. Once something has
    run, a relative operand counts as leaving; only the checkout's own root,
    written as an absolute path, still stays inside (Danathar/atomic-image-builder#946).
    """

    words = _command_words(segment)[0]
    if here is None or cdpath or len(words) != 2:
        return None
    target = words[1]
    if (
        target.startswith(("-", "+", "~"))
        or any(char in target for char in _UNEXPANDED)
        or _brace_would_expand(target)
        or ".." in PurePosixPath(target).parts
    ):
        return None
    try:
        resolved = (here / target).resolve()
    except (ValueError, RuntimeError):
        return None
    if changed and not (PurePosixPath(target).is_absolute() and resolved == _REPO):
        return None
    return resolved if resolved.is_relative_to(_REPO) else None


def _ran_another_command(segment: list[str]) -> bool:
    """Whether `segment` runs a command that could make or move a directory entry.

    A plain `git status`, `git diff`, `git log` or `git show` does not (a `cd`,
    `pushd` or `popd` is read before this is asked, and does not either): the set of commands that can make a
    link (`ln -s`, `mv`, `cp -s`, `tar`, `rsync`, `git checkout` of a committed
    link, any interpreter) is open-ended, so every other command counts. A
    segment with no command word (a bare assignment) runs nothing.
    """

    words, wrappers, _assigned = _command_words(segment)
    if not words:
        return False
    return bool(wrappers) or not (
        words[0] == "git" and words[1:2] in (["status"], ["diff"], ["log"], ["show"])
    )


def _is_outside_repo(word: str) -> bool:
    """Whether `word` is a path pointing outside the repository.

    `git diff` enters `--no-index` mode implicitly when at least one path points
    outside the working tree, even when the option is omitted. Refusing paths
    outside the repository closes that loophole.

    A leading `~` is outside by definition: bash expands it to a home
    directory before git runs, never to a path under this checkout, so the
    answer must not depend on where `HOME` points or whether it is set.
    """

    if word.startswith("-"):
        return False
    if word.startswith("~"):
        return True

    base = Path.cwd()
    if not base.is_relative_to(_REPO):
        base = _REPO

    try:
        path = Path(word).expanduser()
        resolved = (base / path).resolve()
        return not resolved.is_relative_to(_REPO)
    except (ValueError, RuntimeError):
        return True


def _refusal(word: str) -> str | None:
    """Return why `word` is refused, or None if it is not."""

    if word.startswith("--"):
        name = word[2:].split("=", 1)[0]
        if name and any(refused.startswith(name) for refused in _REFUSED_LONG):
            return f"--{name} reads or writes a path outside the repository"
        return None

    if word.startswith("-") and _REFUSED_SHORT in word[1:]:
        return f"{word} carries -O, which makes git read an arbitrary path"

    if word != "git" and not word.endswith("/git") and _is_outside_repo(word):
        return f"{word} points outside the repository (implicit --no-index)"

    return None


def _command_words(segment: list[str]) -> tuple[list[str], list[str], bool]:
    """Return the words the command in `segment` receives, and what led it.

    A redirection - its operator, its target and a descriptor written before
    it - is the shell's, and bash lets it stand anywhere in the simple
    command, so `>out python3 scripts/run_tests.py` and `python3 >out
    scripts/run_tests.py` both come back as `['python3',
    'scripts/run_tests.py']`. A leading `NAME=value` and a leading wrapper
    word are stepped over, since neither is part of the prefix an allow rule
    matches: the wrapper words come back second, in the order written, and
    whether an assignment led comes back third. A word is a wrapper when its
    last path component is one (`/usr/bin/timeout`, `./shim/nohup`), as the
    matcher reads it; `_spelled_wrapper` refuses the paths that are not the
    system's own copy. A `$` left behind by a nested
    `$(...)` is dropped from the end of a word, so the words are the ones
    typed around the substitution. A shell keyword that opens the segment
    (`then`, `do`, `{`, see `_LEADING_RESERVED_WORDS`) is stepped over too.
    """

    words: list[str] = []
    wrappers: list[str] = []
    assigned = False
    index = 0
    while index < len(segment):
        word = segment[index]
        if _REDIRECTION.match(word):
            index += 2  # the operator and its target
            continue
        if (
            _DESCRIPTOR.match(word)
            and index + 1 < len(segment)
            and _REDIRECTION.match(segment[index + 1])
        ):
            index += 1  # the descriptor; the operator is next
            continue
        index += 1
        if word.startswith(_PROCESS_SUBSTITUTION):
            continue  # the substitution's opening; its body is a segment of its own
        if word.endswith("$"):
            word = word[:-1]
            if not word:
                continue
        if not (words or wrappers or assigned):
            if word in _LEADING_RESERVED_WORDS:
                continue
            if word == "function":
                index += 1  # the function's name; the `{` of its body follows
                continue
            if word == "coproc":
                if segment[index + 1 : index + 2] == ["{"]:
                    index += 1  # the NAME bash takes only before a compound command
                continue
        if (
            not words
            and wrappers
            and word in _IN_SHELL_WRAPPER_OPTIONS.get(_wrapper_name(wrappers[-1]), ())
        ):
            continue
        if not words and _wrapper_name(word) in _COMMAND_WRAPPERS:
            wrappers.append(word)
            continue
        if not words and _ASSIGNMENT.match(word):
            assigned = True
            continue
        words.append(word)
    return words, wrappers, assigned


def _exports_a_name(segment: list[str]) -> bool:
    """Whether this segment is an export-family builtin that names a variable.

    What it sets is in the environment of every command bash runs after it in
    the same string, which is the reach a leading `NAME=value` has, written
    after the command name instead of before it. `export` on its own, and
    `declare -p`, name nothing and are not this.

    A name with no `=` counts when the builtin exports it. `export
    GIT_EXTERNAL_DIFF` exports the name first and a later command assigns to
    it - `export GIT_EXTERNAL_DIFF; GIT_EXTERNAL_DIFF=prog; git diff HEAD`
    puts the program in git's environment exactly as the one-word spelling
    does, and asking only whether the builtin's own word carried an `=`
    answered no for it. A bare name counts only for the spellings that
    export: `export` without `-n`, and `declare`/`typeset` with `-x`.
    `declare FOO`, `readonly FOO`, `export -n FOO` and `declare +x FOO` put
    nothing in a later command's environment (bash 5.3), and refusing the
    git command after them would block a call the user could have approved.

    A name *with* a value counts for every builtin in `_EXPORT_BUILTINS`,
    whatever its options: a value given to a name that is already exported
    reaches later commands however it was assigned. Which name is dangerous
    is deliberately not modelled: a table of variable names is a list to
    keep up to date, and over-refusing `export PATH=...; git diff` is the
    cheap direction to be wrong in when the refusal says to run the command
    without the export.
    """

    words, _wrappers, _assigned = _command_words(segment)
    if not words or words[0] not in _EXPORT_BUILTINS:
        return False
    names = [word for word in words[1:] if not word.startswith(("-", "+"))]
    if any(_ASSIGNMENT.match(word) for word in names):
        return True
    flags = "".join(word[1:] for word in words[1:] if word[:1] == "-" and word != "--")
    exports = "n" not in flags if words[0] == "export" else "x" in flags
    return exports and bool(names)


def _turns_on_allexport(segment: list[str]) -> bool:
    """Whether this segment makes the shell export every later assignment.

    `set -a`, `set -o allexport` and `shopt -so allexport` do. After one of
    them a plain `GIT_EXTERNAL_DIFF=prog`, a `read GIT_EXTERNAL_DIFF` or a
    sourced file reaches the next git without naming a builtin from
    `_EXPORT_BUILTINS` at all, so a later command is refused with no search
    for the assignment. Only the arming spellings are read: `set +a` turns it
    back off and is not matched, which over-refuses.
    """

    words = _command_words(segment)[0]
    if words[:1] == ["shopt"]:
        return "allexport" in words and any(
            word.startswith("-") and "s" in word for word in words
        )
    # What follows `--` is the shell's positional parameters, not options.
    options = words[: words.index("--")] if "--" in words else words
    return options[:1] == ["set"] and _names_allexport(options)


def _names_allexport(words: list[str]) -> bool:
    """Whether `words` hold `allexport`, or an `a` among short options."""

    return any(
        word == "allexport" or (word[:1] == "-" and word[:2] != "--" and "a" in word)
        for word in words
    )


def _is_bare_assignment(segment: list[str]) -> bool:
    """Whether this segment is an assignment standing as a command of its own.

    `GIT_EXTERNAL_DIFF=prog` with no command after it sets a shell variable,
    which no child process sees - so it is not refused on its own, unless
    the name is one that is already exported (`_assigns_a_reaching_name`).
    """

    words, wrappers, assigned = _command_words(segment)
    return assigned and not words and not wrappers


def _reaches_git(name: str) -> bool:
    """Whether `name` is one of `_REACHING_NAMES` or a settings env name."""

    return name in _REACHING_NAMES or name.startswith(_SETTINGS_ENV_PREFIX)


def _assigned_name(word: str) -> str:
    """Return the variable an assignment word or a builtin's operand names.

    `HOME=x`, `HOME+=x` and `HOME[0]=x` all name `HOME`; so do `-vHOME`
    (printf's attached spelling) and a bare `HOME`. A separate `-v` comes
    back empty, and the word after it is read on its own.
    """

    if word.startswith("-v"):
        word = word[2:]
    return re.split(r"[\[+=]", word)[0]


# Every variable name in a piece of arithmetic, less the ones a `$` expands:
# bash puts the value of `$HOME` or `${#PATH}` in place before the arithmetic
# runs, so those are read and never assigned.
_ARITHMETIC_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_EXPANDED_NAME = re.compile(r"\$\{?[#!]?[A-Za-z_][A-Za-z0-9_]*\}?")
# The arithmetic a single word carries with no `((` for the lexer to see: the
# body of `$(( ... ))` when it sits in double quotes, and of the older
# `$[ ... ]`.
_WORD_ARITHMETIC = re.compile(r"\$\(\((.*?)\)\)|\$\[(.*?)\]")
_PARAMETER_EXPANSION = re.compile(r"\$\{([^{}]*)\}")
_PARAMETER_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# `${x:-y}`, `${x:=y}`, `${x:+y}` and `${x:?y}` are other expansions; any
# other `:` after the name starts a substring, whose offset and length are
# arithmetic.
_NOT_SUBSTRING = ("-", "=", "+", "?")
# `{name}` and `{name[sub]}` before a redirection operator: bash puts the new
# descriptor's number in the variable, and the subscript is arithmetic.
_DESCRIPTOR_VARIABLE = re.compile(r"^\{([A-Za-z_][A-Za-z0-9_]*)(?:\[(.*)\])?\}$")
_ATTRIBUTE_DECLARERS = frozenset({"declare", "typeset", "local"})
_INTEGER_COMPARISONS = frozenset({"-eq", "-ne", "-lt", "-le", "-gt", "-ge"})


def _arithmetic_names(text: str) -> list[str]:
    """Return every whole name in `text` read as arithmetic, less `$` ones."""

    return _ARITHMETIC_NAME.findall(_EXPANDED_NAME.sub(" ", text))


def _word_arithmetic_names(segment: list[str]) -> list[str]:
    """Return the names the words of `segment` assign as arithmetic.

    `x="$((HOME=1))"`, `echo $[HOME=7]`, `${x:HOME=1}`, `${x:0:HOME=1}` and
    a descriptor variable (`exec {HOME}>/dev/null`, `{a[HOME=7]}>f`) each give
    a name a value with no `NAME=value` word in sight (the shared corpus rows
    `home-quoted-arithmetic-expansion`, `home-legacy-arithmetic-expansion`,
    `home-substring-offset`, `home-descriptor-variable` and their siblings).
    Every name in such arithmetic counts, a name that is only read too, which
    only over-refuses.
    """

    names: list[str] = []
    for index, word in enumerate(segment):
        for found in _WORD_ARITHMETIC.finditer(word):
            names.extend(_arithmetic_names(found[1] or found[2] or ""))
        for found in _PARAMETER_EXPANSION.finditer(word):
            inner = found[1]
            parameter = _PARAMETER_NAME.match(inner)
            if parameter is None:
                continue
            rest = inner[parameter.end() :]
            if rest.startswith("["):
                close = rest.find("]")
                close = len(rest) if close < 0 else close
                names.extend(_arithmetic_names(rest[1:close]))
                rest = rest[close + 1 :]
            if rest.startswith(":") and rest[1:2] not in _NOT_SUBSTRING:
                names.extend(_arithmetic_names(rest[1:]))
        variable = _DESCRIPTOR_VARIABLE.match(word)
        if (
            variable is not None
            and index + 1 < len(segment)
            and _REDIRECTION.match(segment[index + 1])
        ):
            names.append(variable[1])
            names.extend(_arithmetic_names(variable[2] or ""))
    return names


def _builtin_arithmetic_names(words: list[str], command: list[str]) -> list[str]:
    """Return the names a builtin's arithmetic or option value assigns.

    `let` reads every operand as arithmetic, so `let x=HOME=1` assigns HOME
    though the first name is `x`. The operands of an integer comparison in
    `[[ ]]` are arithmetic as well. `wait -p NAME` unsets NAME and leaves it
    unset when no job ends, alone, after another option (`-n -p`) or clustered
    (`-fnp`). A `declare`, `typeset` or `local` that gives the integer or
    reference attribute (`-i`, `-n`) changes what a later plain assignment in
    the string does (`declare -i n; n=HOME=5`, `declare -n r=HOME; r=/tmp`),
    so every name in the whole string counts.
    """

    if not words:
        return []
    program, rest = words[0], words[1:]
    if program == "let":
        return [name for word in rest for name in _arithmetic_names(word)]
    if program == "[[" and any(word in _INTEGER_COMPARISONS for word in rest):
        return [name for word in rest for name in _arithmetic_names(word)]
    if program == "wait":
        names: list[str] = []
        options = iter(rest)
        for word in options:
            if not word.startswith("-") or word == "--":
                break
            _, found, value = word.partition("p")
            if found:
                names.append((value or next(options, "")).split("[", 1)[0])
        return names
    if program in _ATTRIBUTE_DECLARERS and any(
        word.startswith("-") and ("i" in word or "n" in word) for word in rest
    ):
        return [name for word in command for name in _arithmetic_names(word)]
    return []


def _assigns_a_reaching_name(segment: list[str], command: list[str]) -> str | None:
    """Return the name in `_REACHING_NAMES` this segment assigns, if any.

    A stand-alone `NAME=value`, with no command after it, the builtins in
    `_ASSIGNING_BUILTINS`, and a `declare`, `typeset` or `local` with a value
    all give a value to a name that is already exported, and bash hands the
    new value to every later command of the string. A leading assignment in
    front of a command is not this: it reaches that command only, and the git
    and allow-row checks refuse it. `command` is every word of the string, for
    the attribute that changes what a later assignment does.
    """

    words, _wrappers, _assigned = _command_words(segment)
    names = _word_arithmetic_names(segment) + _builtin_arithmetic_names(words, command)
    if _is_bare_assignment(segment):
        names += [_assigned_name(word) for word in segment if _ASSIGNMENT.match(word)]
    elif words and words[0] in _ASSIGNING_BUILTINS:
        # `builtin read HOME` and `command read HOME` assign as `read` does,
        # so the wrappers `_command_words` steps over are not a way past.
        # The builtin's own name is read too: none of them is a reaching name.
        names += [_assigned_name(word) for word in words]
    elif words and words[0] in _ATTRIBUTE_DECLARERS:
        # Only a value counts here: `local HOME` gives the name none.
        names += [_assigned_name(word) for word in words if _ASSIGNMENT.match(word)]
    return next((name for name in names if _reaches_git(name)), None)


def _allowed_git_prefix(words: list[str]) -> tuple[str, ...] | None:
    """Return the git allow row `words` runs under, if any.

    Wider than `_runs_gated_git`, which asks only about the three whose
    options do file I/O. A substitution rides in on whichever rule approved
    the string, and seven git rows carry a `:*`. The row's whole prefix has
    to be there, word for word: `git checkout $(...)` does not begin
    `git checkout -b `, so no rule approved it and it prompts on its own.
    Every word after a later `git` is after the first one too, so only the
    first is read from: reading on from each `git` in turn took minutes on
    `git git git ...`.
    """

    for index, word in enumerate(words):
        if not _is_named(word, "git"):
            continue
        for start in range(index + 1, len(words)):
            for prefix in _ALLOWED_GIT_PREFIXES:
                if tuple(words[start : start + len(prefix)]) == prefix:
                    return prefix
        return None
    return None


def _after_git(words: list[str], subcommand: tuple[str, ...]) -> list[str] | None:
    """Return the words after `git <subcommand>`, when git runs that directly.

    The subcommand has to follow `git` at once, as the allow row that
    approves it is written: `git -C dir checkout -b topic HEAD~5` begins
    `git -C` and prompts on its own.
    """

    for index, word in enumerate(words):
        if not _is_named(word, "git"):
            continue
        after = index + 1 + len(subcommand)
        if tuple(words[index + 1 : after]) == subcommand:
            return words[after:]
    return None


def _checkout_moves_the_tree(words: list[str]) -> str | None:
    """Return what `git checkout -b` was given beyond a branch name, if any.

    `git checkout -b topic` makes a branch at HEAD and leaves every file as it
    is. Anything more is a start point or an option, and a start point makes
    git write that commit's tree over the working tree:
    `git checkout -b x 00ff1e2` puts back the settings file and the test
    wrapper of that commit and deletes this hook, which did not exist yet.
    """

    operands = _after_git(words, ("checkout", "-b"))
    if operands is None:
        return None
    if len(operands) > 1 or any(word.startswith("-") for word in operands):
        return " ".join(operands)
    return None


def _reads_a_pathspec_file(words: list[str]) -> str | None:
    """Return the `--pathspec-from-file` option given to `git add`, if any."""

    operands = _after_git(words, ("add",))
    for word in operands or ():
        if word == "--":
            break
        name = word[2:].split("=", 1)[0] if word.startswith("--") else ""
        if name and _PATHSPEC_FILE.startswith(name):
            return word
    return None


def _stages_a_withheld_file(words: list[str]) -> str | None:
    """Return the `git add` word that would put a withheld file in the index.

    That is `--force` or `-f`, which stage what `.gitignore` leaves out, or
    an operand shaped like a file the `Read` deny rows withhold. Once staged,
    `git diff --cached` prints it whole and names nothing this hook can see.
    """

    options = True
    for word in _after_git(words, ("add",)) or ():
        if options and word == "--":
            options = False
            continue
        if options and word.startswith("--"):
            name = word[2:].split("=", 1)[0]
            if name and _FORCE.startswith(name):
                return word
            continue
        if options and word.startswith("-") and len(word) > 1:
            if "f" in word[1:]:
                return word
            continue
        if _denied_read_shape(word):
            return word
    return None


def _names_another_repository(words: list[str]) -> str | None:
    """Return the git global option that gets past `safe.bareRepository`.

    Only the options between the first `git` and its subcommand are read, as
    git reads them: a `--bare` after the subcommand (`git log -- --bare`) is
    an operand, not this option.
    """

    for index, word in enumerate(words):
        if _is_named(word, "git"):
            return _global_override(words[index + 1 :])
    return None


def _git_option_changes_directory(words: list[str]) -> bool:
    """Whether `-C` stands among git's global options in `words`.

    The walk stops at the first word that is not an option, which is the
    subcommand, and steps over the value of each option that takes one.
    """

    for index, word in enumerate(words):
        if not _is_named(word, "git"):
            continue
        options = words[index + 1 :]
        position = 0
        while position < len(options) and options[position].startswith("-"):
            if options[position] == "-C":
                return True
            position += 2 if options[position] in _GIT_VALUE_OPTIONS else 1
        return False
    return False


def _global_override(options: list[str]) -> str | None:
    """Return the first global option in `options` that names a repository.

    That is `--git-dir`, `--work-tree` or `--bare`, `--shallow-file` (which
    reads a file rather than naming a repository), or a `-c` /
    `--config-env`, whatever key it sets. The walk stops at the first word
    that is not an option, which is the subcommand.
    """

    index = 0
    while index < len(options):
        word = options[index]
        if not word.startswith("-"):
            return None
        name = word.partition("=")[0]
        if name in _NAMED_REPOSITORY or name in _READS_A_FILE:
            return name
        if name in _CONFIG_OPTIONS:
            return name
        index += 2 if word in _GIT_VALUE_OPTIONS else 1
    return None


def _drops_settings_env(segment: list[str]) -> bool:
    """Whether this segment takes a settings env name out of later commands.

    `unset NAME`, `export -n NAME`, and `declare +x NAME` / `typeset +x NAME`
    with a `GIT_CONFIG_*` name: bash runs every later command of the string
    without it, so a git after them runs without `safe.bareRepository=
    explicit`. `unset` counts whatever its options say; the bare-folder
    attack needs only the count gone.
    """

    words, _wrappers, _assigned = _command_words(segment)
    if not words or not any(
        word.startswith(_SETTINGS_ENV_PREFIX) for word in words[1:]
    ):
        return False
    if words[0] == "unset":
        return True
    flags = "".join(word[1:] for word in words[1:] if word[:1] == "-" and word != "--")
    if words[0] == "export":
        return "n" in flags
    if words[0] in ("declare", "typeset"):
        return any(word[:1] == "+" and "x" in word[1:] for word in words[1:])
    return False


def _clears_settings_env(segment: list[str], fed: bool = False) -> str | None:
    """Return the `env` or `exec` option that starts git without the settings env.

    `env -i` / `--ignore-environment` / a bare `-` start the command with an
    empty environment, `env -u NAME` / `--unset=NAME` with a `GIT_CONFIG_*`
    name start it without that name, and bash's `exec -c` runs it with an
    empty environment. Only an `env` or `exec` with a git word, or a string
    a shell runs, after it is read, so `git log -S env` is not a wrapper.
    `fed` says the segment is a shell reading commands from its input, which
    counts the same.
    """

    for index, word in enumerate(segment):
        name = _wrapper_name(word)
        after = segment[index + 1 :]
        if name not in ("env", "exec") or not (
            fed or _runs_git(after) or _before_a_run_string(after) is not None
        ):
            continue
        reader = _env_clears_settings if name == "env" else _exec_clears_settings
        option = reader(after)
        if option is not None:
            return f"{word} {option}"
    return None


def _env_clears_settings(arguments: list[str]) -> str | None:
    """Return the option of GNU env in `arguments` that drops the settings env.

    The walk stops at the first word that is not an option: an assignment or
    the command env runs.
    """

    index = 0
    while index < len(arguments):
        word = arguments[index]
        if word == "-":
            return word
        if word == "--" or not word.startswith("-"):
            return None
        if word.startswith("--"):
            name, equals, value = word.partition("=")
            if len(name) > 2 and "--ignore-environment".startswith(name):
                return word
            if len(name) > 2 and "--unset".startswith(name):
                target = value if equals else next(iter(arguments[index + 1 :]), "")
                if target.startswith(_SETTINGS_ENV_PREFIX):
                    return f"{name} {target}"
                index += 1 if equals else 2
                continue
            takes_value = len(name) > 2 and any(
                option.startswith(name) for option in _ENV_VALUE_LONG
            )
            index += 2 if takes_value and not equals else 1
            continue
        cluster = word[1:]
        step = 1
        for position, letter in enumerate(cluster):
            if letter == "i":
                return word
            if letter in "uCSa":
                rest = cluster[position + 1 :]
                target = rest or next(iter(arguments[index + 1 :]), "")
                if letter == "u" and target.startswith(_SETTINGS_ENV_PREFIX):
                    return f"-u {target}"
                step = 1 if rest else 2
                break
        index += step
    return None


def _env_changes_directory(segment: list[str]) -> str | None:
    """Return the `env -C` / `--chdir` option that starts git in another folder.

    `env --chdir=.. git diff -- repo/README.md repo/.env` names two operands
    that look like files of the checkout, while git, started outside any
    repository, falls back to --no-index and printed the .env file (git
    2.47.3). It is the `cd` refused below in env's own spelling, and the
    attached forms (`-C..`, `--chdir=..`, the abbreviation `--chd=..`) carry
    no separate word for the path checks to read, so every spelling is
    refused, a folder inside the checkout included. Only an `env` with a git
    word after it is read (`git log -S env -C` names no wrapper). Every word
    between `env` and the git word is read, an option's value
    included, so `env -u -C git log` is over-refused; that is the cheap side.
    A command line handed to a shell (`env -C /tmp sh -c 'git diff -- x .env'`)
    is the same reach: git starts in the other folder inside the string, and
    the string is read on its own, from the checkout. A word that holds a
    command line ends the walk like the git word does.
    """

    for index, word in enumerate(segment):
        rest = segment[index + 1 :]
        if _wrapper_name(word) != "env" or not (
            _runs_git(rest) or any(_command_strings(option) for option in rest)
        ):
            continue
        for option in rest:
            name = option.partition("=")[0]
            if name.startswith("--"):
                if len(name) > 2 and "--chdir".startswith(name):
                    return option
            elif name.startswith("-") and "C" in name:
                return option
            if _is_named(option, "git") or _command_strings(option):
                break
    return None


def _unshare_changes_directory(segment: list[str]) -> str | None:
    """Return the `unshare` folder option that starts git in another folder.

    `unshare -w DIR` (`--wd=DIR`) starts the command in DIR, and `-R DIR`
    (`--root=DIR`) makes DIR its root and its starting folder, which is the
    `cd` refused above in unshare's spelling. unshare takes any unique prefix
    of a long option, so `--r=/tmp` is `--root=/tmp` and `--w=/tmp` is
    `--wd=/tmp`, and every prefix is read. The path checks below do not see
    the folder: an attached value is part of an option word they skip. Only
    an `unshare` with a git word or a command line after it is read, and
    every word between is read, an option's value included, so over-refusing
    is the cheap side. `-r` is `--map-root-user`, which moves nothing.
    """

    for index, word in enumerate(segment):
        rest = segment[index + 1 :]
        if _wrapper_name(word) != "unshare" or not (
            _runs_git(rest) or any(_command_strings(option) for option in rest)
        ):
            continue
        for option in rest:
            name = option.partition("=")[0]
            if name.startswith("--"):
                if len(name) > 2 and (
                    "--wd".startswith(name) or "--root".startswith(name)
                ):
                    return option
            elif name.startswith("-") and ("w" in name or "R" in name):
                return option
            if _is_named(option, "git") or _command_strings(option):
                break
    return None


# The options of each wrapper that move its command to another folder or hand
# it settings no assignment check reads. Each is matched as a prefix, the way
# `unshare` is, so an abbreviation is refused too.
_WRAPPER_FOLDER_OPTIONS = {
    "bwrap": ("--chdir", "--setenv", "--unsetenv", "--clearenv"),
    # `--wd` is a prefix of `--wdns`, so that entry covers both.
    "nsenter": ("--wdns", "--env"),
    # `--env` itself is a prefix of `--env-fd`, so that entry covers both.
    "flatpak-spawn": ("--directory", "--env-fd", "--clear-env", "--unset-env"),
}
# Short options that do the same: `nsenter -w/tmp` (`--wd`), `nsenter -W/tmp`
# (`--wdns`) and `nsenter -e` (`--env`). Each letter is looked for on its own.
_WRAPPER_FOLDER_LETTERS = {"nsenter": ("w", "W", "e")}


def _wrapper_moves_git(segment: list[str]) -> tuple[str, str] | None:
    """Return the wrapper and option that start git somewhere this hook cannot see.

    `bwrap --chdir DIR`, `nsenter --wd=DIR` (`-wDIR`) or `--wdns=DIR` (`-WDIR`)
    and `flatpak-spawn --directory=DIR` start their command in DIR, outside any repository, so
    `git diff -- x .env` falls back to --no-index and prints /tmp/.env, as
    after `cd /tmp` or `unshare -w`. `flatpak-spawn --env=NAME=VALUE` hands git
    a setting such as GIT_EXTERNAL_DIFF that no assignment check reads, as
    `bwrap --setenv NAME VALUE` does. `bwrap --unsetenv` and `--clearenv` and
    `flatpak-spawn --unset-env` and `--clear-env` take away the settings git
    is run with, `safe.bareRepository` among them, and `nsenter --env` (`-e`)
    hands git the environment of another process.
    `systemd-run` starts its command as a service whose folder is the home
    folder unless `--working-directory` or `-p WorkingDirectory=` says
    otherwise, and `--setenv` hands it settings the same way, so any
    `systemd-run` with a git word or a command line after it is refused.
    Only a wrapper with a git word or a command line after it is read, and
    every word up to that is read, an option's value included, so
    over-refusing is the cheap side
    (Danathar/atomic-image-builder#951 and #958).
    """

    for index, word in enumerate(segment):
        rest = segment[index + 1 :]
        program = _wrapper_name(word)
        if program not in _WRAPPER_FOLDER_OPTIONS and program != "systemd-run":
            continue
        if not (_runs_git(rest) or any(_command_strings(option) for option in rest)):
            continue
        if program == "systemd-run":
            return program, "(any form)"
        for option in rest:
            name = option.partition("=")[0]
            if name.startswith("--"):
                if len(name) > 2 and any(
                    long.startswith(name) for long in _WRAPPER_FOLDER_OPTIONS[program]
                ):
                    return program, option
            elif name.startswith("-") and any(
                letter in name for letter in _WRAPPER_FOLDER_LETTERS.get(program, ())
            ):
                return program, option
            if _is_named(option, "git") or _command_strings(option):
                break
    return None


def _wrapper_refusal(program: str, option: str) -> str:
    """Return the reason `program` with `option` is refused."""

    return (
        f"Blocked: `{program} {option}` starts git in another folder or changes "
        "its settings where no check reads them, and every path this hook checks is "
        "resolved inside the checkout. `bwrap --chdir /tmp git diff -- x .env` "
        "names two files that look like the repository's, while git, run "
        "outside any repository, falls back to --no-index and prints "
        "/tmp/.env; `flatpak-spawn --env=GIT_EXTERNAL_DIFF=prog git diff` "
        "runs prog; `systemd-run` starts its command in the home folder. It "
        "is the `cd` refused here, spelled as an option of the wrapper. Run "
        "git from the checkout without it."
    )


def _given_a_variable_refusal() -> str:
    """Return the refusal for a shell handed a variable or told to export."""

    return (
        "Blocked: a variable set in front of a shell (`NAME=value bash "
        "-c '...'`), or a shell told to export what it assigns (`bash "
        "-a -c '...'`), is in the environment of the git, gh, python3 "
        "or ruff command inside the string: `GIT_EXTERNAL_DIFF=prog "
        "bash -c 'git diff HEAD~1 HEAD'` runs prog once per changed "
        "path. Run the command without the variable or the option "
        "(#806)."
    )


def _cleared_refusal(cleared: str) -> str:
    """Return the refusal for `cleared`, which drops the settings env."""

    return (
        f"Blocked: `{cleared}` runs git without the GIT_CONFIG_* "
        "variables that set safe.bareRepository=explicit from "
        ".claude/settings.json. That setting stops git from using a bare "
        "repository folder a branch commits, whose config can name a "
        "program for git to run while it renders a diff: `env -i git "
        "log -p` or `env -u GIT_CONFIG_COUNT git log -p` inside such a "
        "folder runs it. Run git without clearing its environment (#705)."
    )


def _session_outside_refusal() -> str:
    """Return the reason a gated command is refused from outside the checkout."""

    return (
        "Blocked: the session's working directory is outside the checkout "
        "(the Bash tool keeps a `cd` from an earlier call), and every path "
        "this hook checks is resolved inside it. git, gh, the test wrapper, "
        "ruff and a command line handed to another program are refused there. "
        "A `cd` back in the same string does not lift this. Run `cd "
        f"{shlex.quote(str(_REPO))}` in a call of its own, then run the "
        "command in the next call."
    )


def _chdir_refusal(chdir: str, program: str = "env") -> str:
    """Return the reason `program` with the folder option `chdir` is refused."""

    return (
        f"Blocked: `{program} {chdir}` starts git in another folder, and every "
        "path this hook checks is resolved inside the checkout. `env "
        "--chdir=.. git diff -- repo/README.md repo/.env` names two "
        "files that look like the repository's, while git, run outside "
        "any repository, falls back to --no-index and prints .env. It "
        f"is the `cd` refused here, spelled as an option of {program}. Run "
        "git from the checkout without it."
    )


def _exec_clears_settings(arguments: list[str]) -> str | None:
    """Return the `-c` of bash's `exec`, which runs the command with no environment."""

    index = 0
    while index < len(arguments):
        word = arguments[index]
        if word == "--" or not word.startswith("-") or word == "-":
            return None
        if "c" in word[1:]:
            return word
        index += 2 if word.endswith("a") else 1
    return None


def _has_substitution(segment: list[str]) -> bool:
    """Whether any word of `segment` is built by running another command.

    Read off the words as typed rather than off their quote-masked twins, so
    a single-quoted `$` is refused too. That is the same answer `_UNEXPANDED`
    already gives for `git diff`, and the same one the `_GATED_PREFIXES`
    branch gives: bash expands `$` inside double quotes, the twins mask it
    either way, and a gate that told the two apart by reading the twin would
    miss `"$(...)"` - the spelling most likely to be written.
    """

    return any(
        word.startswith(_PROCESS_SUBSTITUTION) or "$" in word or "`" in word
        for word in segment
    )


def _env_arguments(segment: list[str]) -> list[str] | None:
    """Return the words `env` receives, when `env` is what this segment runs.

    `-S` is env's `--split-string` only when env is the command reading it.
    It is also git's pickaxe, and the two are the same two characters:
    `git log -S env` carries the letter *and* the word `env`, and a scan that
    asked whether the segment contained both refused a command that splits
    nothing - a false refusal of an allow-listed command, which is the
    expensive direction for a gate to be wrong in. Content cannot tell the
    two apart; only position can, so the search starts at the command name
    and reads nothing to the left of it.

    Redirections, their targets and leading assignments are stepped over the
    way `_command_words` steps over them, because bash lets all three stand
    before the command name. Unlike `_command_words` this stops *at* the
    wrapper rather than stepping over it, since the wrapper is the command
    whose options are being read.
    """

    index = 0
    while index < len(segment):
        word = segment[index]
        if _REDIRECTION.match(word):
            index += 2  # the operator and its target
            continue
        if (
            _DESCRIPTOR.match(word)
            and index + 1 < len(segment)
            and _REDIRECTION.match(segment[index + 1])
        ):
            index += 1  # the descriptor; the operator is next
            continue
        if _ASSIGNMENT.match(word):
            index += 1
            continue
        if word == "env" or word.endswith("/env"):
            return segment[index + 1 :]
        return None
    return None


def _splits_a_string(segment: list[str]) -> bool:
    """Whether this segment is an `env -S`, which hides a command in a word."""

    arguments = _env_arguments(segment)
    if arguments is None:
        return False
    if any(_ENV_SPLIT_STRING.match(word) for word in arguments):
        return True
    return _env_options_split(arguments)


def _env_options_split(arguments: list[str]) -> bool:
    """Whether env's own options, read the way GNU env reads them, include -S.

    GNU env takes a long option as any unambiguous prefix of its name
    (`--split`, `--sp=...`, `--s`) and packs short options into one word
    (`-vS`, `-iS`), so `_ENV_SPLIT_STRING` alone misses both. The walk stops
    at the first word that is not an option, as `_env_clears_settings` does.
    """

    index = 0
    while index < len(arguments):
        word = arguments[index]
        if word == "-":
            index += 1
            continue
        if word == "--" or not word.startswith("-"):
            return False
        if word.startswith("--"):
            name, equals, _value = word.partition("=")
            if len(name) > 2 and "--split-string".startswith(name):
                return True
            takes_value = len(name) > 2 and any(
                option.startswith(name) for option in (*_ENV_VALUE_LONG, "--unset")
            )
            index += 2 if takes_value and not equals else 1
            continue
        step = 1
        for position, letter in enumerate(word[1:]):
            if letter == "S":
                return True
            if letter in "uCa":
                step = 1 if word[position + 2 :] else 2
                break
        index += step
    return False


def _gated_prefix(segment: list[str]) -> tuple[str, ...] | None:
    """Return the gated allow row the segment's leading words match.

    `_GATED_PREFIXES` and `_EXACT_ROWS` alike. An exact row is matched as a
    prefix too, so `ruff check . --output-file=x` is read as `ruff check .`
    with more after it - a string that prompts today, and refusing it costs
    nothing.

    Behind a wrapper the name may stand after the wrapper's own options
    (`command -p gh pr list >out`), so every later word is tried as the
    start. So it is behind a program this hook neither checks nor steps over:
    `setarch x86_64 gh pr view 1 --json number --jq env` and `strace -o
    /dev/null gh ...` run gh with the words after it, and bypass and auto
    modes prompt for neither, so every later word is tried there too - the
    reach `_runs_git` gives git, which counts a `git` anywhere in the
    segment (#645). Only when the first word is itself git, gh, python3 or
    ruff does that word alone name the command.
    """

    words, wrappers, _assigned = _command_words(segment)
    if wrappers or not words or not _GUARDED_NAME.fullmatch(words[0]):
        starts = range(len(words))
    else:
        starts = range(1)
    return _gated_row(words, starts)


def _gated_row(words: list[str], starts: range) -> tuple[str, ...] | None:
    """Return the first gated allow row that begins at one of `starts`.

    The row's command name may be written as a path to it (`/usr/bin/gh pr
    view ...`, #653) or as a wildcard that can expand to it (`/usr/bin/g? pr
    view ...`, #650; `g? pr view ...`, #653); the rest of the row is matched
    word for word.
    """

    for start in starts:
        name = words[start] if start < len(words) else ""
        globbed = _glob_names(name)
        for prefix in _GATED_PREFIXES + _EXACT_ROWS:
            head = (
                name == prefix[0]
                or name.endswith("/" + prefix[0])
                or prefix[0] in globbed
            )
            if head and tuple(words[start + 1 : start + len(prefix)]) == prefix[1:]:
                return prefix
    return None


def _xargs_runs(segment: list[str]) -> str | None:
    """Return the allow-listed command `xargs` runs in `segment`, if it runs one.

    xargs appends the words it reads from standard input, or from the file
    `-a FILE` names, to the command it runs, so the operands that command
    receives are not in the string: `xargs git diff <list.txt` is `git diff
    /dev/null ./secrets.yaml` when list.txt says so, and every rule here
    reads words this string never carries. The matcher's `:*` test accepts
    `xargs <prefix>` as readily as `<prefix>`, so nothing prompts either.

    xargs counts wherever it stands in the wrapper chain: first, behind
    another wrapper (`timeout 5 xargs git diff`), or ahead of options of its
    own (`xargs -r -0 git diff`). As in `_gated_prefix`, every word after it
    is tried as the start of the command it runs, since its options are not
    modelled. The command counts when an allow row approves it - a git row,
    a `:*` prefix or an exact row. `xargs echo` and `xargs wc -l` match no
    row and prompt on their own, and so does `xargs git commit`, which is an
    ask row; refusing those would take away a prompt the user could answer.
    A path to xargs is xargs, in the chain and among the words after a
    wrapper's options (`timeout 5 /usr/bin/xargs git diff`).
    """

    words, wrappers, _assigned = _command_words(segment)
    chain = wrappers + words
    names = [_wrapper_name(word) for word in chain]
    if not wrappers or "xargs" not in names:
        return None
    after = chain[names.index("xargs") + 1 :]
    git_prefix = _allowed_git_prefix(after)
    if git_prefix is not None:
        return " ".join(("git", *git_prefix))
    row = _gated_row(after, range(len(after)))
    return " ".join(row) if row else None


def _spelled_wrapper(segment: list[str]) -> tuple[str, str] | None:
    r"""Return a word ending in a wrapper's name before an approved command.

    The matcher cuts a word at its last `/` or `\` and steps over it when
    what is left is a wrapper's name, so the rule that approves the string
    never sees that word, while bash runs the file it names: `./shim/nohup
    git diff HEAD` is approved as `git diff HEAD`. Only the bare name and the
    system's copies (`/usr/bin/<name>`, `/bin/<name>`) are left alone. The
    test is on the word's ending rather than its last component, because
    bash removes an unquoted `\` before this hook sees the word: the matcher
    reads `/usr/bin\timeout` as `timeout`, and it reaches here as
    `/usr/bintimeout`.

    The words read run from the start of the chain to the first `git` or the
    first gated row, which is where the matcher starts comparing. A command
    no allow row covers prompts on its own and is not read. Returns the word
    and the wrapper name it ends in.
    """

    words, wrappers, _assigned = _command_words(segment)
    chain = wrappers + words
    found = None
    for index, word in enumerate(chain):
        if _is_named(word, "git"):
            return found
        if _gated_row(chain, range(index, index + 1)):
            return found
        if found is None and not _is_system_wrapper(word):
            name = next(
                (name for name in _COMMAND_WRAPPERS if word.endswith(name)), None
            )
            if name is not None:
                found = (word, name)
    return None


def _names_guarded(text: str) -> bool:
    r"""Whether `text` names a guarded command, as written or as bash reads it.

    The shell the string is handed to drops quotes and backslashes before it
    looks a name up, so `g""it`, `gi\t` and `$'git'` inside it all run git
    while `\bgit\b` finds nothing. The text with `$`, quotes and backslashes
    removed is tried too, and so is the text with its `$'...'` escapes decoded
    first (`$'\x67it'`). So is each word of it that a brace group or a
    wildcard path can make a guarded name of (`g{i,x}t`, `/usr/bin/g?t`,
    #650), and each word of it with every extglob group written as `*`
    (`/usr/bin/g@(i)t` is `/usr/bin/g*t`; see `_extglob_flattened`).
    Removing more can only refuse more, and a string that passes as written
    keeps passing unless that text names a command.
    """

    decoded = _UNQUOTE.sub("", _drop_quote_dollars(text))
    return bool(
        _GUARDED_NAME.search(text)
        or _GUARDED_NAME.search(_UNQUOTE.sub("", text))
        or _GUARDED_NAME.search(decoded)
        or any(
            _brace_names(word) or _glob_names(word)
            for word in _STRING_WORD.split(decoded)
        )
        or any(
            _glob_names(word)
            for word in _STRING_WORD.split(_extglob_flattened(decoded))
        )
    )


def _extglob_flattened(text: str) -> str:
    r"""Return `text` with each extglob group written as the `*` it stands for.

    With `shopt -s extglob` on, `@(...)`, `?(...)`, `*(...)`, `+(...)` and
    `!(...)` are part of the word they touch and match files the way `*`
    does, and a command string can turn extglob on for its own next line.
    `_STRING_WORD` splits at the `(`, so `/usr/bin/g@(i)t` was read as
    `/usr/bin/g@`, `i` and `t`, none of them git, and `bash -c $'shopt -s
    extglob\n/usr/bin/g@(i)t diff /dev/null ./.env'` was never read as a
    command line. As `/usr/bin/g*t` it is the wildcard path `_glob_names`
    reads as git. A group matches no more than `*` does, so the reading can
    only read more strings. One pass, with each opened `(` on a stack: a
    group ends at its matching `)`, the `*` it leaves opens the next group a
    `(` touches (`g@(i)(t)` is `g*`, as bash reads `*(t)`), and a `(` with
    no matching `)` is left as typed.
    """

    out: list[str] = []
    opened: list[int | None] = []
    for char in text:
        if char == "(":
            opened.append(len(out) if out and out[-1] in _EXTGLOB_OPENERS else None)
            out.append(char)
        elif char == ")" and opened:
            start = opened.pop()
            if start is None:
                out.append(char)
            else:
                del out[start - 1 :]
                out.append("*")
        else:
            out.append(char)
    return "".join(out)


def _brace_names(word: str) -> frozenset[str]:
    """Return the guarded names bash's brace expansion of `word` can make.

    Empty when `word` holds no group bash would expand. A name counts as a
    word of its own, as the end of a path (`{/usr/bin/,}git`), or as a
    wildcard path `_glob_names` reads. Past `_MAX_BRACE_FORMS` words the
    expansion is not listed: a name counts when its letters stand in that
    order in the word with the brace punctuation taken out and each `..`
    sequence written out as its whole range. Every word the expansion makes
    is spelled by such a subsequence, so a long group never hides a name; it
    can only be read as naming one it does not make.
    """

    if "{" not in word or not _EXPANDING_BRACE.search(word):
        return frozenset()
    forms = _brace_forms(word)
    if forms is None:
        flat = _BRACE_GROUP.sub(_sequence_range, word)
        flat = re.sub(r"[{},]", "", flat)
        return frozenset(name for name in _GUARDED_NAMES if _in_order(name, flat))
    if forms == [word]:
        return frozenset()
    names: set[str] = set()
    for form in forms:
        names.update(_glob_names(form))
        names.update(
            name for name in _GUARDED_NAMES if form == name or form.endswith("/" + name)
        )
    return frozenset(names)


def _brace_forms(word: str) -> list[str] | None:
    """Return the words bash's brace expansion makes of `word`, or None past the cap.

    Innermost groups first. A literal group's braces are swapped for stand-ins
    while the groups around it are read, and put back at the end.
    """

    pending, forms = [word], []
    while pending:
        form = pending.pop()
        group = _expanding_group(form)
        if group is None:
            forms.append(form.replace(_LITERAL_OPEN, "{").replace(_LITERAL_CLOSE, "}"))
            continue
        form, start, end, alternatives = group
        pending.extend(form[:start] + choice + form[end:] for choice in alternatives)
        if len(pending) + len(forms) > _MAX_BRACE_FORMS:
            return None
    return forms


def _expanding_group(form: str) -> tuple[str, int, int, list[str]] | None:
    """Return the first innermost brace group of `form` that bash would expand.

    Returned with `form` as rewritten to set the literal groups before it
    aside, the group's span in it, and what the group expands to.
    """

    while True:
        group = _BRACE_GROUP.search(form)
        if group is None:
            return None
        alternatives = _brace_alternatives(group.group(1))
        if alternatives is not None:
            return form, group.start(), group.end(), alternatives
        literal = _LITERAL_OPEN + group.group(1) + _LITERAL_CLOSE
        form = form[: group.start()] + literal + form[group.end() :]


def _brace_alternatives(body: str) -> list[str] | None:
    """Return what a brace group with `body` inside expands to; None if literal.

    A comma list, or a `..` sequence of two letters or two integers. A
    sequence's step is ignored, which lists more words than bash makes and
    never fewer, and an integer range longer than the cap is cut just past
    it, which is enough to stop `_brace_forms` listing.
    """

    if "," in body:
        return body.split(",")
    sequence = _BRACE_SEQUENCE.fullmatch(body)
    if sequence is None:
        return None
    first, last = sequence.group(1), sequence.group(2)
    if first.isalpha() != last.isalpha():
        return None
    if first.isalpha():
        low, high = sorted((ord(first), ord(last)))
        return [chr(code) for code in range(low, high + 1)]
    low, high = sorted((int(first), int(last)))
    return [str(number) for number in range(low, min(high, low + _MAX_BRACE_FORMS) + 1)]


def _sequence_range(group: re.Match[str]) -> str:
    """Return a `..` sequence group as every character it can put in a word."""

    sequence = _BRACE_SEQUENCE.fullmatch(group.group(1))
    if sequence is None:
        return group.group(0)
    first, last = sequence.group(1), sequence.group(2)
    if first.isalpha() and last.isalpha():
        low, high = sorted((ord(first), ord(last)))
        return "".join(chr(code) for code in range(low, high + 1))
    return "-0123456789"


def _in_order(name: str, text: str) -> bool:
    """Whether the letters of `name` stand in `text` in that order."""

    rest = iter(text)
    return all(letter in rest for letter in name)


def _glob_names(word: str) -> frozenset[str]:
    """Return the guarded names a wildcard in `word` can expand to.

    bash matches a word holding `*`, `?` or `[` against the files on disk, so
    `/usr/bin/g?t` runs /usr/bin/git (#650). A word with no `/` counts too
    (#653): with any file named git in the working directory, `g?t` expands
    to the word `git`, which has no `/`, so bash looks it up on PATH and runs
    /usr/bin/git - the file only has to exist. Only the last component is
    read, since an earlier one only picks the directory. A last component of
    nothing but `*` and `?` names no program in particular - bash runs the
    first file it matches in sorted order - and is left alone here, so `ls
    src/*` is not read as running git; as a command word it is refused by
    `_wildcard_command`. A bracket expression is read as `?`.
    """

    pattern = word.rsplit("/", 1)[-1]
    if _GLOB.isdisjoint(pattern) or not pattern.strip("*?"):
        return frozenset()
    pattern = _GLOB_BRACKET.sub("?", pattern)
    return frozenset(
        name for name in _GUARDED_NAMES if fnmatch.fnmatchcase(name, pattern)
    )


def _is_named(word: str, name: str) -> bool:
    """Whether bash can run `name` from the word `word`.

    Spelled out, as the end of a path, or as a wildcard path that can expand
    to it (#650). A brace group that makes the name is refused outright
    before this is asked; see `_brace_built_name`.
    """

    return word == name or word.endswith("/" + name) or name in _glob_names(word)


def _wildcard_command(segment: list[str]) -> str | None:
    """Return the command word of `segment` if it is made only of wildcards.

    bash expands `*`, `???` or `./*` to the files it matches and runs the
    first in sorted order, by its name, so a working directory whose first
    entry is a file named git makes `* diff --no-index /dev/null .env` run
    /usr/bin/git (#653). The command word is the first word, or behind a
    wrapper the first word after the wrapper's options and numbers
    (`timeout 5 *`, `nice -n 5 *`). An option's value that is not a number
    (`stdbuf -o L *`) is read as the command word, which can only miss.
    """

    words, wrappers, _assigned = _command_words(segment)
    for word in words:
        if wrappers and (word.startswith("-") or _WRAPPER_NUMBER.fullmatch(word)):
            continue
        pattern = word.rsplit("/", 1)[-1]
        if pattern and not pattern.strip("*?"):
            return word
        return None
    return None


def _brace_built_name(segment: list[str], twins: list[str]) -> tuple[str, str] | None:
    """Return a word of `segment` whose braces make a guarded name, and the name.

    Only a word whose twin holds an unquoted `{` is read, since bash expands no
    quoted brace: `git commit -m '{git,}'` is left alone.
    """

    for word, twin in zip(segment, twins, strict=True):
        if "{" in twin:
            names = _brace_names(word)
            if names:
                return word, min(names)
    return None


def _command_strings(word: str) -> list[str]:
    r"""Return the command lines `word` may hand a shell.

    The word itself when it holds more than one word of its own; the value of
    a long option glued on with `=`; and, for a short-option cluster, the rest
    of the word after its first letter (`-cGIT_EXTERNAL_DIFF=x git diff`),
    after any letter where a guarded name starts (`-qcgit diff ...`), and
    after any letter where a brace group builds one (`-qcg{,}it diff ...`).

    The shell the string is handed to drops each `\<newline>` outside single
    quotes before it reads a word, as `_join_continuations` does for the top
    level, so `bash -c 'gi\<newline>t diff /dev/null ./.env'` runs git while
    neither `gi` nor `t` names it. The word is read joined as well as written;
    reading both can only refuse more.
    """

    joined = _join_continuations(word)
    if joined != word:
        return list(dict.fromkeys(_command_strings(joined) + _spelled_strings(word)))
    return _spelled_strings(word)


def _spelled_strings(word: str) -> list[str]:
    """Return `_command_strings` of `word` as written, continuations unjoined."""

    texts = []
    if _COMMAND_STRING.search(word):
        texts.append(word)
    if word.startswith("--"):
        if "=" in word:
            texts.append(word.split("=", 1)[1])
    else:
        cluster = _SHORT_CLUSTER.match(word)
        if cluster is not None:
            for cut in range(2, cluster.end() + 1):
                if (
                    cut == 2
                    or _GUARDED_START.match(word, cut)
                    or _brace_names((word[cut:].split(None, 1) or [""])[0])
                ):
                    texts.append(word[cut:])
    return [text for text in texts if _names_guarded(text)]


# The shells that take `-a` and `-o allexport` as options of their own, or are
# near enough to be read as one.
_SHELLS = frozenset(
    {"bash", "rbash", "sh", "dash", "ash", "zsh", "ksh", "mksh", "fish", "csh", "tcsh"}
)
# The programs and builtins that run a string they are given, in the
# environment they were started with. Text handed to any other command
# (`LC_ALL=C grep 'git diff' docs`) is not run, so it is not read here.
_STRING_PROGRAMS = _SHELLS | frozenset(
    {"eval", "trap", "script", "su", "runuser", "flock", "watch"}
)
# The programs that run what they read from standard input. `.` and `source`
# do when the file they are given is /dev/stdin.
_INPUT_PROGRAMS = _SHELLS | frozenset({"script", "su", "runuser", ".", "source"})
# Programs that start the one named after their options, and are not wrappers
# the permission matcher steps over.
_LAUNCHERS = frozenset(
    {"busybox", "setsid", "ionice", "chrt", "taskset", "flock", "sudo", "doas"}
    | {"unshare", "nsenter", "strace"}
)

# The options of each wrapper whose value is the next word: a short one that
# ends its cluster, or a long one with no `=`, abbreviated or not. `env -S` is
# left out because its value is the command line env runs.
_WRAPPER_VALUE_OPTIONS = {
    "env": re.compile(r"-[i0v]*[uCa]|--(u|c|a)[a-z0-9-]*"),
    "exec": re.compile(r"-[cl]*a"),
    "nice": re.compile(r"-n|--a[a-z]*"),
    "stdbuf": re.compile(r"-[ioe]|--[ioe][a-z]*"),
    "time": re.compile(r"-[apqv]*[fo]|--[fo][a-z]*"),
    "timeout": re.compile(r"-[fpv]*[ks]|--[ks][a-z-]*"),
    "xargs": re.compile(r"-[0oprtx]*[adEILnPs]|--(a|d|process|max-[apc])[a-z-]*"),
}


def _is_program(word: str, programs: frozenset[str]) -> bool:
    """Whether bash can run one of `programs` from the word `word`.

    By name, as the end of a path, or as a wildcard or brace spelling of it
    (`/bin/b?sh`), as `_glob_names` reads the guarded names.
    """

    for form in _brace_forms(word) or [word]:
        name = _wrapper_name(form)
        if name in programs:
            return True
        if _GLOB.isdisjoint(name) or not name.strip("*?"):
            continue
        pattern = _GLOB_BRACKET.sub("?", name)
        if any(fnmatch.fnmatchcase(program, pattern) for program in programs):
            return True
    return False


def _expanded_program(segment: list[str]) -> bool:
    """Whether the program `segment` runs is named by an expansion.

    `$SHELL -c`, `"$BASH" -c` and `$(command -v bash) -c` can each be a shell,
    so they are read as one. Only the command word is asked, or behind a
    wrapper the first word after the wrapper's options and numbers.
    """

    if segment[:1] == ["$"]:
        return True
    words, wrappers, _assigned = _command_words(segment)
    for word in words:
        if wrappers and (word.startswith("-") or _WRAPPER_NUMBER.fullmatch(word)):
            continue
        return "$" in word or "`" in word
    return False


def _wrapped_expansion(words: list[str], wrapper: str) -> bool:
    """Whether the program `wrapper` starts from `words` is named by an expansion.

    Steps over the wrapper's options with their values, the time limit of
    `timeout`, and assignments, so `env -u X $SHELL` counts and the argument in
    `xargs grep "$PATTERN"` does not. A wrapper started by a wrapper is read the
    same way. Behind a launcher, whose options are not listed, any expansion
    counts.
    """

    name = _wrapper_name(wrapper)
    limit = name == "timeout"
    rest = list(words)
    while rest:
        word = rest.pop(0)
        if word.startswith("-"):
            takes_value = _WRAPPER_VALUE_OPTIONS.get(name)
            if takes_value is not None and takes_value.fullmatch(word):
                del rest[:1]
        elif _ASSIGNMENT.match(word):
            continue  # `env NAME=value $SHELL`: a variable, not the program
        elif limit:
            limit = False
        elif _WRAPPER_NUMBER.fullmatch(word):
            continue  # `timeout $OPTIONS 5 $SHELL`: the limit after an expansion
        elif _wrapper_name(word) in _COMMAND_WRAPPERS:
            name = _wrapper_name(word)
            limit = name == "timeout"
        elif _wrapper_name(word) in _LAUNCHERS:
            return any("$" in later or "`" in later for later in rest)
        else:
            return "$" in word or "`" in word
    return False


def _reads_commands_from_input(
    segment: list[str], twins: list[str], piped: bool
) -> bool:
    """Whether `segment` is a shell that takes commands from a pipe or redirection.

    `echo 'git diff' | bash` and `bash <<EOF` run git in the environment bash
    was given, and no string stands after the shell's name to say so. Any
    such shell counts, whatever arrives on its standard input. A command
    `eval` runs reads that input too: `eval 'source /dev/stdin'`.
    """

    if not (piped or any(twin.startswith("<") for twin in twins)):
        return False
    words, wrappers, _assigned = _command_words(segment)
    if words[:1] == ["eval"]:
        # The first segment returned is the `eval` itself.
        run = _eval_segments([(words, words)])[0][1:]
        if any(_reads_commands_from_input(*inner, True) for inner in run):
            return True
    if wrappers:
        expanded = _wrapped_expansion(words, wrappers[-1])
    else:
        expanded = _expanded_program(segment)
    if expanded or any(_is_program(word, _INPUT_PROGRAMS) for word in words[:1]):
        return True
    if not (wrappers or (words and _wrapper_name(words[0]) in _LAUNCHERS)):
        return False
    # Behind a wrapper the shell may follow an option's value (`env -u X
    # bash`). `.` and `source` are left out: there `.` is a folder (`find .`).
    return any(_is_program(word, _INPUT_PROGRAMS - {".", "source"}) for word in words)


# `echo`'s own options, and one conversion of a printf format, `%%` included.
_ECHO_OPTION = re.compile(r"-[neE]+")
_PRINTF_CONVERSION = re.compile(
    r"%(?:%|[-+ #0]*(?:\*|[0-9]+)?(?:\.(?:\*|[0-9]*))?[A-Za-z])"
)


def _printf_output(template: str, values: list[str]) -> str:
    """Return what `printf template values...` prints, near enough to read it.

    Each conversion prints its value as written, and the format is used again
    while values are left, as printf does.
    """

    template = _decode_ansi_c(template)
    left = list(values)

    def convert(match: re.Match[str]) -> str:
        conversion = match.group()
        if conversion == "%%":
            return "%"
        del left[: conversion.count("*")]
        value = left.pop(0) if left else ""
        return _decode_ansi_c(value) if conversion.endswith("b") else value

    printed = [_PRINTF_CONVERSION.sub(convert, template)]
    used = len(values) - len(left)
    if used:
        # Every pass uses the same number of values, so the passes are counted.
        for _start in range(used, len(values), used):
            printed.append(_PRINTF_CONVERSION.sub(convert, template))
    return "".join(printed)


def _printed_text(segment: list[str]) -> str | None:
    r"""Return the text an `echo` or `printf` prints, or None for another command.

    `printf 'set -e\ngit diff ...\n' | sh` runs git on a line of its own, while
    the word as typed holds `ngit`, which names nothing (#809). Backslash
    escapes are decoded for `echo` without `-e` too, as some shells do.
    """

    words = _command_words(segment)[0]
    name = _wrapper_name(words[0]) if words else ""
    operands = words[1:]
    if name == "echo":
        while operands and _ECHO_OPTION.fullmatch(operands[0]):
            operands = operands[1:]
        return _decode_ansi_c(" ".join(operands))
    if name == "printf":
        if operands[:1] == ["--"]:
            operands = operands[1:]
        # `printf -v NAME` stores its text and prints nothing.
        if operands and operands[0] != "-v":
            return _printf_output(operands[0], operands[1:])
    return None


def _expansion_takes_a_string(words: list[str]) -> bool:
    """Whether an expansion in `words` stands before a `-c` option.

    `env -u X $SHELL -c` and `setsid $SHELL -c` put the shell behind a value or
    a launcher, where `_expanded_program` does not look.
    """

    expanded = False
    for word in words:
        cluster = _SHORT_CLUSTER.match(word)
        if expanded and cluster is not None and "c" in cluster.group():
            return True
        expanded = expanded or "$" in word or "`" in word
    return False


def _before_a_run_string(segment: list[str]) -> list[str] | None:
    """Return the words before a guarded command string this segment runs.

    `bash -c 'git diff HEAD'` runs git in the environment bash was given, and
    the string is otherwise read as though it stood alone. None when no
    program in `_STRING_PROGRAMS`, or named by an expansion, stands before such
    a string.
    """

    for index, word in enumerate(segment):
        if _command_strings(word) and (
            any(_is_program(before, _STRING_PROGRAMS) for before in segment[:index])
            or _expanded_program(segment[:index])
            or _expansion_takes_a_string(segment[: index + 1])
        ):
            return segment[:index]
    return None


def _gives_a_run_string_a_variable(before: list[str]) -> bool:
    """Whether the words before a run string set a variable git inside it reads.

    `GIT_EXTERNAL_DIFF=prog bash -c 'git diff'` sets it in front of the shell,
    and `bash -a -c 'GIT_EXTERNAL_DIFF=prog; git diff'` has the shell export
    what the string assigns.
    """

    return any(_ASSIGNMENT.match(word) for word in before) or (
        (
            any(_is_program(word, _SHELLS) for word in before)
            or any("$" in word or "`" in word for word in before)
        )
        and _names_allexport(before)
    )


def _runs_git(words: list[str]) -> bool:
    """Whether `words` name git at all, whichever subcommand follows."""

    return any(_is_named(word, "git") for word in words)


def _runs_gated_git(words: list[str]) -> bool:
    """Whether `words` runs one of the gated git subcommands.

    Any word after a `git` counts, rather than the first word that does not
    look like an option: `git -c key=value diff` would otherwise be read as
    running `key=value` and skip the gate. The cost of the wider test is that
    `git commit -m "diff"` is gated too, which changes nothing - the refusals
    below still only fire on an option `git commit` does not take. A gated
    subcommand after any `git` is one after the first, so the words are read
    once: asking it of every `git` in turn took minutes on `git git git ...`.
    """

    first = next(
        (index for index, word in enumerate(words) if _is_named(word, "git")),
        None,
    )
    if first is None:
        return False
    return any(later in _GATED_SUBCOMMANDS for later in words[first + 1 :])


def _eval_segments(
    segments: list[tuple[list[str], list[str]]],
    depth: int = 0,
    piped: set[int] | None = None,
) -> tuple[list[tuple[list[str], list[str]]], list[str]]:
    """Put the commands an `eval` runs after it, and return their words too.

    `eval` joins its operands with spaces and runs the result in this shell,
    so `eval 'cd /tmp'; git diff -- x .env` leaves the checkout, `eval
    'HOME=/tmp'` and `eval 'export HOME=/tmp'` give git a home of the
    command's choosing, and `eval 'unset GIT_CONFIG_COUNT'` takes the
    settings env away, each with the change in one quoted word no segment
    check reads (the shared corpus rows `dir-change-eval-cd-then-diff`,
    `home-eval-assignment`, `home-eval-export` and `settings-env-eval-unset`).
    The joined text is lexed as a command line of its own and its segments
    follow the `eval` segment, so every check that reads a segment reads the
    commands eval runs, and `eval` inside `eval` is followed to
    `_MAX_STRING_DEPTH`. The second value is the words of those commands, for
    the checks that read the whole string (a `declare -n` an eval makes
    changes what a later assignment does).
    """

    found: list[tuple[list[str], list[str]]] = []
    inner_words: list[str] = []
    for segment, twins in segments:
        found.append((segment, twins))
        words = _command_words(segment)[0]
        if not words or words[0] != "eval":
            continue
        operands = words[1:]
        if operands[:1] == ["--"]:
            operands = operands[1:]
        text = " ".join(operands)
        if not text.strip():
            continue
        if depth >= _MAX_STRING_DEPTH:
            raise _Unreadable(
                "`eval` nests deeper than this hook reads "
                f"({_MAX_STRING_DEPTH} deep). Run the commands on their own."
            )
        text = _drop_quote_dollars(
            _newlines_to_separators(_join_continuations(_strip_comments(text)))
        )
        spelled = _lex(text)
        masked = _lex(_mask_quotes(text))
        # Words and twins that do not pair up raise ValueError in the strict
        # zips below, which the caller refuses.
        inner, more = _eval_segments(
            _segments(*_arithmetic_assignments(spelled, masked), piped),
            depth + 1,
            piped,
        )
        found.extend(inner)
        inner_words.extend(spelled + more)
    return found, inner_words


# The compound commands a redirection can be written after, by the reserved
# word that opens each and the one that closes it. A `(` subshell closes at
# its `)`.
_GROUP_CLOSERS = {
    "{": "}",
    "if": "fi",
    "while": "done",
    "until": "done",
    "for": "done",
    "select": "done",
    "case": "esac",
}
# The reserved words that stand in front of a command without being its name.
_COMMAND_LEADERS = frozenset({"then", "do", "else", "elif", "!", "time"})
# The builtins whose operand is a command line this shell runs: `eval` at
# once, `trap` when the signal comes (`DEBUG` before every later command).
_STRING_RUNNERS = frozenset({"eval", "trap"})
# The builtins a trap's action can fire inside of. The action then gets what
# stands in front of them: `trap 'git diff' EXIT; GIT_EXTERNAL_DIFF=prog exit`.
_TRAP_CARRIERS = frozenset({"exit", "source", ".", "eval"})

_Unit = tuple[list[str] | None, list[str], list[str]]
_Words = tuple[list[str], list[str]]


def _compound_parts(
    words: list[str],
    masked: list[str],
    found: tuple[dict[str | None, list[str]], list[_Unit], list[str]],
    depth: int,
    repeated: list[_Words] | None = None,
    fed: list[_Words] | None = None,
) -> None:
    """Collect the groups, function bodies and simple commands of a command line.

    `found` is filled in place: the body of each function by its name, one
    unit per simple command or group, and every word read. A unit is the
    group's body (None for a simple command) with the words and twins that
    follow its closing word, which is where its redirections stand:
    `{ git diff HEAD; } >.env` is the body `git diff HEAD ;` and the words
    `> .env`. A function is `NAME ()` or `function NAME` before a compound
    body, `{ ...; }` or another. A name defined twice keeps both bodies, as a
    call between the two runs the first. The command line `eval` or `trap`
    runs is read the same way, so a function defined there is called later.

    `repeated`, when given, collects the bodies of loops and functions, which
    can run after a command written later. `fed`, when given, collects the
    words and twins of each compound that a pipe or a `<` after its closing
    word feeds.
    """

    functions, units, every = found
    every.extend(words)
    # Words and twins that do not pair up raise ValueError, which the caller
    # refuses.
    pairs = list(zip(words, masked, strict=True))
    # Each open compound: the word that closes it, where its body starts, the
    # function it is the body of, and for a `$(`, `<(` or `>(` the command
    # around it, which goes on after the `)`. Last, whether a pipe feeds it.
    stack: list[tuple[str, int, str | None, tuple | None, bool]] = []
    pipe = False
    # The words and twins of the compound `tail` closes, and whether piped.
    closed: tuple[_Words, bool] | None = None
    command: list[str] = []
    twins: list[str] = []
    tail: tuple[list[str], str | None] | None = None
    # Whether a pipe feeds the command being read.
    piped_command = False
    name: str | None = None
    position = True

    def close() -> None:
        """End the command read so far, and read what an eval or trap runs."""

        nonlocal command, twins, tail
        if tail is not None:
            body, owner = tail
            units.append((body, command, twins))
            functions.setdefault(owner, []).extend([";", *body])
            if (
                fed is not None
                and closed is not None
                and (closed[1] or any(twin.startswith("<") for twin in twins))
            ):
                fed.append(closed[0])
        else:
            units.append((None, command, twins))
            runs = _command_words(command)[0]
            if fed is not None and (
                piped_command or any(twin.startswith("<") for twin in twins)
            ):
                # What feeds a call feeds the functions its body calls too.
                called = _called_functions(runs, functions)
                fed.extend((body, body) for body in _reached_bodies(called, functions))
            if runs and runs[0] in _STRING_RUNNERS:
                operands = runs[1:]
                while operands and operands[0].startswith("-"):
                    operands = operands[1:]
                if runs[0] == "trap":
                    operands = operands[:1]
                if " ".join(operands).strip():
                    if depth >= _MAX_STRING_DEPTH:
                        raise _Unreadable(
                            f"`{runs[0]}` nests deeper than this hook reads "
                            f"({_MAX_STRING_DEPTH} deep). Run the commands on "
                            "their own."
                        )
                    text = _drop_quote_dollars(
                        _newlines_to_separators(
                            _join_continuations(_strip_comments(" ".join(operands)))
                        )
                    )
                    _compound_parts(
                        _lex(text),
                        _lex(_mask_quotes(text)),
                        found,
                        depth + 1,
                        repeated,
                        fed,
                    )
        command, twins, tail = [], [], None

    index = 0
    while index < len(pairs):
        word, twin = pairs[index]
        index += 1
        if (
            twin == "("
            and masked[index : index + 1] == [")"]
            and (name or len(command) == 1)
        ):
            # `NAME ()`, or `function NAME ()`: the body opens next.
            name = name or " ".join(command)
            command, twins, position = [], [], True
            index += 1
        elif twin == "(" or twin in _PROCESS_SUBSTITUTION:
            subshell = twin == "(" and position
            around = None if subshell else (command, twins, tail)
            stack.append((")", index, name, around, pipe))
            pipe = False
            command, twins, tail, name, position = [], [], None, None, True
        elif stack and twin == stack[-1][0] and (position or twin == ")"):
            closer, start, owner, around, piped = stack.pop()
            close()
            if (
                closer == "}"
                and stack
                and masked[stack[-1][1] - 1] in {"for", "select"}
                and "do" not in masked[stack[-1][1] : start]
            ):
                # `for i in 1 2; { ...; }`: the braces are the loop's body, and
                # no `done` follows.
                closer, start, owner, around, piped = stack.pop()
            if around is None:
                tail = (words[start : index - 1], owner)
                closed = ((tail[0], masked[start : index - 1]), piped)
                if repeated is not None and (owner or closer == "done"):
                    repeated.append(closed[0])
            else:
                command, twins, tail = around
            position = False
            if closer == ")" and masked[start - 2 : start - 1] == ["for"]:
                # `for ((...)) {`: the body may open with no separator.
                close()
                position = True
        elif twin in _SEPARATORS or not twin.strip(";&|"):
            # A `)` that closes nothing here ends a `case` pattern.
            empty = not command
            close()
            # A newline after a `|` arrives as `;` and keeps the pipe.
            piped_command = pipe = (twin.startswith("|") and twin != "||") or (
                pipe and empty
            )
            position = True
        elif not position:
            command.append(word)
            twins.append(twin)
        elif twin in _GROUP_CLOSERS:
            stack.append((_GROUP_CLOSERS[twin], index, name, None, pipe))
            name, pipe = None, False
        elif twin == "function":
            name = " ".join(words[index : index + 1])
            index += 1
        elif twin == "coproc":
            # Step over the NAME bash takes only before a compound command.
            index += masked[index + 1 : index + 2] in (["{"], ["("])
        elif twin not in _COMMAND_LEADERS:
            command.append(word)
            twins.append(twin)
            position = False
    close()


# What stands between two command names in a string `eval` or `trap` runs.
_NAME_BREAKS = re.compile(r"[\s;&|<>(){}'\"\\`$]+")


def _words_run(words: list[str]) -> list[str]:
    """Return `words`, with those inside the strings an `eval` or `trap` runs.

    `eval 'true; f'` calls f, and the string is one word here. It is split at
    every quote and separator, so a string nested in it is read as well.
    """

    if _STRING_RUNNERS.isdisjoint(words):
        return words
    return [*words, *_NAME_BREAKS.split(" ".join(words))]


def _called_functions(
    words: list[str], functions: dict[str | None, list[str]]
) -> list[str]:
    """Return the functions a simple command calls, by name or through `eval`."""

    names = _words_run(words) if words[:1] == ["eval"] else words[:1]
    return [name for name in names if name in functions]


def _reached_bodies(
    words: list[str], functions: dict[str | None, list[str]]
) -> Iterator[list[str]]:
    """Yield `words`, then the body of each function they call, however deep."""

    pending, seen = [words], set()
    while pending:
        body = pending.pop()
        yield body
        for word in _words_run(body):
            if word in functions and word not in seen:
                seen.add(word)
                pending.append(functions[word])


def _runs_guarded(words: list[str], functions: dict[str | None, list[str]]) -> bool:
    """Whether `words` run git, a gated allow row or a guarded command line.

    A function they call counts by its body, and so does one that body calls,
    however deep: `f() { g; }; g() { git diff HEAD; }; f >.env` runs git.
    """

    return any(
        _runs_git(body)
        or _gated_row(body, range(len(body))) is not None
        or any(_command_strings(word) for word in body)
        for body in _reached_bodies(words, functions)
    )


def _calls_with_a_variable(
    units: list[_Unit], functions: dict[str | None, list[str]]
) -> bool:
    """Whether `NAME=value f` calls a function that runs a guarded command.

    bash exports the variable to every command in the body while the call
    lasts: `f() { git diff HEAD; }; GIT_EXTERNAL_DIFF=prog f` runs prog, and
    so does `GIT_EXTERNAL_DIFF=prog eval 'true; f'`. A body that starts a
    shell counts too, as what that shell reads may be git, and so does a body
    with a command that runs what it reads (`source /dev/stdin`, `su`), or
    one that calls such a function.
    """

    called: list[str] = []
    for _body, command, _twins in units:
        words, _wrappers, assigned = _command_words(command)
        if assigned:
            called.extend(_called_functions(words, functions))
    return _runs_guarded(called, functions) or any(
        any(_is_program(word, _SHELLS) for word in body)
        # `.` and `source` are read in command position only: `find .`
        or any(
            _reads_commands_from_input(segment, [], True)
            for segment, _twins in _segments(body, body)
        )
        for body in _reached_bodies(called, functions)
    )


# The builtins and programs that run an operand of their own as a command
# line. The rest of `_STRING_PROGRAMS` run only the value of `-c`.
_RUNS_ITS_OPERAND = frozenset({"eval", "trap", "watch"})
# A command that is one expansion and nothing else: `$1`, `${cmd}`, `$@`.
_LONE_EXPANSION = re.compile(r"\$\{?(?:\w+|[@*])\}?")
# A substitution inside a quoted word, `$(...)` with one level of parentheses
# in it, or backticks. A deeper `$(` starts a match of its own.
_QUOTED_COMMAND = re.compile(r"\$\(((?:[^()]|\([^()]*\))*)|`([^`]*)`")


def _quoted_commands(word: str) -> list[list[str]]:
    """Return the words of each command line substituted inside `word`.

    `echo "$(eval "$1")"` runs the `eval`, and the whole substitution is one
    word here. One that cannot be lexed is read as running all of `word`.
    """

    found = []
    for modern, backtick in _QUOTED_COMMAND.findall(word):
        try:
            found.append(_lex(_newlines_to_separators(modern or backtick)))
        except ValueError:
            found.append(["eval", word])
    return found


def _before_an_expanded_string(
    segment: list[str], twins: list[str], piped: bool, given: set[str]
) -> list[str] | None:
    """Return the words before the expansion `segment` runs as a command line.

    `eval "$1"`, `bash -c "$cmd"`, a bare `$1` and `bash <<<"$1"` in a function
    each run text the call may have passed in. None when nothing here does:
    `echo "$1"` prints it, and `bash build.sh "$1"` hands it to a script. The
    whole segment comes back where no one word is the string. `given` holds the
    positional parameters that start with the text, so `$1 HEAD` runs it when
    it is the first operand. `"$@"` runs that word too and only passes on the
    others, as in `run grep 'git diff' docs`.
    """

    if _reads_commands_from_input(segment, twins, piped):
        return segment
    words, wrappers, _assigned = _command_words(segment)
    if wrappers:
        words = [
            word
            for word in words
            if not (word.startswith("-") or _WRAPPER_NUMBER.fullmatch(word))
        ]
    if words and _LONE_EXPANSION.fullmatch(words[0]):
        operand = words[0].strip("${}")
        if operand in given or (len(words) == 1 and operand != "@"):
            return segment
    for index, word in enumerate(segment):
        if "$" not in word and "`" not in word:
            continue
        before = segment[:index]
        if any(_is_program(name, _RUNS_ITS_OPERAND) for name in before):
            return before
        if _expansion_takes_a_string(segment[: index + 1]) or (
            any(_is_program(name, _STRING_PROGRAMS) for name in before)
            and any(
                option.startswith("--command")
                or ((cluster := _SHORT_CLUSTER.match(option)) and "c" in cluster[0])
                for option in segment[: index + 1]
            )
        ):
            return before
    return None


def _runs_text_it_is_given(
    segment: list[str], functions: dict[str | None, list[str]]
) -> list[list[str]]:
    """Return what leads each command that runs text this call passes in.

    `f() { eval "$1"; }; f 'git diff HEAD'` runs git, though neither the body
    nor a word of the call names it as a command (#818). Empty when `segment`
    calls no function, passes it no guarded command line, or calls one that
    does not run its text, however deep.
    """

    words = _command_words(segment)[0]
    called = _called_functions(words, functions)
    if not called:
        return []
    given = {
        str(number)
        for number, word in enumerate(words[1:], 1)
        if _command_strings(word)
    }
    if not given:
        return []
    if "1" in given:
        given |= set("@*")
    bodies = list(_reached_bodies(called, functions))
    if any("shift" in body for body in bodies):
        # A `shift` moves a later operand to the front, so any may be run.
        given = set("123456789@*")
    found = []
    # `bodies` grows while it is read, by what quoted substitutions run.
    for body in bodies:
        piped: set[int] = set()
        for inner, twins in _segments(body, body, piped):
            before = _before_an_expanded_string(inner, twins, id(inner) in piped, given)
            if before is not None:
                found.append(before)
            for word in inner:
                for command in _quoted_commands(word):
                    reached = list(_reached_bodies(command, functions))
                    bodies += [more for more in reached if more not in bodies]
    return found


def _only_declares(segment: list[str]) -> bool:
    """Whether `segment` is a `local`, `declare` or `typeset` without `-x`.

    `local cmd="$1"` is how a function names its argument, and it exports
    nothing that was not exported already.
    """

    words = _command_words(segment)[0]
    return words[0] in _ATTRIBUTE_DECLARERS and not any(
        word.startswith("-") and "x" in word for word in words[1:]
    )


def _trap_action(
    words: list[str], functions: dict[str | None, list[str]]
) -> tuple[list[list[str]], list[str]]:
    """Return the segments, and inner words, a `trap` runs before a later git.

    An action for EXIT alone runs after every command of the string, so it
    changes nothing for them and comes back empty, as anything but a `trap`
    does. One that calls a function that runs git is returned all the same:
    `f() { git diff -- x .env; }; trap 'cd; f' EXIT` leaves the checkout
    before that git. An action that cannot be read raises, which the caller
    refuses.
    """

    operands = words[1:]
    if operands[:1] == ["--"]:
        operands = operands[1:]
    if words[:1] != ["trap"]:
        return [], []
    called = _called_functions(["eval", *operands], functions)
    if not _runs_guarded(called, functions) and not set(operands[1:]) - {"EXIT", "0"}:
        return [], []
    action = ["eval", operands[0]]
    segments, inner_words = _eval_segments([(action, action)])
    return [segment for segment, _twins in segments], inner_words


def _action_changes_a_variable(
    segments: list[list[str]], inner_words: list[str]
) -> bool:
    """Whether a trap's action changes what a later git gets.

    `trap 'export GIT_EXTERNAL_DIFF=prog' DEBUG; git diff HEAD` runs the
    export before git.
    """

    return any(
        _exports_a_name(segment)
        or _turns_on_allexport(segment)
        or _drops_settings_env(segment)
        or _assigns_a_reaching_name(segment, inner_words) is not None
        for segment in segments
    )


def _late_or_fed(
    words: list[str], masked: list[str]
) -> tuple[bool, list[_Words], bool, bool, bool]:
    """Read what the per-segment checks cannot place in order or see as fed.

    The first value is whether a loop or a function body runs a guarded
    command. The second is each shell, with its twins, inside a group, `if`,
    loop, subshell or function that a pipe or redirection feeds. The third is
    whether a loop or a function body holds a shell reading its input. The
    fourth is whether a call gives such a function a variable. The fifth is
    whether a `cd` can run between two reads of a guarded command: one inside
    the same loop, or any at all once a function's body runs one.
    """

    functions: dict[str | None, list[str]] = {}
    repeated: list[_Words] = []
    fed: list[_Words] = []
    units: list[_Unit] = []
    _compound_parts(words, masked, (functions, units, []), 0, repeated, fed)
    late = any(_runs_guarded(body, functions) for body, _masked in repeated)
    looped = False
    for body in repeated:
        piped: set[int] = set()
        looped = looped or any(
            _reads_commands_from_input(segment, twins, id(segment) in piped)
            for segment, twins in _segments(*body, piped)
        )
    shells = [
        (segment, twins)
        for body in fed
        for segment, twins in _segments(*body)
        if _reads_commands_from_input(segment, twins, True)
    ]
    moves = any(
        _runs_guarded(body, functions)
        for name, body in functions.items()
        if name is not None
    ) or any(
        _runs_guarded(body, functions)
        and any(
            _changes_directory(segment)
            for reached in _reached_bodies(body, functions)
            for segment, _twins in _eval_segments(_segments(reached, reached))[0]
        )
        for body, _masked in repeated
    )
    given = _calls_with_a_variable(units, functions)
    return late, shells, looped, given, moves


def _compound_redirection(words: list[str], masked: list[str]) -> str | None:
    """Return why a redirection bash applies to a whole compound is refused.

    A redirection written after a group, a subshell, an `if`, a loop or a
    `case` applies to every command inside it, one written after a call
    applies to the function's body, and one written after an `eval` applies
    to the command line eval runs. None of them stands in the segment of the
    git command it reaches, so the per-segment checks never charged it to
    git: `{ git diff HEAD; } >.env`, `f() { git diff HEAD; }; f >.env` and
    `eval 'git log --stdin' <.env` wrote or read .env with no prompt in
    bypass and auto modes (the shared corpus rows `grouped-redirect-*`,
    `function-call-redirect-*` and `eval-redirect-*`). A bare `exec` with a
    redirection rewires the shell itself, so every later command reads or
    writes that file: `exec <.env; git log --stdin` prints a line of .env.
    Any writing redirection, and any `<` but `</dev/null`, is refused there
    when what it reaches runs git, a gated allow row or a command line that
    names one. `2>&1` and `</dev/null` pass.
    """

    functions: dict[str | None, list[str]] = {}
    units: list[_Unit] = []
    every: list[str] = []
    _compound_parts(words, masked, (functions, units, every), 0)
    for body, command, twins in units:
        writes = _writing_redirection(command)
        redirect = writes or _reading_redirection(command, twins, True)
        if redirect is None:
            continue
        runs, wrappers, _assigned = _command_words(command)
        if not runs and "exec" in wrappers and _runs_guarded(every, functions):
            return (
                f"Blocked: `exec {redirect}` with no command rewires this shell, "
                "so every later command of the string reads or writes that "
                "file: `exec <.env; git log --stdin` prints a line of .env "
                "past the Read deny rows. Only `exec </dev/null` and descriptor "
                "copies such as `exec 2>&1` pass. Put the file on no command, or "
                "run git in a call of its own."
            )
        if runs and (runs[0] in functions or runs[0] == "eval"):
            body = runs
        if body is not None and _runs_guarded(body, functions):
            return (
                f"Blocked: {redirect} is written after a group, a function call "
                "or an `eval`, and bash applies it to every command inside, git "
                "included: `{ git diff HEAD; } >.env`, `f() { git diff HEAD; }; "
                "f >.env` and `eval 'git log --stdin' <.env` write or read the "
                "file as `git diff HEAD >.env` does. Any writing redirection and "
                "any `<` but `</dev/null` is refused there. Put the redirection "
                "on no command that runs git, or read the output instead."
            )
    return None


def _is_outside_checkout(cwd: object) -> bool:
    """Whether the payload's `cwd` names a directory outside the checkout.

    A payload with no usable `cwd` says nothing, and the hook then judges from
    the directory it was started in, as before. A `cwd` that cannot be
    resolved counts as outside.
    """

    if not isinstance(cwd, str) or not cwd:
        return False
    try:
        return not Path(cwd).resolve().is_relative_to(_REPO)
    except (ValueError, OSError, RuntimeError):
        return True


def main() -> int:
    """Block the call when the command is a gated git with a refused argument."""

    global _SESSION_OUTSIDE

    try:
        payload = json.load(sys.stdin)
    except Exception:
        return 0

    if payload.get("tool_name") != "Bash":
        return 0

    command = (payload.get("tool_input") or {}).get("command") or ""
    if not isinstance(command, str):
        return 0

    _SESSION_OUTSIDE = _is_outside_checkout(payload.get("cwd"))
    if not hasattr(signal, "setitimer"):
        return _decide(command, 0, [0])
    signal.signal(signal.SIGALRM, _over_budget)
    signal.setitimer(signal.ITIMER_REAL, _BUDGET_SECONDS)
    try:
        return _decide(command, 0, [0])
    except _OverBudget:
        print(
            f"Blocked: this hook could not finish checking the command within "
            f"{_BUDGET_SECONDS} seconds, and Claude Code runs a command whose "
            "hook times out, so it is refused rather than left half-read. "
            "Split it into shorter commands.",
            file=sys.stderr,
        )
        return 2
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)


def _decide(command: str, depth: int, checks: list[int]) -> int:
    """Return 2 with the reason on stderr when `command` is refused, else 0.

    `depth` is how many command strings `command` sits inside, and `checks`
    counts the strings read so far in this call, shared by every level.
    """

    # As typed, with the here-document bodies the next step cuts out. What
    # each `echo` and `printf` prints is added to `documents` further down.
    typed = command
    documents: list[str] = []
    try:
        command = _drop_quote_dollars(
            _newlines_to_separators(
                _join_continuations(_strip_comments(command, documents))
            )
        )
        words = _lex(command)
        masked = _lex(_mask_quotes(command))
    except _Unreadable as unreadable:
        print(f"Blocked: {unreadable}", file=sys.stderr)
        return 2
    except ValueError:
        # Unbalanced quoting. What bash would run is not what this saw, and the
        # command is malformed for bash too, so refusing costs nothing.
        print(
            "Blocked: the command could not be parsed as a shell command "
            "(unbalanced quote). Rewrite it and try again.",
            file=sys.stderr,
        )
        return 2

    if len(words) != len(masked):
        # The masked copy split differently, so which words are separators
        # cannot be told. Refused rather than guessed at.
        print(
            "Blocked: the command's quoting could not be matched to its words. "
            "Rewrite it and try again.",
            file=sys.stderr,
        )
        return 2

    # An extglob pattern, `@(...)`, `+(...)`, `!(...)`, `?(...)` or `*(...)`,
    # is one word to a bash with `shopt -s extglob` on (Fedora's
    # bash-completion turns it on) and it matches files the way `*` does.
    # The lexer ends a segment at the `(`, so the command the pattern belongs
    # to can reach git with neither half read as git: beside a file named
    # `-Sgit diff --output=cosign.pub HEAD --`, `env -S@(git*)` makes env run
    # that git and truncate the file (reproduced under bash -O extglob; found
    # on atomic-image-builder#480). The operator has to touch the `(` in the
    # source: the lexer drops the space in `! (git diff HEAD)`, bash's negated
    # subshell, and hands back the same `!` and `(` words, so the test reads
    # the quote-masked command itself rather than the words (Codex on #299).
    # A quoted `'@'(x)` masks to `Q`, and `$(` is a substitution, not a pattern.
    masked_command = _mask_quotes(command)
    extglob = _EXTGLOB_START.search(masked_command)
    if extglob is not None:
        start, end = extglob.span(1)
        print(
            f"Blocked: `{command[start:end]}(` starts an extglob pattern. With "
            "`shopt -s extglob` on, bash reads it as one word and matches it "
            "against the working directory, and the `(` hides the rest of the "
            "command from this check - `env -S@(git*)` beside a file named "
            "`-Sgit diff --output=cosign.pub HEAD --` runs that git and writes "
            "over cosign.pub. Write the words out.",
            file=sys.stderr,
        )
        return 2

    # A quoted string handed to a shell (`bash -c '...'`, `script -qc '...'`)
    # is one word here, so it is read as a command of its own; see the header.
    for word in words:
        for text in _command_strings(word):
            checks[0] += 1
            if depth >= _MAX_STRING_DEPTH or checks[0] > _MAX_STRING_CHECKS:
                print(
                    "Blocked: this command nests or repeats more command strings "
                    "naming git, gh, python3 or ruff than this hook reads "
                    f"({_MAX_STRING_DEPTH} deep, {_MAX_STRING_CHECKS} in all). "
                    "Run the commands on their own.",
                    file=sys.stderr,
                )
                return 2
            inner = io.StringIO()
            with contextlib.redirect_stderr(inner):
                refused = _decide(text, depth + 1, checks)
            if refused:
                print(
                    f"Blocked: {text!r} is a command line handed to a shell as one "
                    "word (`bash -c`, `sh -c`, `su -c`, `script -c`, `flock -c`, ...), "
                    "and it is refused on its own. Bypass and auto modes prompt for "
                    "neither, so it is checked as though it stood alone:\n"
                    + inner.getvalue().rstrip("\n"),
                    file=sys.stderr,
                )
                return 2

    # The redirection is the shell's write, not git's, so it is refused on
    # every git segment: `git status >.claude/settings.json` is allow-listed
    # and truncates the file as surely as `git diff` would.
    exported = False
    # The same for a plain `local`, `declare` or `typeset` with a value, which a
    # function that runs its argument uses to name it (`_only_declares`).
    declared = False
    # A `GIT_CONFIG_*` name an earlier segment took out of the environment
    # (`unset`, `export -n`, `declare +x`). Ordered like `exported`: a removal
    # after the git command cannot reach it.
    stripped = False
    # A name in `_REACHING_NAMES` an earlier segment gave a value to, with no
    # export in sight (`HOME=planted;`, `read -r HOME`). Ordered the same way.
    reached: str | None = None
    # A `cd` earlier in the string moves where bash opens a relative `<`
    # target, so a later git's redirection cannot be resolved here. Only a
    # cd, pushd or popd sets it, and nothing clears it: a git segment between
    # the cd and the redirection does not move bash back.
    moved = False
    # Where the cds so far leave the shell, or None once one may have left the
    # checkout (`_directory_after`). Nothing brings it back.
    here: Path | None = (
        None
        if _SESSION_OUTSIDE
        else Path.cwd()
        if Path.cwd().is_relative_to(_REPO)
        else _REPO
    )
    cdpath = "CDPATH" in command or "CDPATH" in os.environ
    # Whether a command that may have made a link ran earlier in the string
    # (`_ran_another_command`): a `cd` after it cannot be followed on disk.
    changed = False
    # The system's copies of the wrappers, where they lead a command. bash
    # runs them and git never receives them, so the operand scan below does
    # not read them as paths outside the repository.
    stepped_over: list[str] = []
    # The segments a pipe feeds, and whether a `trap` saved a guarded string.
    piped: set[int] = set()
    trapped = False
    # Whether an assignment stands in front of a call or builtin that a trap's
    # action can fire inside of (`_TRAP_CARRIERS`).
    carried = False
    reads_input = False
    functions: dict[str | None, list[str]] = {}
    try:
        _compound_parts(words, masked, (functions, [], []), 0)
        segments, eval_words = _eval_segments(
            _segments(*_arithmetic_assignments(words, masked), piped), piped=piped
        )
    except (_Unreadable, ValueError) as unreadable:
        # A string eval runs that this cannot read the way bash does (an
        # unbalanced quote, too deep, a quoting it cannot match) is refused,
        # as the top level is.
        print(f"Blocked: {unreadable}", file=sys.stderr)
        return 2
    for segment, twins in segments:
        # Whether a command that may have made a link ran before this segment,
        # read ahead of the update below, which counts this segment too.
        ran_before = changed
        built = _brace_built_name(segment, twins)
        if built is not None:
            word, name = built
            print(
                f"Blocked: `{word}` is a brace group the shell expands before "
                f"it looks the command up, and one word it makes is `{name}`: "
                "`{git,} diff --no-index /dev/null .env` runs git and prints "
                ".env, and `{git,diff}` is `git diff`, two words where one was "
                "written. This hook reads a command name as bash reads it, and "
                "the words a brace adds are not modelled, so the word is "
                "refused wherever it stands (#650). Spell the name out: "
                "`git status` passes as written.",
                file=sys.stderr,
            )
            return 2
        wildcard = _wildcard_command(segment)
        if wildcard is not None:
            print(
                f"Blocked: `{wildcard}` is a command name made only of "
                "wildcards. bash expands it to the files it matches and runs "
                "the first one in sorted order by its name, so a working "
                "directory whose first entry is a file named git makes `* diff "
                "--no-index /dev/null .env` run git and print .env (#653). "
                "Spell the command name out.",
                file=sys.stderr,
            )
            return 2
        if _splits_a_string(segment) and _GUARDED_NAME.search(" ".join(segment)):
            print(
                "Blocked: `env -S` (--split-string) splits a quoted string into a "
                "command this hook never sees as words - the whole invocation is "
                "one word to any scan of the string - and the string here names "
                "git, gh, python3 or ruff. `env -S 'GIT_EXTERNAL_DIFF=prog git diff "
                "HEAD~1 HEAD'` is the assignment refused below, written where "
                "nothing can read it. Write the command out as a command.",
                file=sys.stderr,
            )
            return 2
        xargs_runs = _xargs_runs(segment)
        if xargs_runs is not None:
            print(
                f"Blocked: xargs adds the words it reads from standard input (or "
                f"from `-a FILE`) to `{xargs_runs}`, so the operands that command "
                "receives are not in this string and cannot be checked - `xargs "
                "git diff <list.txt` is `git diff /dev/null ./secrets.yaml` when "
                "list.txt says so. The allow rule matches `xargs <prefix>` as "
                "readily as `<prefix>`, so nothing else would prompt. Name the "
                "operands in the command itself instead. xargs in front of a "
                "command no allow rule covers (`xargs echo`) is not refused.",
                file=sys.stderr,
            )
            return 2
        spelled = _spelled_wrapper(segment)
        if spelled is not None:
            word, name = spelled
            print(
                f"Blocked: `{word}` ends in the name of the wrapper `{name}`. The "
                "permission matcher cuts a word at its last / or \\ and steps "
                "over it when what is left is a wrapper, so the allow rule matched "
                "only the words after it - while bash runs the file this word "
                "names, which is not the system's copy: `./shim/nohup git diff "
                "HEAD` is approved as `git diff HEAD` and runs ./shim/nohup. Use "
                f"the bare name `{name}` (or /usr/bin/{name}).",
                file=sys.stderr,
            )
            return 2
        stepped_over.extend(
            word for word in _command_words(segment)[1] if _is_system_wrapper(word)
        )
        # What the shell holds here also reaches a git inside a string this
        # segment has a shell run, which was checked above as if it stood alone.
        before = _before_a_run_string(segment)
        in_string = before is not None
        fed_shell = _reads_commands_from_input(segment, twins, id(segment) in piped)
        in_string = in_string or fed_shell
        reads_input = reads_input or fed_shell
        # A call can pass git to a function as text the function runs.
        runners = _runs_text_it_is_given(segment, functions)
        if runners:
            assigned = _command_words(segment)[2]
            if assigned or any(map(_gives_a_run_string_a_variable, runners)):
                print(_given_a_variable_refusal(), file=sys.stderr)
                return 2
            for runner in runners:
                dropped = _clears_settings_env(runner, True)
                if dropped is not None:
                    print(_cleared_refusal(dropped), file=sys.stderr)
                    return 2
        # What an `echo` or `printf` prints may be what a shell reads. A word
        # that is all of it was checked above as a command string.
        printed = _printed_text(segment)
        if printed is not None and printed not in segment:
            documents.append(printed)
        fed_guarded = fed_shell and any(map(_names_guarded, documents))
        # The words that set up the shell: all of them for one reading its input.
        if fed_guarded or (fed_shell and _names_guarded(typed)):
            before = segment
        if before is not None and _gives_a_run_string_a_variable(before):
            print(_given_a_variable_refusal(), file=sys.stderr)
            return 2
        if (exported and runners) or (
            (exported or declared)
            and (_runs_git(segment) or _gated_prefix(segment) or in_string)
        ):
            print(
                "Blocked: an exported name earlier in this string (`export "
                "NAME=value`, `declare -x`, `typeset -x`, `readonly`, a bare "
                "`export NAME` a later command assigns to, or anything after "
                "`set -a` or `shopt -so allexport`) is "
                "in the environment of this command, which is the reach of a "
                "leading `NAME=value` written after the command name instead of "
                "before it: `export GIT_EXTERNAL_DIFF=prog; git diff HEAD~1 HEAD` "
                "runs prog once per changed path while the git invocation carries "
                "no assignment at all. The allow rule matches this command on its "
                "prefix, so nothing else would prompt. Run it without the export. "
                "An export written after the command it cannot reach, and one in "
                "a string that runs none of these commands, are not refused.",
                file=sys.stderr,
            )
            return 2
        # Armed *after* this segment has been judged, so the rule stays
        # ordered: an export reaches what bash runs after it and nothing
        # earlier, and `git diff HEAD; export FOO=1` is left alone. Decided in
        # #256, matching zfs-kinoite-complex#230 and aurora-zfs-simple#223:
        # the shell does not outlive a Bash call, so an export can only reach
        # a later command of the same string, and refusing the earlier one
        # would refuse a command the export cannot touch.
        if stripped and (_runs_git(segment) or in_string or runners):
            print(
                "Blocked: an earlier command in this string (`unset`, `export -n` "
                "or `declare +x` naming a GIT_CONFIG_* variable) takes the "
                "safe.bareRepository=explicit setting of .claude/settings.json "
                "out of git's environment. That setting stops git from using a "
                "bare repository folder a branch commits, whose config can name "
                "a program for git to run while it renders a diff: `unset "
                "GIT_CONFIG_COUNT; git log -p` inside such a folder runs it. Run "
                "git without clearing the variable (#705).",
                file=sys.stderr,
            )
            return 2
        if reached is not None and (
            _runs_git(segment) or _gated_prefix(segment) or in_string or runners
        ):
            print(
                f"Blocked: an earlier command in this string gives `{reached}` "
                "a new value, and the name is already exported, so bash hands "
                "that value to this command with no export in sight. A "
                "stand-alone `NAME=value`, the builtins that assign "
                "(`read`, `mapfile`, `readarray`, `printf -v`, `getopts`, "
                "`let`, `for`, `select`), a `declare`, `typeset` or `local` "
                "with a value, and an arithmetic `(( NAME = 1 ))` "
                "or `$(( NAME = 1 ))` all do this. `GIT_CONFIG_COUNT=0; git "
                "log -p` undoes the safe.bareRepository=explicit setting of "
                ".claude/settings.json, `HOME=planted; git diff HEAD~1 HEAD` "
                "loads a .gitconfig a branch committed, and `PATH=planted; git "
                "log -1` runs a planted git: each ran a planted program (#713). "
                "Run the command without changing the variable.",
                file=sys.stderr,
            )
            return 2
        if here is None and (
            _runs_git(segment)
            or _gated_prefix(segment)
            or any(_command_strings(word) for word in segment)
            or fed_guarded
        ):
            if _SESSION_OUTSIDE:
                print(_session_outside_refusal(), file=sys.stderr)
                return 2
            print(
                "Blocked: a `cd`, `pushd` or `popd` earlier in this string may "
                "leave the checkout, and every path this hook checks is "
                "resolved inside it. `cd /tmp && git diff -- x .env` names two "
                "files that look like the repository's, while git, run outside "
                "any repository, falls back to --no-index and prints /tmp/.env. "
                "A cd into a directory of the checkout named literally, with no "
                "`..` (`cd tests && git log -1`), passes; otherwise run the "
                "command from the checkout, in a call of its own.",
                file=sys.stderr,
            )
            return 2
        if reached is None:
            reached = _assigns_a_reaching_name(segment, words + eval_words)
        if _drops_settings_env(segment):
            stripped = True
        if _exports_a_name(segment):
            if _only_declares(segment):
                declared = True
            else:
                exported = True
        if _turns_on_allexport(segment):
            exported = True
        if _changes_directory(segment):
            moved = True
            here = _directory_after(segment, here, cdpath, changed)
        elif _ran_another_command(segment):
            changed = True
        words_run, _wrappers, assigned = _command_words(segment)
        if assigned and words_run:
            carried = (
                carried or words_run[0] in _TRAP_CARRIERS or words_run[0] in functions
            )
        if words_run[:1] == ["trap"] and _runs_guarded(words_run, functions):
            trapped = True
        try:
            action, inner_words = _trap_action(words_run, functions)
            exported = exported or _action_changes_a_variable(action, inner_words)
        except (_Unreadable, ValueError) as unreadable:
            print(f"Blocked: {unreadable}", file=sys.stderr)
            return 2
        for step in filter(_changes_directory, action):
            here = _directory_after(step, here, cdpath, changed)
        cleared = _clears_settings_env(segment, fed_shell)
        if cleared is not None:
            print(_cleared_refusal(cleared), file=sys.stderr)
            return 2
        if not _runs_git(segment):
            # `env -C /tmp sh -c 'git diff -- x .env'` runs no git word here.
            chdir = _env_changes_directory(segment)
            if chdir is not None:
                print(_chdir_refusal(chdir), file=sys.stderr)
                return 2
            chdir = _unshare_changes_directory(segment)
            if chdir is not None:
                print(_chdir_refusal(chdir, "unshare"), file=sys.stderr)
                return 2
            moved_by = _wrapper_moves_git(segment)
            if moved_by is not None:
                print(_wrapper_refusal(*moved_by), file=sys.stderr)
                return 2
            prefix = _gated_prefix(segment)
            if prefix and (
                any(word.startswith(_PROCESS_SUBSTITUTION) for word in segment)
                or any("$" in word or "`" in word for word in segment)
            ):
                print(
                    f"Blocked: a substitution - $(...), a backtick, <(...) or >(...) - "
                    f"in `{' '.join(prefix)}` runs the command inside it as part of a "
                    "string the allow rule approved on its prefix alone, and that "
                    "inner command is held to no rule: `gh pr list >(cat >out)` and "
                    "`python3 scripts/run_tests.py $(printf x >out)` truncate the "
                    "file while the command prints as usual. Write the inner command "
                    "as a command of its own, and the arguments of these commands "
                    "out literally, as for git diff.",
                    file=sys.stderr,
                )
                return 2
            redirection = _writing_redirection(segment) if prefix else None
            if redirection is not None:
                print(
                    f"Blocked: {redirection} makes the shell open a file for writing "
                    f"before `{' '.join(prefix or ())}` runs, which truncates it "
                    "whatever the command then prints. The allow rule for that "
                    "command matches its prefix and the redirection is the rest of "
                    "the string, so nothing else would prompt - it is the same write "
                    "this hook refuses for `git diff HEAD >out`. These commands print "
                    "to stdout; read that instead, or pipe it. 2>&1, >&2, an input "
                    "redirection, and a redirection on a command no allow rule "
                    "covers are not refused.",
                    file=sys.stderr,
                )
                return 2
            if prefix and _command_words(segment)[2]:
                print(
                    f"Blocked: an assignment before `{' '.join(prefix)}` is an "
                    "environment the command runs under, and for these commands "
                    "that changes what runs or where it goes - PYTEST_ADDOPTS= adds "
                    "options the wrapper never sees, PYTHONPATH= puts a module of "
                    "its own ahead of the wrapper's imports, GH_HOST= sends the "
                    "token elsewhere, RUFF_OUTPUT_FILE= makes ruff write its "
                    "report to a path. Run the command without the assignment.",
                    file=sys.stderr,
                )
                return 2
            if prefix and prefix[0] == "ruff":
                flag = next(
                    (
                        word
                        for word in _command_words(segment)[0]
                        if _RUFF_OUTPUT_FLAG.match(word)
                    ),
                    None,
                )
                if flag is not None:
                    print(
                        f"Blocked: `{flag}` is ruff's --output-file, which writes "
                        "the report to a path of the caller's choosing - the same "
                        "write a redirection makes. Read ruff's output on stdout.",
                        file=sys.stderr,
                    )
                    return 2
            reading = (
                _gh_filter_reads_env(segment, twins)
                if prefix and prefix[0] == "gh"
                else None
            )
            if reading is not None:
                print(
                    f"Blocked: `{reading}` is a gh --jq filter that can read "
                    "the environment. gh evaluates --jq (-q) with gojq, whose "
                    "`env` builtin is every variable this shell holds - "
                    "GH_TOKEN, GITHUB_TOKEN, ANTHROPIC_API_KEY and whatever "
                    "else is exported - so `gh pr view 1 --json number --jq "
                    "env` prints them under an allow row that is there to read "
                    "pull requests, issues and runs. A filter word `env` is "
                    "refused wherever it stands, a quoted string included, and "
                    "so is a filter bash rewrites before gh sees it (a brace or "
                    "a glob: `{e,}nv` reaches gh as env). Name the fields you "
                    "want instead: --jq .title, --jq '.jobs[].conclusion'.",
                    file=sys.stderr,
                )
                return 2
            continue
        if ran_before and _git_option_changes_directory(_command_words(segment)[0]):
            print(
                "Blocked: `git -C DIR` starts git in another folder, and a command "
                "earlier in this string may have made or moved the link DIR "
                "names: `ln -s / t; git -C t diff -- x .env` starts git outside "
                "any repository, where it falls back to --no-index and prints "
                "/.env. Every path this hook checks is resolved inside the "
                "checkout. Run git from the checkout without -C, or in a call of "
                "its own.",
                file=sys.stderr,
            )
            return 2
        redirection = _writing_redirection(segment)
        if redirection is not None:
            print(
                f"Blocked: {redirection} makes the shell open a file for writing "
                "before git runs, which truncates it whatever git then prints - "
                "the same write --output makes, in the shell's own spelling, and "
                "one bash accepts before the command name as readily as after it. "
                "`git diff`, `git log` and `git show` print to stdout; read that "
                "instead. 2>&1, >&2, an input redirection from a file inside "
                "the repository, and a redirection on another command of the "
                "same string are not refused.",
                file=sys.stderr,
            )
            return 2
        fed = _reading_redirection(segment, twins, moved)
        if fed is not None and _allowed_git_prefix(_command_words(segment)[0]):
            print(
                f"Blocked: {fed} hands git a file on standard input. Under "
                "--stdin, git log, git show and git diff read revisions from it "
                "and quote the first line that is not one in their error "
                "(`fatal: bad revision 'TOKEN=abc'`), so `git log --stdin <.env` "
                "prints a line of a file the Read deny rows withhold. The target "
                "of a < on git must be inside the repository, must not be "
                "secrets.yaml, .env, .env.*, config/**, cosign.key, *.pem, *.p12, "
                "id_rsa or id_ed25519, and must be spelled out. Put the revisions "
                "in a file inside the repository or name them on the command "
                "line. </dev/null, here-strings and <&N are not refused; after a "
                "cd earlier in the command only </dev/null is.",
                file=sys.stderr,
            )
            return 2
        git_prefix = _allowed_git_prefix(_command_words(segment)[0])
        if (
            git_prefix is not None
            and git_prefix[0] not in _GATED_SUBCOMMANDS
            and _has_substitution(segment)
        ):
            print(
                f"Blocked: a substitution - $(...), a backtick, <(...) or >(...) - "
                f"in `git {' '.join(git_prefix)}` runs the command inside it as part of a "
                "string the allow rule approved on its prefix alone, and that "
                "inner command is held to no rule: `git status $(printf x >out)` "
                "truncates the file while git prints as usual, and a backtick "
                "spells the same thing. A `$(...)` is not one of the separators "
                "the permission "
                "matcher splits a string at, so the inner command is never matched "
                "against a rule of its own. This is the refusal `git diff`, "
                "`git log` and `git show` already make for every expansion; it "
                "reaches the other allow-listed subcommands because the rule that "
                "approved them is the same shape. Run the inner command on its own "
                "and write the result out, as for git diff.",
                file=sys.stderr,
            )
            return 2
        if _command_words(segment)[2]:
            print(
                "Blocked: an assignment before git is an environment git runs "
                "under, and git reads the names of programs to run out of it: "
                "GIT_EXTERNAL_DIFF=prog makes `git diff` run prog once per "
                "changed path, GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=diff.external "
                "sets the same program through the config, and LD_PRELOAD=lib.so "
                "loads a library into git itself. The allow rule matches the "
                "command on its prefix and the assignment is part of the string "
                "it matches, so nothing else would prompt. Run git without the "
                "assignment.",
                file=sys.stderr,
            )
            return 2
        override = _names_another_repository(_command_words(segment)[0])
        if override is not None:
            print(
                f"Blocked: `git {override}` gets past the safe.bareRepository="
                "explicit setting in .claude/settings.json. That setting stops "
                "git from using a bare repository folder a branch commits, whose "
                "config can name a program for git to run while it renders a "
                "diff. --git-dir, --work-tree and --bare name a repository or "
                "work tree outright, which the setting allows by design, and "
                "-c / --config-env safe.* overrides the setting for one "
                "command: `git --git-dir=evil log -p` runs the planted "
                "program. Any other -c / --config-env key can name a program "
                "itself: `git -c diff.external=/tmp/evil diff` and `git -c "
                "core.fsmonitor=/tmp/evil status` run /tmp/evil, so every one "
                "is refused. --shallow-file makes git read a file of its choosing "
                "and print the first line it cannot parse: `git --shallow-file "
                ".env log -1` prints a line of .env (#713). Run git from the "
                "checkout without the option (#699).",
                file=sys.stderr,
            )
            return 2
        chdir = _env_changes_directory(segment)
        if chdir is not None:
            print(_chdir_refusal(chdir), file=sys.stderr)
            return 2
        chdir = _unshare_changes_directory(segment)
        if chdir is not None:
            print(_chdir_refusal(chdir, "unshare"), file=sys.stderr)
            return 2
        moved_by = _wrapper_moves_git(segment)
        if moved_by is not None:
            print(_wrapper_refusal(*moved_by), file=sys.stderr)
            return 2
        start_point = _checkout_moves_the_tree(_command_words(segment)[0])
        if start_point is not None:
            print(
                f"Blocked: `{start_point}` after `git checkout -b NAME` is a "
                "start point or an option, and a start point makes git write "
                "that commit's files over the working tree - .claude/settings.json, "
                ".claude/hooks/ and scripts/run_tests.py included, which the Edit "
                "deny rules protect only from the Edit tool. `git checkout -b x "
                "00ff1e2` restores the allow list of that commit and deletes this "
                "hook. The allow rule matches the command on its prefix, so "
                "nothing else would prompt. Create the branch at HEAD with "
                "`git checkout -b NAME` alone; switching to another commit needs "
                "a command the user approves.",
                file=sys.stderr,
            )
            return 2
        pathspec_file = _reads_a_pathspec_file(_command_words(segment)[0])
        if pathspec_file is not None:
            print(
                f"Blocked: `{pathspec_file}` makes `git add` read its pathspecs "
                "out of a file, which can be any file on disk, and git prints the "
                "first line that matches nothing in its error - `git add "
                "--pathspec-from-file=secrets.yaml` shows a line of a file the "
                "Read deny rules withhold. Name the paths in the command instead.",
                file=sys.stderr,
            )
            return 2
        withheld = _stages_a_withheld_file(_command_words(segment)[0])
        if withheld is not None:
            print(
                f"Blocked: `{withheld}` would make `git add` put a file the Read "
                "deny rules withhold into the index - --force stages what "
                ".gitignore leaves out - and from there `git diff --cached` and "
                "`git show :PATH` print it whole: `git add -f secrets.yaml` then "
                "`git diff --cached` shows every line of secrets.yaml. The allow "
                "rule matches the command on its prefix, so nothing else would "
                "prompt. Stage the files you changed by name, without --force.",
                file=sys.stderr,
            )
            return 2

    try:
        late, fed_shells, looped_shell, given, moves = _late_or_fed(words, masked)
    except (_Unreadable, ValueError) as unreadable:
        print(f"Blocked: {unreadable}", file=sys.stderr)
        return 2
    for segment, _twins in fed_shells:
        if _names_guarded(typed) and _gives_a_run_string_a_variable(segment):
            print(_given_a_variable_refusal(), file=sys.stderr)
            return 2
        dropped = _clears_settings_env(segment, True)
        if dropped is not None:
            print(_cleared_refusal(dropped), file=sys.stderr)
            return 2
    changes = exported or declared or stripped or given or reached is not None
    if fed_shells and changes:
        print(
            "Blocked: a pipe or redirection feeds a shell inside a group, `if`, "
            "loop, subshell or function, and this string also exports, unsets or "
            "reassigns a variable that reaches what the shell runs. Run the two "
            "in separate calls.",
            file=sys.stderr,
        )
        return 2
    if late and changes:
        print(
            "Blocked: a function or loop body runs git, gh, python3 or ruff, and "
            "this string also exports, unsets or reassigns a variable that "
            "reaches it: `f() { git diff; }; export GIT_EXTERNAL_DIFF=prog; f` "
            "runs prog, and so does `GIT_EXTERNAL_DIFF=prog f`. Run the two in "
            "separate calls.",
            file=sys.stderr,
        )
        return 2
    # A change written later in a loop or function reaches the shell on the
    # next pass or call, and the here-document it reads is checked below
    # without that change.
    if looped_shell and changes and any(map(_names_guarded, documents)):
        print(
            "Blocked: a shell in a loop or function body reads its input, a "
            "here-document names git, gh, python3 or ruff, and this string also "
            "exports, unsets or reassigns a variable that reaches it. Run the "
            "two in separate calls.",
            file=sys.stderr,
        )
        return 2
    # A shell that reads its input may be reading any here-document here
    # (`bash <<EOF`, `cat <<EOF | bash`) or anything an `echo` or `printf`
    # prints, so each is checked as a command.
    for text in documents if reads_input or fed_shells else []:
        if not _names_guarded(text):
            continue
        checks[0] += 1
        if depth >= _MAX_STRING_DEPTH or checks[0] > _MAX_STRING_CHECKS:
            print(
                "Blocked: this command nests or repeats more here-documents and "
                "command strings than this hook reads. Run them on their own.",
                file=sys.stderr,
            )
            return 2
        if _decide(text, depth + 1, checks):
            print(
                "Blocked: that refusal is for text a here-document, `echo` or "
                "`printf` holds, which a shell in this command reads and runs.",
                file=sys.stderr,
            )
            return 2
    # A body or a trap written before a `cd` can run after it, outside the
    # checkout, where the main loop above has read it as inside.
    if (moves or trapped) and here is None:
        print(
            "Blocked: a function, loop or `trap` runs git, gh, python3 or ruff "
            "later than it is written, and a `cd`, `pushd` or `popd` in this "
            "string may leave the checkout first: `trap 'git diff -- x .env' "
            "EXIT; cd /tmp` prints /tmp/.env. Run the two in separate calls.",
            file=sys.stderr,
        )
        return 2
    # A trap body runs later, with whatever the shell holds by then, so a
    # change made after the `trap` reaches it too.
    if trapped and (changes or carried):
        print(
            "Blocked: a `trap` saves a command that runs git, gh, python3 or ruff "
            "later, and this string also exports, unsets or reassigns a variable "
            "that reaches it: `trap 'git diff' EXIT; export "
            "GIT_EXTERNAL_DIFF=prog` runs prog when the shell exits, and so does "
            "`GIT_EXTERNAL_DIFF=prog exit`. Run the two in separate calls.",
            file=sys.stderr,
        )
        return 2
    # `_late_or_fed` has read the same words, so this cannot raise.
    compound = _compound_redirection(words, masked)
    if compound is not None:
        print(compound, file=sys.stderr)
        return 2

    if not _runs_gated_git(words):
        return 0

    for index, word in enumerate(words):
        if word in stepped_over:
            stepped_over.remove(word)
            continue
        # `</dev/null` is the shell's, not an operand: git never sees the word,
        # and the file has nothing to print back. Every other `<` target is
        # judged by `_reading_redirection` above and still passes through here.
        if word == "/dev/null" and index and masked[index - 1] == "<":
            continue
        globbed = _glob_names(word)
        if globbed:
            print(
                f"Blocked: {word!r} is a wildcard the shell matches against "
                "the files on disk before anything runs, and it can match "
                f"{' or '.join(sorted(globbed))}, so it is read as that command: "
                "`/usr/bin/g?t diff --no-index /dev/null .env` runs "
                "/usr/bin/git and prints .env (#650), and so does `g?t diff "
                "...` once a file named git is in the working directory "
                "(#653). Spell the name out.",
                file=sys.stderr,
            )
            return 2
        if (
            any(char in word for char in _UNEXPANDED)
            or _brace_would_expand(word)
            or word.startswith(_PROCESS_SUBSTITUTION)
        ):
            print(
                f"Blocked: {word!r} is expanded by the shell, so the argument "
                "git receives is not the one written here. Spell the arguments "
                "of git diff, git log and git show out literally. A brace is "
                "refused when a comma or a .. follows it before a }; a range "
                "between two reflog entries such as HEAD@{2}..HEAD@{1} is "
                "refused with it, so write HEAD~2..HEAD~1 instead.",
                file=sys.stderr,
            )
            return 2

        reason = _refusal(word)
        if reason is not None:
            print(
                f"Blocked: {reason}. `git diff`, `git log` and `git show` run "
                "without a permission prompt, so their file-reading and "
                "file-writing options are refused here - see "
                "docs/SECURITY-AI.md. Read the file with the Read tool, which "
                "the deny list governs.",
                file=sys.stderr,
            )
            return 2

    return 0


if __name__ == "__main__":
    sys.exit(main())
