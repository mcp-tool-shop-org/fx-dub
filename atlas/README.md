# fx-dub: how it works

Mapped at 2026-12-08 from commit 80db4bd by Atlas 1.28.0.

## What this is

10 parts, mostly Python (24 files), CSS (2), TypeScript (2), Astro (1), JavaScript (1) and shell (1). Work enters through 6 doors; ci and release each reach 3 parts, and ci is followed because a pull request goes through it. It publishes to PyPI. It deploys a site to GitHub Pages. People run fxdub-dialogue and fxdub-receipt.

## What changed since 2026-12-05 (8ce8ec9)

- fuzz now imports tools.
- ci's pull request trigger now also names `fuzz/**` and `uv.lock`.
- ci's push trigger now also names `fuzz/**` and `uv.lock`.
- release now also starts when a tag matching `v*` is pushed.
- And 2 more changes to doors.
- fuzz/fuzz_fx_dub.py is now read by tests/test_fuzz_corpus.py.
- fuzz is a new part, drawn from `fuzz/**`.
- 6 files added and 17 changed content, across 6 parts.

## What comes in

1. **ci.** On a pull request touching 15 paths; on a push to main touching 15 paths; or by hand. Runs verify.sh and tests/.
2. **release.** When a tag matching `v*` is pushed; or by hand. Runs verify.sh and tests/.
3. **Deploy site to GitHub Pages.** On a push to main touching 2 paths; or by hand. Runs site/astro.config.mjs and site/src/.
4. **OpenSSF Scorecard.** On a `branch_protection_rule` event; on a schedule (`19 20 * * 1`), Monday at 20:19 UTC; or by hand. Runs no file this map can see.
5. **fxdub-dialogue** (a command people run). Runs tools/dialogue_receipt.py.
6. **fxdub-receipt** (a command people run). Runs tools/audition_receipt.py.

## What happens through ci

1. The workflow runs verify.sh in the repository root and tests/ in tests.
2. That reaches tools (6 files).
3. It writes to kb/fxdub.db.

## Who reads the results

- **kb/fxdub.db** is read by 2 tests.

## The other doors

**release** runs verify.sh and tests/, reaches tools, writes to kb/fxdub.db, publishes to PyPI, creates a GitHub release, and uploads dist/* and files named at run time to the release.

**Deploy site to GitHub Pages** runs site/astro.config.mjs and site/src/, and deploys the site.

**OpenSSF Scorecard** runs no file this map can see and uploads a SARIF report to code scanning.

**fxdub-dialogue** (a command people run) runs tools/dialogue_receipt.py.

**fxdub-receipt** (a command people run) runs tools/audition_receipt.py.

## What breaks what

- **tools** is imported by 1 part (fuzz), and by 1 more only from tests; it sits on the path of 4 doors.
- **the repository root** is imported by no other part and sits on the path of 2 doors.
- **tests** is imported by no other part and sits on the path of 2 doors.

## What tends to change together

No two source files, other than a file and its own test, changed together often enough to name.

1 file changed together with its own test, as expected.

Window: 180 days; a pair counts from 3 shared commits, since 1 source file reaches 10 revisions; the floor rises to 10 when 25 do.

## What no test touches

- **kb** is imported by no test.

## Written but never read

Every written place has a reader.

## Helpers that look duplicated

No two parts export a helper that looks alike.

## Generated, never hand-edited

- **kb/fxdub.db** is written by kb/build_db.py.

## Hand-authored

People write .github/, docs/, the repository root, runs/ and site/. The data in workflows/ is written by no code this map names; 1 write with a path built at run time may land here.

## Where to start

Start at tools/dialogue_receipt.py to follow one run of fxdub-dialogue end to end. This path follows fxdub-dialogue (a command people run) from its entry, since ci runs only tests.

## What this map cannot see

- 8 imports could not be resolved: `tests/test_fuzz_corpus.py` imports `audition_receipt`, which is no module on its import path and no declared dependency; `tests/test_fuzz_corpus.py` imports `dialogue_receipt`, which is no module on its import path and no declared dependency; `tests/test_fuzz_corpus.py` imports `flac_info`, which is no module on its import path and no declared dependency; and 5 more.
- 1 write and 1 read use paths built at run time and are not named here.
- 2 writes and 5 reads go to a path their caller passes, not to this repository.
- Statistics confidence is low: fewer than 25 source files reach 10 revisions in the window.

Regenerate with `npx --yes @dogfood-lab/atlas map`.
