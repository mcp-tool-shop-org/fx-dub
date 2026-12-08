# Contributing to fx-dub

Contributions to `fx-dub` are welcome. Keep changes focused, CPU-testable with zero runtime dependencies, and free of local machine paths or secrets.

## Development Setup

Requirements:
- Python 3.10 or newer (`requires-python = ">=3.10"`); dev/CI lockfile targets Python 3.11+
- [`uv`](https://docs.astral.sh/uv/) for locked dev/CI dependencies
- Node.js 22+ (for Atlas boundary checks and `site/`)

```bash
git clone https://github.com/mcp-tool-shop-org/fx-dub.git
cd fx-dub
uv sync --frozen
```

## Linting, Testing, and Checks

Run the linter, full test suite, and boundary checks before opening a pull request:

```bash
uv run ruff check
uv run pytest -W error
npx --yes @dogfood-lab/atlas@1.28.0 check
```

To run the full release gate (test suite, detector falsifiability, wheel/sdist build, and install smoke test):

```bash
./verify.sh
```

If you add, remove, or reorganize files, update `atlas/boundaries.yaml` if needed and regenerate the Atlas map:

```bash
npx --yes @dogfood-lab/atlas@1.28.0 map
npx --yes @dogfood-lab/atlas@1.28.0 check
```

## Security & Architecture Rules

- **Zero runtime dependencies:** `dependencies = []` in `pyproject.toml` is enforced by both local tests and CI. Do not add third-party runtime dependencies.
- **No network egress or telemetry:** Keep `tools/` standard-library only; never add HTTP clients, credentials, or telemetry.
- **No operator filesystem paths:** Never commit machine-local paths (`tests/test_no_local_paths.py` enforces this across all tracked files).
- **Report vulnerabilities privately:** See [SECURITY.md](SECURITY.md) for private advisory reporting and response SLAs.

## Pull Request Process

1. Branch from `main` and keep changes scoped to a single concern.
2. Add or update tests in `tests/` for any bug fix or behavior change.
3. Ensure `ruff check`, `pytest -W error`, `atlas check`, `./verify.sh`, and all GitHub Actions checks pass before requesting merge.
