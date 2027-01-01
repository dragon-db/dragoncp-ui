# Documentation standard

Every coding agent that works on this repository follows this page, whichever
company made it. The readers are AI agents, so each line must earn its place in
a context window.

**Before changing code,** read [`architecture/purpose.md`](architecture/purpose.md),
this page, and the page for your area from [`README.md`](README.md). Check the task
on the private task board (`AGENTS.local.md` says how; [`AGENTS.md`](../AGENTS.md)
what to do without it). If your idea is under Dropped, say so and explain what is
different now. Update the page in the same change.

## What to write

Write what changes how an agent would build, debug or check something:

- the rule, its exceptions, and what the admin sees if it is broken
- the decision, why, who made it and when
- what was tried or proposed and dropped, and why
- the trap that has already caught someone
- the shortest description that connects code spread over several files

Leave out what one clearly named function already shows, unless it is a safety
rule or an exception.

## Where things go

| Material | Place |
|---|---|
| What the app is for, the two servers, rules for the whole app, word list | `docs/architecture/purpose.md` |
| One part of the app | `docs/areas/<area>.md` |
| Lists of endpoints, tables, live events and records | `docs/generated/`, written by `scripts/build_docs.py` |
| Running it: deploy, roll back, accounts, public address | `docs/operations/` |
| What one file or function does | Its docstring |
| Plans, status, open bugs, test evidence | The private task board, not the repository |
| Facts about this machine, its providers and its addresses | `AGENTS.local.md`, which git ignores |
| What shipped | `CHANGELOG.md`, a few lines per version |

`docs/areas/` is the source of truth for how a part works. `planning/`, where it
exists, holds old notes. Do not build from it.

No plan files, no "how it was built" stories, no descriptions of screens, no
install guides. When a plan ships, its reasons move to the area page.

The generated lists are for searching. They do not show everything a request
needs or who may call it: read the handler before you rely on an entry.

## The area page

These headings, in this order. Decisions and Traps may be left out when there
are none.

| Heading | What goes in it |
|---|---|
| `## What it is for` | 2 to 4 sentences, in the admin's terms, and where the area ends |
| `## How it flows` | The path from trigger to result, naming who owns each step, lock and record |
| `## Rules that must hold` | Numbered. Each with its exceptions and the test that pins it, or "no direct test". For a protection against strangers, leave the missing test out and record it on the board |
| `## Decisions` | Table: Decided, Why, Dropped |
| `## Traps` | What goes wrong, and what to do instead |
| `## Where to start` | Table: To change, Read (full path, then function names) |
| `## Proof` | The test files |

- Aim for 600 to 1,200 words. Up to 1,800 when splitting would hide how two
  things work together. Never drop an exception to save words.
- A rule can be true or false. "Handle errors well" is not a rule. "An empty
  library folder stops a restore" is.
- "Never", "always" and "every" are claims. Look for the exception in the code
  before writing one.
- Date a decision and name its source: `(operator, 2026-12-23)`. If nobody knows
  the reason, write "reason not recorded". Never invent one.
- Mark a rule the code does not yet follow as **Known gap**, with its task number (`DCP-78`).
- Say when something is tested but has not been seen in real use.
- Name files by full path, and functions by name. No line numbers.
- Name the setting a number comes from.

## When you change code

| You did this | Do this in the same change |
|---|---|
| Changed or reversed a decision | Edit its row. The old choice moves to Dropped, with the reason |
| Want to break a rule | Ask the operator first |
| Got caught by something surprising | Add a trap |
| Moved or renamed something a page names | Fix the page |
| Changed an endpoint, a table, a live event or a record | Run `venv/bin/python scripts/build_docs.py` |
| Found a comment that is wrong | Fix it. A wrong comment is a bug |
| Added a code file | Give it a page in "Which page owns a file" in `docs/README.md` |
| None of these | No documentation change is needed |

**When a page and the code disagree,** do not quietly follow either. A rule or
decision from the operator stands, and the code has a bug: record it on the board,
or tell the operator when you have no board. A
description of how the code works is only a description: correct it.

**Before deleting a document,** list its decisions, dropped ideas, traps and
procedures, and where each one went. Check the new page against the code.

## Comments in code

- A file's docstring says what it is responsible for and what it must never do.
  A package's docstring names its area page.
- A comment explains why, not what.
- A broad `except` that stays silent says why in a comment on it or inside it. A test
  fails without one.
- No history ("used to", "since 2.4.2") unless it stops someone from putting the
  old way back.

## Never write

The repository is public. The list of what never goes in it, with the stand-ins to use,
is at the end of [`AGENTS.md`](../AGENTS.md). It covers pages, comments, tests and commit
messages. Leave out what helps a stranger find or recognise this installation: who we
rent from, what else runs here, how large the library is, what has not been checked yet.

## The check

`venv/bin/python -m pytest tests/test_docs.py` fails when an area page misses a
heading, is over 1,800 words, names a file, function or test that does not exist,
or is not on the map in `docs/README.md`. It also fails when a name listed after a
file is not in that file, a link leads nowhere, a scheduled job is missing from the
runtime page, or a generated list is out of date.

It also fails when a code file has no page in `docs/README.md`, or a service folder does
not name its page.

It reads everything a push could publish: the files git tracks, what is staged, and
the lines, file names and messages of commits that are not on GitHub yet. It fails
on a home folder, on an address that is not on its short list of examples and, on
the operator's machine, on a private name from `.private-words`. It shows the place
and not the text. It cannot see a real title, a weakness or a telling detail, so
read your own text as a stranger would.

It cannot tell whether a page is true. Only reading the code can, so before each release
another AI [checks the pages](operations/check-docs.md) whose code changed.

Run `venv/bin/python scripts/check.py` before you call a change finished. It runs
this check, every other test, the types and the linters in about a minute. At the end it
names the pages whose code changed without them. That is a question, not an error: most
changes need no new text.
