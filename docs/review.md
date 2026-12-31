# Review lifecycle

[Back to the README](../README.md) · [Browser scenario](../scripts/walkthrough.py) · [Regression tests](../tests/test_review_workspace.py)

## What crosses the network

| Mode | Data and execution |
| --- | --- |
| Sample | A server-owned temporary directory holds the small shipping project. All example versions and source edits come from [sample.py](../api/sample.py). There is no registry or model request. |
| Local project scan | [Scanner](../agents/scanner.py) reads direct declarations and [Watchdog](../agents/watchdog.py) queries deps.dev and OSV using dependency metadata. Check whether private package names may leave your machine. |
| Manifest preview | The server attempts a textual replacement in the chosen manifest. It leaves lockfiles and callers alone. |
| Model preview | [Scout](../agents/scout.py) can fetch release notes and documentation. [AST scanning](../tools/ast_scanner.py) gathers usages. [Patch](../agents/patch.py) can send context to providers configured in the [router](../tools/llm_router.py). Inspect every proposed edit. |
| Check | [ProjectChecker](../agents/checker.py) starts local subprocesses. Builds, wrappers and tests can read local resources, contact other services or fetch their own dependencies. |

The API serves a single trusted local user. It accepts filesystem paths and has no account authentication. Keep it on loopback. Do not use a public tunnel or expose the Vite proxy. Logs, paths and snippets may contain private project data. Inspect them before sharing.

## From selection to disk

1. A preview holds original and proposed UTF-8 text in the API process. The browser renders per-file hunks with independent decisions. A preview expires after 30 minutes. Restarting the API invalidates it.
2. **Run checks** posts the current decisions to `/check-selection`. The API rejects changed source text, copies the project, overlays the chosen hunks and runs the detected commands. It removes the copy after the run.
3. Selecting different hunks clears the browser report. The latest successful or explicitly skipped check records the exact edit plan on the server. The main workspace uses `/apply` with `strict=true` and `run_checks=false`. A failed check cannot authorize that write.
4. **Confirm write** rechecks the reviewed files. Each target is replaced via a temporary file in the same directory. A later write failure triggers a best-effort restore of earlier files. Multiple files do not form a single filesystem transaction. Use version control.
5. **Undo changes** uses the last in-tab checkpoint. The server keeps up to 50 snapshots of before/after bytes, each valid for 30 minutes after its last write. It refuses to replace a file edited since application. Refreshing the tab, switching projects or restarting the server can remove access to undo. No commits, staging or branch resets are involved.

A change to *other* project files or installed tools can still affect a test outcome. Rerun checks after external edits. Reinstall the target dependencies in your normal development environment and run CI before merging.

### Advanced editor

The desktop editor retains its incremental review and multi-package workflows. Incremental accepts write immediately through `/apply-selection`. Remaining hunks are computed against the accepted version. Disjoint changes may merge. Overlaps should be reviewed again in a fresh preview. Batch checks cover the proposed combination, so rerun tests after accepting a subset. Optional model-assisted batch repair is disabled in the example configuration.

The legacy one-click `POST /update` route returns HTTP 410. Clients should preview, select, verify and apply explicitly. The strict selection requirement applies to the main workspace. Older API clients and editor operations have different write semantics. See [the local API schema](http://127.0.0.1:8000/docs) while the server is running.

## Coverage and limits

- The scanner recognizes `requirements.txt`, `pyproject.toml`, `package.json`, `go.mod`, `Cargo.toml` and `pom.xml`. Parsing, version comparison and lockfile lookup are best effort. Check pre-release versions, aliases, version ranges, repeated declarations and monorepo paths manually.
- Version labels describe the declaration or a lockfile lookup. Local installations may differ. A missing registry response leaves an unresolved item. A zero count covers returned advisory matches only.
- The checker inspects project-root markers for Python, JavaScript/TypeScript, Rust, Go, Maven and Gradle. Python can fall back to syntax compilation. Read the command name and output to distinguish compilation from tests.
- The temporary copy skips symlinks, environment files, Git metadata, common build directories, virtual environments and `node_modules`. Tools that rely on these can fail. Checks are host processes with a default timeout of 120 seconds per command. They are unsuitable for untrusted projects.
- The sample library changes behavior when it reads the local version pin. It demonstrates a concrete API break and a verified fix. It provides no measure of model accuracy or real-world migration success.

## Troubleshooting

| Symptom | Action |
| --- | --- |
| Local API unavailable | Check [health](http://127.0.0.1:8000/health), use port 5173 for the client and run one API worker. |
| Browse returns no path | Paste an absolute directory path on the API host. |
| No matching version | Inspect the declaration and lockfile. The version may come from a range or an indirect reference. |
| No AI preview button | Check the enabled provider and credential in the root environment, restart the API and refresh Providers. A configured key may still fail at request time. |
| Check skipped or failed | Inspect the command log. Verify that the required tools are available to the API process and run the project-specific workflow separately. |
| Files changed or preview expired | Preserve your local edits, discard the preview, rescan and compare a fresh diff. |
