# DepGuard AI

Review a dependency upgrade and the code that calls it in one diff. Select changes, run project checks on a copy and decide what to write.

[Watch the 47-second demo](docs/media/demo.mp4) · [Run locally](#run-locally) · [How review works](docs/review.md) · [Run the tests](#development)

[![A Python migration fails with only the version pin selected, passes with the source change, then gets applied and undone](docs/media/walkthrough.gif)](docs/media/demo.mp4)

### Why review the caller too?

In the sample shipping service, `parcelkit` 1.8 returns a fee as an integer. Version 2 takes keyword arguments and returns a rate object. Changing the pin alone breaks the import. The migration also has to preserve the API response that customers receive.

```diff
-from parcelkit import estimate
+from parcelkit import quote

 def shipping_quote(order):
     """Return the shipping fee in cents."""
-    fee = estimate(order["weight"], order["zone"])
-    return {"currency": "USD", "amount": fee}
+    rate = quote(grams=order["weight"], zone=order["zone"])
+    return {"currency": "USD", "amount": rate.cents}
```

The demo uses fictional release data, a local library stub and a predetermined migration. The scanner, diff, pytest runs, file writes and undo all run through the application. The recording has English captions and no audio.

## Run locally

Use Python 3.12 and Node.js 24 with npm. Open two terminals at the repository root. The commands below use Bash.

**Terminal 1 · Local API**

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m uvicorn api.main:app --host 127.0.0.1 --port 8000
```

**Terminal 2 · Web interface**

```bash
cd frontend
npm ci
npm run dev -- --host 127.0.0.1 --port 5173 --strictPort
```

On Windows, use `py -3.12 -m venv .venv` and `.venv\Scripts\Activate.ps1` in PowerShell. Open [DepGuard AI](http://127.0.0.1:5173) and choose **Try sample project**. After setup, the sample needs no network access or API keys.

1. Select **Updates**, choose **parcelkit** and click **Preview update**.
2. Uncheck the change in `shipping.py`. Select **Run checks**. Pytest reports that it cannot import `estimate`.
3. Include the source change and run the checks again. Both shipping tests should pass.
4. Choose **Apply selected**, then **Confirm write**. The update count drops from six to five. Select **Undo changes** to restore both files.

## Inside the workspace

### Find an upgrade

Search by dependency, ecosystem or manifest. The side panel identifies the file behind each row. **Unresolved** highlights unknown versions and incomplete advisory lookups. The color bar groups changes by version increment.

![The update filter lists six packages and shows parcelkit moving from 1.8.2 to 2.0.0](docs/media/inventory.png)

### Check exactly what you select

Choose individual diff hunks, fold individual files and expand the command output. Editing the selection clears the previous result. A failed check blocks the main review flow. If no check is available, the interface explicitly labels the write as unchecked.

![Review of two files with the selected source and version changes and a passing pytest result](docs/media/review.png)

<details>
<summary>Open a local directory or start a temporary sample</summary>

![Project chooser with a local directory field and a separate offline sample action](docs/media/open.png)

</details>

## Use a real project

Start with a trusted checkout on a separate branch. Enter an absolute path **on the machine running the API**. The native folder picker needs a graphical desktop. The path field also works on a headless host.

| Operation | What happens |
| --- | --- |
| Scan project | The scanner reads supported manifests. Live lookups send package metadata to deps.dev and OSV. |
| Preview manifest | The local API proposes a version edit without invoking a model. Check range operators and lockfiles yourself. |
| Preview with AI | An enabled provider can receive selected source excerpts, usage context and release information. The generated edits go to review. |
| Run checks | Detected commands run on the host in a temporary copy. Inspect the command log to see what was tested. |
| Apply and undo | The main review checks the selection and file contents before writing. Undo restores the last review while its snapshot is available. |

**Run only trusted code.** A temporary copy protects the original files from ordinary edits. Project commands still have the permissions of the local user and can make network requests. Keep both services on loopback and use a single API worker. The editor has a separate incremental write flow. Read the [operating notes](docs/review.md) before using it.

Checks use the tools and packages already available to the process. DepGuard does not provision a fresh environment with the proposed versions. Regenerate lockfiles and run your project's normal build and tests with the actual new dependencies before merging.

### Optional model setup

Copy [`.env.example`](.env.example) to `.env` at the repository root. Enable only the providers you intend to use, add their keys and restart the API. **Providers** reports configuration only. Usage may incur charges.

| Provider | Enable | Credential |
| --- | --- | --- |
| Anthropic | `ENABLE_CLAUDE=true` | `ANTHROPIC_API_KEY` |
| Google | `ENABLE_GEMINI=true` | `GEMINI_API_KEY` |
| Qwen through OpenRouter | `ENABLE_QWEN=true` | `OPENROUTER_API_KEY` |

See [model routing](tools/llm_router.py) for defaults and fallback order. Model availability depends on your account. Keep credentials out of version control.

## Project structure

| Directory | Responsibility |
| --- | --- |
| [frontend/src](frontend/src) | React workspace, package inventory, review controls and editor |
| [api](api) | FastAPI routes, preview sessions, file writes, undo and sample projects |
| [agents](agents) | Manifest discovery, registry lookups, release analysis, patch generation and project checks |
| [tools](tools) | AST scanning, impact graphs, lockfile lookup and model routing |
| [tests](tests) | Unit tests, regression cases and integration scenarios |
| [scripts](scripts) | Browser smoke tests and reproducible demo capture |
| [docs](docs) | Review lifecycle, operating limits and walkthrough media |

## Development

The React and TypeScript client talks to FastAPI through Vite's `/api` proxy. The backend streams scan and preview progress using server-sent events. See [the review lifecycle](docs/review.md) for module boundaries, data handling and failure cases.

```bash
# From the root with the Python environment activated
python -m pytest -q -m "not llm"
npm --prefix frontend run lint
npm --prefix frontend run build

# Stop the development servers first. This script starts its own pair.
python -m pip install playwright
python -m playwright install chromium
bash scripts/smoke.sh
```

The [browser walkthrough](scripts/walkthrough.py) runs against the built application. With FFmpeg and libx264 installed, run `bash scripts/capture.sh` to regenerate the screenshots, captioned MP4 and inline GIF. The [CI workflow](.github/workflows/ci.yml) runs the non-LLM suite, frontend checks and browser smoke test.

[MIT license](LICENSE)
