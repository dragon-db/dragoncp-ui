# Check that the pages are still true

Read this before each release, or when a page looks wrong. The tests catch a dead name or
link. They cannot catch a sentence that stopped being true, and agents act on it.

1. `venv/bin/python scripts/doc_pages.py` lists the pages whose Python or screen code changed
   on this branch. Check those. It does not see `deploy.sh`, the service files or the package
   lists: if one of those changed, check the pages in `docs/operations/` too.
2. Give them to an AI from another company than the one that wrote the change, in a fresh
   session, at a high effort level. One reviewer for about ten pages. Use the text below.
3. **Check every finding in the code yourself before you change a page.** Reviewers are
   wrong too: on 2026-12-28 two of seven "lost" facts were on a page all along.
4. Correct what is confirmed, in the same release. A fault in the app itself goes on
   the task board, not into this work.
5. Run `venv/bin/python scripts/check.py`. Write in the release on the board how many claims
   were checked and what was wrong.

## What to give the reviewer

> Read only: change nothing, never `import app`, open no env, database or secret file,
> connect to nothing. Read `docs/STANDARD.md`, `docs/architecture/purpose.md` and these
> pages: (list). For each page take every numbered rule, every number and setting, and every
> sentence with never, always, only or every, and look it up in the code. List what is
> false, half true, or contradicted by another page: the exact words, the file and function
> that prove it, and the corrected sentence. Then look at what changed in the code since
> `main`: which new rule, decision or trap is on no page? Say how many claims you checked
> per page, and write "not settled" instead of guessing. Do not look for security
> weaknesses. Then read the pages once more as a stranger: which sentence helps to find or
> recognise this installation? Findings only.
