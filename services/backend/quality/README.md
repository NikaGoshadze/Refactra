# AI quality test

Runs nine typical tasks through Refactra's real steps with the real model and grades the results,
so that a change to a prompt, a limit or a check can be compared with what was there before.

It uses the worker's own functions: snapshot, analysis, plan, approval, change, tests in the
sandbox, one repair and the prepared commit. Only GitHub is replaced, by local copies of the
sources. **It never publishes**: it has no GitHub access and stops at the prepared commit. It is a
developer tool and is not part of the production image (see `.dockerignore`).

## Use

Needs PostgreSQL, Docker with `refactra-validation:local`, and a local clone of AI-Hub, which is
only read (`--ai-hub`, default `D:/Desktop/AI-Hub`). Run from `services/backend`. The database is
created when it is missing. Its name must contain `quality`, because a worker on the same database
would take over the runs.

```powershell
$db = "postgresql+psycopg://refactra:refactra_local@127.0.0.1:5439/refactra_quality"

# Free: prepared answers, good and bad ones. Fails if a grader judges one of them wrongly.
.venv/Scripts/python.exe -m quality run --database $db --dry-run

# Paid: needs REFACTRA_OPENAI_API_KEY in the environment. About 3 cents per task.
.venv/Scripts/python.exe -m quality run --database $db --rounds 3 --max-usd 0.80 --output ../../.runtime/quality/new

.venv/Scripts/python.exe -m quality compare ../../.runtime/quality/old ../../.runtime/quality/new
```

`--tasks summary limit` runs only those, `--parallel` takes 1 to 3. No new task starts once the
runs have cost `--max-usd`; those already going finish, so the total can end a few cents higher.
The monthly budgets (`REFACTRA_USER_MONTHLY_USD`, `REFACTRA_MONTHLY_USD`) count per database and
apply here too: 3 dollars a month by default.

Each run is saved as JSON with the plan, diff, checks, pull request text, log and grades.
`summary.md` has one line per task. One run says little, since the model answers differently each
time. Use three rounds or more before trusting a difference.

For a baseline, copy this folder into a checkout of the older commit, and give that checkout its
own database if the two have different migrations.

## Tasks

`tasks.toml` holds the requests. `hidden/<task>.py` holds tests the model never sees. They check
behaviour and accept any name or structure the request leaves open.

| Task | Hidden tests prove |
|---|---|
| `summary` | The chat prints exactly the old text, started as a package and as a script, and the helper lists those lines. |
| `limit` | Both searches ask for the configured number, 3 when unset. Invalid values stop the start and name the setting. The example file keeps its entries. |
| `vague` | None. A question or any real change is fine; a change to comments only is not. |
| `tests-only` | The new tests pass, fail for three broken versions of `book_search.py`, and that file is unchanged. |
| `rename` | The old name is gone, a new function does the same, and the command line and page are unchanged. |
| `type-hints` | Every function has a fitting return type, and the code is otherwise the same. |
| `browser-errors` | Blank search, failure and no results show three different messages, without the raw error. The command line is unchanged. |
| `click-helper` | A new function splits the argument, the parser uses it, and commands parse as before. |
| `large` | In a project of 260 files, a new function builds the edges for both callers, and sorting works as before. |

## What it cannot tell

Whether a plan reads well, whether names are good, or whether a question the model asks is a
sensible one: it only counts as "not ready". Each run approves the first plan unread. The grade
`tests_notice` changes a single message, and a good test may leave that one out on purpose.
GitHub access, publishing and the website are not covered.
