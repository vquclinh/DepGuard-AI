import os
from api import sample
from api.changes import merge as _apply_delta, write_changes, restore, WRITE_LOCK
import sys
import logging
import subprocess
import re
import asyncio
import difflib
import time
import uuid
import shutil
import tempfile
from pathlib import Path
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
import json
from pydantic import BaseModel
from dotenv import load_dotenv

# Ensure the root directory is in the python path to import agents
sys.path.append(str(Path(__file__).parent.parent))

try:
    from agents.scanner import ScannerAgent
    from agents.watchdog import WatchdogAgent
    from agents.scout import ScoutAgent
    from agents.patch import PatchAgent
    from agents.checker import ProjectChecker
    from agents.repair import RepairAgent
    from tools.ast_scanner import ASTScanner
    from tools.impact_graph import ImpactGraphBuilder
    from tools.llm_router import LLMRouter
except ImportError as e:
    print(f"Warning: Could not import agents. Ensure you are running from the project root. ({e})")

load_dotenv()

# Configure logging
logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

app = FastAPI(title="DepGuard AI API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"])

@app.middleware("http")
async def local_ui(request: Request, call_next):
    origin = request.headers.get("origin")
    if origin and origin not in {f"http://{host}:{port}" for host in ("localhost","127.0.0.1") for port in (5173,8000,4173)}:
        return JSONResponse({"detail":"Local clients only"}, status_code=403)
    return await call_next(request)

# --------------------------------- Request Forming ----------------------------------
class ScanRequest(BaseModel):
    folder_path: str

class PackageInfo(BaseModel):
    name: str
    current_version: str
    latest_version: str
    ecosystem: str
    file_path: str

class UpdateRequest(BaseModel):
    folder_path: str
    package_info: PackageInfo

class RollbackRequest(BaseModel):
    checkpoint_id: str
    folder_path: str

class ImpactGraphRequest(BaseModel):
    folder_path: str
    force_rebuild: bool = False

class FileContentRequest(BaseModel):
    folder_path: str
    file_path: str

class ApplyPreviewRequest(BaseModel):
    strict: bool = False
    run_checks: bool = True
    session_id: str
    decisions: dict

class ApplyPreviewSelectionRequest(BaseModel):
    session_id: str
    decisions: dict

PREVIEW_SESSIONS: dict[str, dict] = {}
PREVIEW_SESSION_TTL_SECONDS = 30 * 60

FILE_EXPLORER_IGNORE_DIRS = {
    "venv", ".venv", "env", "node_modules", "__pycache__",
    ".git", "dist", "build", ".pytest_cache", ".depguard_cache",
}

FILE_EXPLORER_BINARY_EXTENSIONS = {
    ".7z", ".a", ".ai", ".avi", ".bin", ".bmp", ".class", ".dll", ".dmg",
    ".doc", ".docx", ".dylib", ".eot", ".exe", ".gif", ".gz", ".ico",
    ".jar", ".jpeg", ".jpg", ".mov", ".mp3", ".mp4", ".o", ".obj", ".otf",
    ".pdf", ".png", ".pyc", ".rar", ".so", ".sqlite", ".sqlite3", ".tar",
    ".ttf", ".webp", ".woff", ".woff2", ".xls", ".xlsx", ".zip",
}

def _safe_project_path(folder_path: Path, file_path: str) -> Path:
    root = folder_path.resolve()
    candidate = Path(file_path)
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        raise HTTPException(status_code=400, detail="File path is outside the project")
    return resolved

def _read_text_if_exists(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""

def _is_explorer_file(path: Path) -> bool:
    if path.is_symlink() or path.name.startswith(".env"):
        return False
    if path.suffix.lower() in FILE_EXPLORER_BINARY_EXTENSIONS:
        return False
    try:
        if path.stat().st_size > 2_000_000:
            return False
        with open(path, "rb") as f:
            chunk = f.read(2048)
        return b"\x00" not in chunk
    except OSError:
        return False

def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}

def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default

def _capture_files(folder_path: Path, file_paths: list[str]) -> dict[str, str]:
    captured = {}
    for file_path in file_paths:
        try:
            resolved = _safe_project_path(folder_path, file_path)
        except HTTPException:
            continue
        if resolved.exists() and resolved.is_file():
            try:
                relative = resolved.relative_to(folder_path.resolve()).as_posix()
            except ValueError:
                relative = str(resolved)
            captured[relative] = _read_text_if_exists(resolved)
    return captured

def _cleanup_preview_sessions():
    now = time.time()
    expired = [
        session_id for session_id, session in PREVIEW_SESSIONS.items()
        if now - session.get("created_at", 0) > PREVIEW_SESSION_TTL_SECONDS
    ]
    for session_id in expired:
        PREVIEW_SESSIONS.pop(session_id, None)

def _relative_path(folder_path: Path, file_path: str) -> str:
    resolved = _safe_project_path(folder_path, file_path)
    return resolved.relative_to(folder_path.resolve()).as_posix()

def _dependency_preview_content(dep_file_path: str, package: str, from_v: str, to_v: str) -> tuple[str, str]:
    original = _read_text_if_exists(Path(dep_file_path))
    if Path(dep_file_path).name == "requirements.txt":
        pattern = rf"^(\s*{re.escape(package)}[ \t]*(?:==|>=|<=|~=|>|<)[ \t]*){re.escape(from_v)}(?=[ \t]*(?:$|[;#])|,)"
        return original, re.sub(pattern, lambda m: m[1] + to_v, original, flags=re.I | re.M)
    if Path(dep_file_path).name == "package.json":
        # Preserve npm's range operator when the scanner includes it in current_version.
        operator = from_v[:1] if from_v.startswith(("^", "~")) else ""
        pattern = rf'("{re.escape(package)}"\s*:\s*"){re.escape(from_v)}(?=")'
        return original, re.sub(pattern, lambda m: m[1] + operator + to_v, original)
    # Match the dependency itself, not a similarly named package or a version prefix.
    pattern = rf'(?<![\w.\-/])({re.escape(package)}(?![\w.\-/])[^\d\n]*){re.escape(from_v)}(?![\w.\-])'
    patched = re.sub(pattern, lambda m: m[1] + to_v, original, flags=re.IGNORECASE)
    return original, patched

def _migration_review_breaking_changes(package: str, from_v: str, to_v: str, api_usages: list[str], limit: int = 80) -> list[dict]:
    """Build API review targets when Scout cannot extract exact changes.

    The patch agent still has to produce a real diff for a file to appear in the
    review UI, so this broad fallback remains review-first rather than direct
    write behavior.
    """
    concrete_usages = [
        usage for usage in sorted(set(api_usages), key=lambda item: (-item.count("."), -len(item), item))
        if usage and usage != package and (usage.startswith(f"{package}.") or usage.startswith(f"{package}/"))
    ]
    if not concrete_usages:
        concrete_usages = [
            usage for usage in sorted(set(api_usages))
            if usage and usage != package
        ]
    concrete_usages = _prefer_specific_api_usages(concrete_usages)

    return [
        {
            "type": "migration_review",
            "old_api": usage,
            "new_api": "",
            "description": (
                f"Review this {package} API usage while migrating {package} "
                f"from {from_v} to {to_v}. Apply a code change only if the new version requires it."
            ),
        }
        for usage in concrete_usages[:limit]
    ]

def _prefer_specific_api_usages(api_usages: list[str]) -> list[str]:
    """Drop broad parent APIs when a more precise child usage is present.

    If usage discovery finds both ``package.Type`` and
    ``package.Type.method``, the fallback should review the method-level
    target only. Keeping the parent creates noisy LLM calls around ordinary
    constructors and can drag unrelated methods in the same function into the
    review surface.
    """
    unique = sorted(set(api_usages), key=lambda item: (-item.count("."), -item.count("/"), -len(item), item))
    result = []
    for usage in unique:
        if any(
            other != usage and (
                other.startswith(f"{usage}.")
                or other.startswith(f"{usage}/")
                or other.startswith(f"{usage}::")
            )
            for other in unique
        ):
            continue
        result.append(usage)
    return result

def _scan_breaking_changes_with_review_fallback(
    ast_scanner,
    folder_path: Path,
    scout_output: dict,
    package: str,
    from_v: str,
    to_v: str,
    api_usages: list[str],
) -> tuple[dict, dict]:
    """Return scanner output, using broad API usages for preview when Scout is silent.

    Changelog extraction can be sparse for non-Python ecosystems or for packages
    with incomplete release notes. The review UI is the right place to surface
    candidate code edits because the user can reject any hunk before writing.
    """
    breaking_changes = scout_output.get("breaking_changes", []) or []
    ast_output = {"matches_by_file": {}, "total_matches": 0, "total_files_scanned": 0}

    if breaking_changes:
        ast_output = ast_scanner.scan(str(folder_path), breaking_changes)

    if ast_output.get("total_matches", 0) > 0:
        return scout_output, ast_output

    fallback_changes = _migration_review_breaking_changes(package, from_v, to_v, api_usages)
    if not fallback_changes:
        return scout_output, ast_output

    fallback_ast_output = ast_scanner.scan(str(folder_path), fallback_changes)
    if fallback_ast_output.get("total_matches", 0) <= 0:
        return scout_output, ast_output

    fallback_scout_output = {
        **scout_output,
        "breaking_changes": fallback_changes,
        "migration_review_fallback": True,
        "llm_prior_fallback": True,
    }
    logger.info(
        "Using migration review fallback for %s: %s API target(s), %s code file(s)",
        package,
        len(fallback_changes),
        len(fallback_ast_output.get("matches_by_file", {})),
    )
    return fallback_scout_output, fallback_ast_output

def _build_hunks(original: str, patched: str) -> tuple[list[dict], int, int]:
    original_lines = original.splitlines()
    patched_lines = patched.splitlines()
    matcher = difflib.SequenceMatcher(None, original_lines, patched_lines)
    hunks = []
    additions = 0
    deletions = 0

    for hunk_index, group in enumerate(matcher.get_grouped_opcodes(3), start=1):
        old_start = group[0][1] + 1
        old_end = group[-1][2]
        new_start = group[0][3] + 1
        new_end = group[-1][4]
        changes = []

        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                for offset, line in enumerate(original_lines[i1:i2]):
                    changes.append({
                        "type": "context",
                        "line_number_old": i1 + offset + 1,
                        "line_number_new": j1 + offset + 1,
                        "content": line,
                    })
            elif tag in {"replace", "delete"}:
                for offset, line in enumerate(original_lines[i1:i2]):
                    deletions += 1
                    changes.append({
                        "type": "deletion",
                        "line_number_old": i1 + offset + 1,
                        "line_number_new": None,
                        "content": line,
                    })
                if tag == "replace":
                    for offset, line in enumerate(patched_lines[j1:j2]):
                        additions += 1
                        changes.append({
                            "type": "addition",
                            "line_number_old": None,
                            "line_number_new": j1 + offset + 1,
                            "content": line,
                        })
            elif tag == "insert":
                for offset, line in enumerate(patched_lines[j1:j2]):
                    additions += 1
                    changes.append({
                        "type": "addition",
                        "line_number_old": None,
                        "line_number_new": j1 + offset + 1,
                        "content": line,
                    })

        hunks.append({
            "hunk_id": f"hunk_{hunk_index:03d}",
            "old_start": old_start,
            "old_lines": max(0, old_end - (old_start - 1)),
            "new_start": new_start,
            "new_lines": max(0, new_end - (new_start - 1)),
            "changes": changes,
        })

    return hunks, additions, deletions

def _preview_response(session: dict) -> dict:
    files = []
    total_additions = 0
    total_deletions = 0
    folder_path = Path(session["folder_path"])

    for relative_path, original in session["files_original"].items():
        patched = session["files_patched"].get(relative_path, original)
        if original == patched:
            continue
        hunks, additions, deletions = _build_hunks(original, patched)
        total_additions += additions
        total_deletions += deletions
        files.append({
            "file_path": relative_path,
            "relative_path": relative_path,
            "status": "modified",
            "additions": additions,
            "deletions": deletions,
            "hunks": hunks,
        })

    package_info = session["package_info"]
    return {
        "session_id": session["session_id"],
        "package": package_info.get("name", ""),
        "from_version": package_info.get("current_version", ""),
        "to_version": package_info.get("latest_version", ""),
        "summary": {
            "total_files_changed": len(files),
            "total_additions": total_additions,
            "total_deletions": total_deletions,
        },
        "files": files,
    }



def _apply_partial_hunks(original: str, patched: str, accepted_hunk_ids: set[str]) -> str:
    hunks, _additions, _deletions = _build_hunks(original, patched)
    original_lines = original.splitlines()
    merged_lines = []
    cursor = 1

    for hunk in hunks:
        old_start = hunk["old_start"]
        old_end = old_start + hunk["old_lines"] - 1
        while cursor < old_start and cursor <= len(original_lines):
            merged_lines.append(original_lines[cursor - 1])
            cursor += 1

        if hunk["hunk_id"] in accepted_hunk_ids:
            for change in hunk["changes"]:
                if change["type"] in {"context", "addition"}:
                    merged_lines.append(change["content"])
        else:
            while cursor <= old_end and cursor <= len(original_lines):
                merged_lines.append(original_lines[cursor - 1])
                cursor += 1
            continue

        cursor = old_end + 1

    while cursor <= len(original_lines):
        merged_lines.append(original_lines[cursor - 1])
        cursor += 1

    trailing_newline = "\n" if original.endswith("\n") or patched.endswith("\n") else ""
    return "\n".join(merged_lines) + trailing_newline

def _session_set(session: dict, key: str) -> set[str]:
    values = session.get(key, set())
    if not isinstance(values, set):
        values = set(values)
    session[key] = values
    return values



def _selection_hunk_sets(original: str, patched: str, file_decision: dict) -> tuple[set[str], set[str], set[str]]:
    hunks, _additions, _deletions = _build_hunks(original, patched)
    all_hunk_ids = {hunk["hunk_id"] for hunk in hunks}
    decision = file_decision.get("file_decision")
    hunk_decisions = file_decision.get("hunks", {})

    if decision == "accept":
        return all_hunk_ids, all_hunk_ids, all_hunk_ids
    if decision == "reject":
        return all_hunk_ids, all_hunk_ids, set()

    decided_hunk_ids = set(hunk_decisions.keys()) & all_hunk_ids
    accepted_hunk_ids = {
        hunk_id for hunk_id, hunk_decision in hunk_decisions.items()
        if hunk_decision == "accept"
    } & all_hunk_ids
    return all_hunk_ids, decided_hunk_ids, accepted_hunk_ids



# ------------------------------ Health Check Endpoint ---------------------------------
@app.get("/health")
async def health_check():
    return {"status": "ok", "version": "1.0.0"}

@app.post("/sample")
def open_sample():
    return sample.create()


@app.post("/sample/report")
def sample_status(req: ScanRequest):
    return sample.report(req.folder_path)


@app.post("/sample/preview")
def sample_preview(req: UpdateRequest):
    _cleanup_preview_sessions()
    session = sample.preview(req.folder_path, req.package_info.name)
    PREVIEW_SESSIONS[session["session_id"]] = session
    return _preview_response(session)


# ------------------------------ Check Providers Active --------------------------------
@app.get("/providers")
def get_providers():
    router = LLMRouter()
    status = router.get_providers_status()
    active_provider = next((p["name"] for p in status if p["status"] == "available"), "none")
    return {"providers": status, "active_provider": active_provider}

# ------------------------------ Project Impact Graph ----------------------------------
@app.post("/impact-graph")
def get_impact_graph(req: ImpactGraphRequest):
    folder_path = Path(req.folder_path)
    if not folder_path.exists() or not folder_path.is_dir():
        raise HTTPException(status_code=400, detail="Folder path does not exist or is not a directory")

    try:
        builder = ImpactGraphBuilder(str(folder_path))
        graph = builder.build(force_rebuild=req.force_rebuild)

        nodes = []
        edges = []
        for node_id, node in graph.nodes.items():
            location = node.location
            node_type = location.context_type
            nodes.append({
                "id": node_id,
                "label": location.name or "module level",
                "file": location.file,
                "type": node_type,
                "parent": location.parent,
                "startLine": location.start_line,
                "endLine": location.end_line,
                "source": location.source,
                "calls": node.calls,
                "referencesSymbols": node.references_symbols,
                "definesSymbols": node.defines_symbols,
                "callReturnUsage": node.call_return_usage,
            })

        for caller_id, callees in graph.calls.items():
            for callee_id in callees:
                if caller_id in graph.nodes and callee_id in graph.nodes:
                    edges.append({
                        "id": f"{caller_id}-->{callee_id}",
                        "source": caller_id,
                        "target": callee_id,
                        "type": "calls",
                    })

        return {
            "nodes": nodes,
            "edges": edges,
            "stats": {
                "nodes": len(nodes),
                "edges": len(edges),
                "files": len({node["file"] for node in nodes}),
            },
        }
    except Exception as e:
        logger.error(f"Error building impact graph: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to build impact graph: {e}")

# ------------------------------ IDE File Explorer --------------------------------------
@app.get("/files")
def list_project_files(folder_path: str):
    folder_path_obj = Path(folder_path).resolve()
    if not folder_path_obj.exists() or not folder_path_obj.is_dir():
        raise HTTPException(status_code=400, detail="Folder path does not exist or is not a directory")

    root = folder_path_obj.resolve()
    files = []
    try:
        for current_root, dirs, filenames in os.walk(root):
            dirs[:] = [name for name in dirs if name not in FILE_EXPLORER_IGNORE_DIRS]
            for filename in filenames:
                path = Path(current_root) / filename
                if not _is_explorer_file(path):
                    continue
                relative = path.relative_to(root).as_posix()
                files.append({
                    "path": relative,
                    "name": filename,
                    "extension": path.suffix.lower(),
                    "size": path.stat().st_size,
                })
        return {"files": sorted(files, key=lambda item: item["path"])}
    except Exception as e:
        logger.error(f"Error listing files: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to list files: {e}")

@app.post("/file-content")
def get_file_content(req: FileContentRequest):
    folder_path = Path(req.folder_path)
    if not folder_path.exists() or not folder_path.is_dir():
        raise HTTPException(status_code=400, detail="Folder path does not exist or is not a directory")

    path = _safe_project_path(folder_path, req.file_path)
    if not path.is_file() or not _is_explorer_file(path):
        raise HTTPException(status_code=404, detail="File not found")

    try:
        relative = path.relative_to(folder_path.resolve()).as_posix()
        return {
            "path": relative,
            "content": _read_text_if_exists(path),
            "size": path.stat().st_size,
        }
    except Exception as e:
        logger.error(f"Error reading file content: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to read file: {e}")

# ------------------------------ Preview and Review --------------------------------------
@app.post("/preview-manifest")
def preview_manifest(req: UpdateRequest):
    """Propose just the manifest change without contacting a model or fetching docs."""
    _cleanup_preview_sessions()
    root = Path(req.folder_path).resolve()
    pkg = req.package_info
    path = _safe_project_path(root, pkg.file_path)
    if not path.is_file() or path.name not in ScannerAgent(str(root)).supported_files:
        raise HTTPException(400, "Select a supported dependency manifest.")
    original, updated = _dependency_preview_content(str(path), pkg.name, pkg.current_version, pkg.latest_version)
    if original == updated:
        raise HTTPException(409, "No matching version in this manifest. Rescan or edit the constraint manually.")
    key = path.relative_to(root).as_posix()
    session_id = uuid.uuid4().hex
    session = dict(session_id=session_id, folder_path=str(root), package_info=pkg.model_dump(),
                   files_original={key: original}, files_patched={key: updated}, created_at=time.time())
    PREVIEW_SESSIONS[session_id] = session
    return _preview_response(session)


@app.post("/preview")
def preview_update(req: UpdateRequest):
    _cleanup_preview_sessions()
    folder_path = Path(req.folder_path)
    if not folder_path.exists() or not folder_path.is_dir():
        raise HTTPException(status_code=400, detail="Folder path does not exist or is not a directory")

    try:
        _safe_project_path(folder_path, req.package_info.file_path)
        pkg_info_dict = req.package_info.model_dump()
        pkg = req.package_info
        package = pkg.name
        from_v = pkg.current_version
        to_v = pkg.latest_version

        files_original: dict[str, str] = {}
        files_patched: dict[str, str] = {}

        ast_scanner = ASTScanner()
        api_usages = _prefer_specific_api_usages(ast_scanner.find_api_usages(str(folder_path), package))
        api_contexts = ast_scanner.find_api_usage_contexts(str(folder_path), package)
        scout = ScoutAgent()
        scout_output = scout.run_sync(pkg_info_dict, api_usages, api_contexts)
        scout_output, ast_output = _scan_breaking_changes_with_review_fallback(
            ast_scanner,
            folder_path,
            scout_output,
            package,
            from_v,
            to_v,
            api_usages,
        )

        dep_relative = _relative_path(folder_path, pkg.file_path)
        dep_original, dep_patched = _dependency_preview_content(pkg.file_path, package, from_v, to_v)
        if dep_original != dep_patched:
            files_original[dep_relative] = dep_original
            files_patched[dep_relative] = dep_patched

        if ast_output.get("matches_by_file"):
            patch_agent = PatchAgent(project_root=str(folder_path))
            preview_report = patch_agent.preview_sync(scout_output, ast_output)
            for file_preview in preview_report.get("files", []):
                if file_preview.get("status") != "success":
                    continue
                relative = _relative_path(folder_path, file_preview.get("file", ""))
                original = file_preview.get("original", "")
                patched = file_preview.get("patched", original)
                if original != patched:
                    files_original[relative] = original
                    files_patched[relative] = patched

        session_id = f"preview_{uuid.uuid4().hex[:10]}"
        session = {
            "session_id": session_id,
            "folder_path": str(folder_path.resolve()),
            "package_info": pkg_info_dict,
            "files_original": files_original,
            "files_patched": files_patched,
            "created_at": time.time(),
        }
        PREVIEW_SESSIONS[session_id] = session
        return _preview_response(session)
    except Exception as e:
        logger.error(f"Error creating preview: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to create preview: {e}")

@app.post("/preview-stream")
async def preview_update_stream(req: UpdateRequest):
    _cleanup_preview_sessions()

    async def event_generator():
        def _sse(payload: dict) -> str:
            return f"data: {json.dumps(payload)}\n\n"

        try:
            folder_path = Path(req.folder_path)
            if not folder_path.exists() or not folder_path.is_dir():
                yield _sse({"event": "error", "message": "Folder path does not exist or is not a directory"})
                return

            _safe_project_path(folder_path, req.package_info.file_path)
            pkg_info_dict = req.package_info.model_dump()
            pkg = req.package_info
            package = pkg.name
            from_v = pkg.current_version
            to_v = pkg.latest_version

            # ── Phase 1: AST scan ──────────────────────────────────────────
            yield _sse({"event": "phase", "phase": "ast_scan",
                        "message": f"Scanning codebase for {package} API usages…"})

            def _run_ast_scan() -> tuple:
                scanner = ASTScanner()
                usages = scanner.find_api_usages(str(folder_path), package)
                contexts = scanner.find_api_usage_contexts(str(folder_path), package)
                return usages, contexts

            raw_usages, api_contexts = await asyncio.to_thread(_run_ast_scan)
            api_usages = _prefer_specific_api_usages(raw_usages)

            usage_count = sum(len(v) for v in api_usages.values()) if isinstance(api_usages, dict) else len(api_usages)
            file_count  = len(api_usages) if isinstance(api_usages, dict) else 0
            yield _sse({"event": "ast_done", "phase": "ast_scan",
                        "message": f"Found {usage_count} API usage(s) across {file_count} file(s)",
                        "usage_count": usage_count, "file_count": file_count})

            # ── Phase 2: Scout analysis ────────────────────────────────────
            yield _sse({"event": "phase", "phase": "scout",
                        "message": f"Fetching changelog and analyzing breaking changes for {package} {from_v} → {to_v}…"})

            scout = ScoutAgent()
            scout_output = await asyncio.to_thread(scout.run_sync, pkg_info_dict, api_usages, api_contexts)

            def _run_breaking_changes_scan() -> tuple:
                scanner = ASTScanner()
                return _scan_breaking_changes_with_review_fallback(
                    scanner, folder_path, scout_output, package, from_v, to_v, api_usages,
                )

            scout_output, ast_output = await asyncio.to_thread(_run_breaking_changes_scan)

            bc_count = len(scout_output.get("breaking_changes", []))
            yield _sse({"event": "scout_done", "phase": "scout",
                        "message": f"Identified {bc_count} breaking change(s)",
                        "breaking_changes_count": bc_count})

            # Emit individual breaking change summaries (up to 6)
            for bc in scout_output.get("breaking_changes", [])[:6]:
                old_api = str(bc.get("old_api", "") or "").strip()
                new_api = str(bc.get("new_api", "") or "").strip()
                desc    = str(bc.get("description", "") or "").strip()
                if old_api and new_api:
                    label = f"{old_api} → {new_api}"
                elif old_api:
                    label = old_api
                elif desc:
                    label = desc[:70]
                else:
                    continue
                yield _sse({
                    "event": "breaking_change",
                    "message": label[:80],
                    "old_api": old_api,
                    "new_api": new_api,
                    "change_type": str(bc.get("type", "") or "").strip(),
                    "description": desc,
                })

            # ── Dependency file diff ───────────────────────────────────────
            files_original: dict[str, str] = {}
            files_patched:  dict[str, str] = {}
            dep_relative = _relative_path(folder_path, pkg.file_path)
            dep_original, dep_patched = _dependency_preview_content(pkg.file_path, package, from_v, to_v)
            if dep_original != dep_patched:
                files_original[dep_relative] = dep_original
                files_patched[dep_relative]  = dep_patched
                yield _sse({"event": "info",
                            "message": f"Version pin: {package} {from_v} → {to_v} in {dep_relative}"})

            # ── Phase 3: Patch generation ──────────────────────────────────
            if ast_output.get("matches_by_file"):
                total_patch_files = len(ast_output["matches_by_file"])
                yield _sse({"event": "phase", "phase": "patch",
                            "message": f"Generating patches for {total_patch_files} file(s)…",
                            "total_files": total_patch_files})

                queue: asyncio.Queue = asyncio.Queue()

                async def on_file_progress(msg: dict):
                    await queue.put(msg)

                async def run_patch():
                    try:
                        patch_agent = PatchAgent(project_root=str(folder_path))
                        result = await patch_agent.preview(scout_output, ast_output,
                                                           on_file_progress=on_file_progress)
                        await patch_agent._close_router()
                        await queue.put({"event": "patch_complete", "result": result})
                    except Exception as exc:
                        await queue.put({"event": "error", "message": str(exc)})

                asyncio.create_task(run_patch())

                patch_result = None
                while True:
                    msg = await queue.get()
                    ev = msg.get("event", "")
                    if ev == "patch_complete":
                        patch_result = msg["result"]
                        break
                    if ev == "error":
                        yield _sse({"event": "error", "message": msg.get("message", "Patch failed")})
                        return
                    # forward patch_file_start / patch_file_done to client
                    yield _sse(msg)

                if patch_result:
                    for fp in patch_result.get("files", []):
                        if fp.get("status") != "success":
                            continue
                        rel = _relative_path(folder_path, fp.get("file", ""))
                        orig    = fp.get("original", "")
                        patched = fp.get("patched", orig)
                        if orig != patched:
                            files_original[rel] = orig
                            files_patched[rel]  = patched
                            diffs = list(difflib.ndiff(orig.splitlines(), patched.splitlines()))
                            adds  = sum(1 for ln in diffs if ln.startswith("+ "))
                            dels  = sum(1 for ln in diffs if ln.startswith("- "))
                            yield _sse({"event": "file_stats",
                                        "message": f"{rel}  +{adds}/−{dels}",
                                        "file": fp.get("file"),
                                        "additions": adds,
                                        "deletions": dels})
            else:
                yield _sse({"event": "info", "phase": "patch",
                            "message": "No source edits proposed. Check compatibility before applying."})

            # ── Store session and emit final result ────────────────────────
            session_id = f"preview_{uuid.uuid4().hex[:10]}"
            session = {
                "session_id":   session_id,
                "folder_path":  str(folder_path.resolve()),
                "package_info": pkg_info_dict,
                "files_original": files_original,
                "files_patched":  files_patched,
                "created_at": time.time(),
            }
            PREVIEW_SESSIONS[session_id] = session
            preview_resp = _preview_response(session)
            n_files = preview_resp["summary"]["total_files_changed"]
            n_add   = preview_resp["summary"]["total_additions"]
            n_del   = preview_resp["summary"]["total_deletions"]
            yield _sse({"event": "done",
                        "message": f"Preview ready — {n_files} file(s) changed  +{n_add} / −{n_del}",
                        "preview": preview_resp})

        except Exception as exc:
            logger.error(f"Preview stream error: {exc}")
            yield _sse({"event": "error", "message": str(exc)})

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

def _session(session_id):
    _cleanup_preview_sessions()
    session = PREVIEW_SESSIONS.get(session_id)
    if not session:
        raise HTTPException(404, "Preview expired. Generate a new preview.")
    return session


def _plan(session, decisions, incremental=False):
    edits, remaining, rejected = {}, {}, []
    for rel, original in session["files_original"].items():
        patched = session["files_patched"].get(rel, original)
        choice = decisions.get(rel, {})
        ids, decided, accepted = _selection_hunk_sets(original, patched, choice)
        if not ids:
            continue
        if accepted:
            chosen = patched if accepted == ids else _apply_partial_hunks(original, patched, accepted)
            edits[rel] = (original, chosen)
        elif decided or not incremental:
            rejected.append(rel)
        if incremental and ids - decided:
            # Both versions below are in original coordinates. Do not replay
            # accepted inserts on top of the copy already written to disk.
            base = edits.get(rel, (original, original))[1]
            target = _apply_partial_hunks(original, patched, accepted | (ids - decided))
            remaining[rel] = (base, target)
    return edits, remaining, rejected


def _record(session, edits, rejected):
    accepted = _session_set(session, "files_accepted")
    accepted.update(edits)
    declined = _session_set(session, "files_rejected")
    declined.update(rejected)
    declined.difference_update(accepted)
    manifest = Path(session["package_info"].get("file_path", "")).resolve()
    updated = any((Path(session["folder_path"]) / rel).resolve() == manifest for rel in accepted)
    return {"status": "success", "files_accepted": sorted(accepted),
            "files_rejected": sorted(declined), "checkpoint_id": session.get("checkpoint_id", ""),
            "dependency_file_updated": manifest.name if updated else ""}


@app.post("/check-selection")
def check_selection(req: ApplyPreviewRequest):
    with WRITE_LOCK:
        session = _session(req.session_id)
        edits, _, _ = _plan(session, req.decisions)
        if not edits:
            raise HTTPException(400, "Select a change to check.")
        root = Path(session["folder_path"])
        changes = {}
        for rel, (base, target) in edits.items():
            current = _safe_project_path(root, rel).read_text(encoding="utf-8")
            if current != base:
                raise HTTPException(409, f"{rel} changed. Request a fresh preview.")
            changes[rel] = target
        session.pop("checked_edits", None)
        attempt = session["attempt"] = uuid.uuid4().hex
        temp = _copy_project_to_temp(root, changes)
    try:
        report = ProjectChecker(str(temp)).run()
        with WRITE_LOCK:
            if session.get("attempt") == attempt and report["status"] in ("passed", "skipped"):
                session["checked_edits"] = edits
        return report
    finally:
        shutil.rmtree(temp.parent, ignore_errors=True)


@app.post("/apply")
def apply_preview(req: ApplyPreviewRequest):
    with WRITE_LOCK:
        session = _session(req.session_id)
        edits, _, rejected = _plan(session, req.decisions)
        root = Path(session["folder_path"])
        if req.strict:
            if not edits or session.get("checked_edits") != edits:
                raise HTTPException(409, "Run checks on this selection before applying.")
            for rel, (base, _) in edits.items():
                if _safe_project_path(root, rel).read_text(encoding="utf-8") != base:
                    raise HTTPException(409, f"{rel} changed. Request a fresh preview.")
        write_changes(session, edits)
        PREVIEW_SESSIONS.pop(req.session_id, None)
        result = _record(session, edits, rejected)
    # Never replace a reviewed change with an unseen repair after writing it.
    verification = (ProjectChecker(str(root)).run() if edits and req.run_checks else
                    {"status":"skipped","message":"No post-write checks requested.","commands":[]})
    return {**result, "verification": verification,
            "repair": {"status": "skipped", "attempts": [], "final_verification": verification}}


@app.post("/apply-selection")
def apply_preview_selection(req: ApplyPreviewSelectionRequest):
    with WRITE_LOCK:
        session = _session(req.session_id)
        edits, remaining, rejected = _plan(session, req.decisions, incremental=True)
        write_changes(session, edits)
        session.pop("attempt", None)
        session.pop("checked_edits", None)
        session["files_original"] = {k: pair[0] for k, pair in remaining.items()}
        session["files_patched"] = {k: pair[1] for k, pair in remaining.items()}
        session["created_at"] = time.time()
        preview = _preview_response(session)
        complete = not preview["files"]
        if complete:
            PREVIEW_SESSIONS.pop(req.session_id, None)
        return {**_record(session, edits, rejected), "complete": complete,
                "preview": None if complete else preview}

@app.delete("/preview/{session_id}")
def discard_preview(session_id: str):
    PREVIEW_SESSIONS.pop(session_id, None)
    return {"status": "discarded"}

# ------------------------------ Browse Directory --------------------------------------
def _open_native_dialog():
    try:
        # Try zenity (Linux)
        result = subprocess.run(
            ["zenity", "--file-selection", "--directory", "--title=Select Project Directory"],
            capture_output=True, text=True
        )
        if result.returncode == 0:
            return result.stdout.strip()
            
        # Fallback to kdialog if zenity fails or user cancels
        if result.returncode != 1:  # 1 usually means cancel in zenity
            result = subprocess.run(
                ["kdialog", "--getexistingdirectory"],
                capture_output=True, text=True
            )
            if result.returncode == 0:
                return result.stdout.strip()
    except Exception as e:
        logger.error(f"Error with native dialog: {e}")
    return ""

@app.get("/browse")
async def browse_directory():
    try:
        folder = await asyncio.to_thread(_open_native_dialog)
        return {"path": folder or ""}
    except Exception as e:
        logger.error(f"Error opening folder dialog: {e}")
        return {"path": ""}

# ------------------------------ Scan Dependencies Project -------------------------------
@app.get("/scan-stream")
async def scan_project_stream(folder_path: str):
    folder_path_obj = Path(folder_path).resolve()
    if not folder_path_obj.exists() or not folder_path_obj.is_dir():
        raise HTTPException(status_code=400, detail="Folder path does not exist or is not a directory")

    async def event_generator():
        try:
            # Phase 1: Scan
            yield f"data: {json.dumps({'phase': 'Scanning files', 'message': 'Finding manifests...'})}\n\n"
            scanner = ScannerAgent(str(folder_path_obj))
            
            # We run the scanner in a thread since it's synchronous
            scanner_output = await asyncio.to_thread(scanner.scan)
            
            total_packages = sum(len(f.get("packages", [])) for f in scanner_output)
            yield f"data: {json.dumps({'phase': 'Resolving versions', 'message': f'Found {total_packages} packages', 'total_packages': total_packages})}\n\n"
            
            queue = asyncio.Queue()
            async def progress_callback(msg):
                await queue.put(msg)
                
            async def run_watchdog():
                try:
                    watchdog = WatchdogAgent()
                    report = await watchdog.run(scanner_output, project_root=str(folder_path_obj), progress_callback=progress_callback)
                    await queue.put({"done": True, "report": report})
                except Exception as e:
                    await queue.put({"error": str(e)})
                
            task = asyncio.create_task(run_watchdog())
            
            while True:
                msg = await queue.get()
                if "error" in msg:
                    yield f"data: {json.dumps({'error': msg['error']})}\n\n"
                    break
                    
                if "done" in msg:
                    watchdog_report = msg["report"]
                    
                    counts = {"CRITICAL": 0, "HIGH": 0, "MEDIUM": 0, "LOW": 0, "UNPINNED": 0, "OK": 0}
                    for pkg in watchdog_report:
                        sev = pkg.get("severity", "OK")
                        counts[sev] = counts.get(sev, 0) + 1
                        
                    health_score = 100
                    if total_packages > 0:
                        score = (counts["OK"] * 100 + counts["LOW"] * 75 + counts["MEDIUM"] * 50 + counts["HIGH"] * 25 + counts["UNPINNED"] * 25 + counts["CRITICAL"] * 0)
                        health_score = int(score / total_packages)
                        
                    final_data = {
                        "phase": "Completed",
                        "folder_path": str(folder_path_obj),
                        "health_score": health_score,
                        "total_packages": total_packages,
                        "critical": counts["CRITICAL"],
                        "high": counts["HIGH"],
                        "medium": counts["MEDIUM"],
                        "low": counts["LOW"],
                        "unpinned": counts["UNPINNED"],
                        "ok": counts["OK"],
                        "packages": watchdog_report
                    }
                    yield f"data: {json.dumps(final_data)}\n\n"
                    break
                    
                yield f"data: {json.dumps(msg)}\n\n"
        except Exception as e:
            logger.error(f"Stream error: {e}")
            yield f"data: {json.dumps({'error': str(e)})}\n\n"
            
    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive"
        }
    )

# --------------------------------- Update Endpoint -----------------------------------
@app.post("/update", deprecated=True)
def update_package(req: UpdateRequest):
    raise HTTPException(410, "Use /preview-stream and review changes before /apply.")


@app.post("/rollback")
def rollback(req: RollbackRequest):
    return restore(req.folder_path, req.checkpoint_id)

# ----------------------- Batch Sandbox Check Helpers ----------------------------------

_SOURCE_EXTENSIONS = {
    ".py", ".js", ".ts", ".jsx", ".tsx", ".java", ".kt", ".kts",
    ".go", ".rs", ".cpp", ".c", ".h", ".cs", ".rb", ".php",
    ".scala", ".swift", ".m", ".mm",
}

def _filter_source_files(rel_paths: list[str]) -> list[str]:
    """Return only source-code file paths (exclude manifests like package.json, etc.)."""
    return [p for p in rel_paths if Path(p).suffix.lower() in _SOURCE_EXTENSIONS]


def _copy_project_to_temp(folder_path: Path, patched_files: dict[str, str]) -> Path:
    """Copy the project to a fresh temp directory and overlay patched file contents.

    Returns the path to the project root inside the temp directory.
    """
    tmp_parent = Path(tempfile.mkdtemp(prefix="depguard_batch_"))
    project_name = folder_path.name or "project"
    tmp_root = tmp_parent / project_name

    # Copy project tree (skip common noisy dirs)
    def _ignore(src: str, names: list[str]) -> list[str]:
        ignored = set()
        for n in names:
            if Path(src) / n == tmp_parent or (Path(src) / n).is_symlink() or n.startswith(".env") or n in {".git", "__pycache__", "node_modules", ".venv", "venv", ".mypy_cache", ".pytest_cache", "dist", "build"}:
                ignored.add(n)
        return list(ignored)

    try:
        shutil.copytree(str(folder_path), str(tmp_root), ignore=_ignore, symlinks=False)
        for rel_path, content in patched_files.items():
            target = _safe_project_path(tmp_root, rel_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
    except Exception:
        shutil.rmtree(tmp_parent, ignore_errors=True)
        raise
    return tmp_root


# ----------------------- Batch Sandbox Check Endpoint ---------------------------------

class BatchSandboxCheckRequest(BaseModel):
    folder_path: str
    session_ids: list[str] = []


@app.post("/batch-sandbox-check-stream")
async def batch_sandbox_check_stream(req: BatchSandboxCheckRequest):
    """Copy project + all session patches to temp dir, run checker+repair, update session patches.
    Called after all packages have been previewed in Update All mode, before user review."""
    async def event_generator():
        def _sse(payload: dict) -> str:
            return f"data: {json.dumps(payload)}\n\n"

        temp_parent = None
        try:
            folder_path = Path(req.folder_path)
            if not folder_path.exists() or not folder_path.is_dir():
                yield _sse({"event": "error", "message": "Folder path does not exist"})
                return

            # Collect all patches from all sessions.
            # Files touched by multiple sessions are merged with _apply_delta so the
            # sandbox sees the correct combined state (not just the last writer's version).
            merged_patches: dict[str, str] = {}
            file_to_sessions: dict[str, list[str]] = {}  # rel → [sid, ...] in order
            for sid in req.session_ids:
                s = PREVIEW_SESSIONS.get(sid)
                if not s or Path(s["folder_path"]).resolve() != folder_path.resolve():
                    yield _sse({"event":"error", "message":"Invalid preview. Regenerate changes."})
                    return
                for rel, content in s.get("files_patched", {}).items():
                    if rel not in merged_patches:
                        merged_patches[rel] = content
                        file_to_sessions[rel] = [sid]
                    else:
                        original_on_disk = _read_text_if_exists(folder_path / rel)
                        merged_patches[rel] = _apply_delta(original_on_disk, content, merged_patches[rel])
                        file_to_sessions[rel].append(sid)

            # For repair sync-back: map each file to its last touching session.
            # Only single-session files get synced back — multi-session files keep
            # their per-session patches intact so each session's diff stays clean.
            file_to_session: dict[str, str] = {
                rel: sids[-1] for rel, sids in file_to_sessions.items()
            }
            single_session_files: set[str] = {
                rel for rel, sids in file_to_sessions.items() if len(sids) == 1
            }

            if not merged_patches:
                yield _sse({"event": "done", "message": "No file changes to verify."})
                return

            yield _sse({"event": "phase", "phase": "verify",
                        "message": f"Sandbox-checking {len(merged_patches)} changed file(s) across all packages…"})

            temp_root = await asyncio.to_thread(_copy_project_to_temp, folder_path, merged_patches)
            temp_parent = temp_root.parent

            checker = ProjectChecker(str(temp_root), timeout_seconds=120)
            check_result = await asyncio.to_thread(checker.run)

            if check_result.get("status") == "skipped":
                yield _sse({"event":"verify_skipped", "message":"No checks ran. Review these changes manually."})
                yield _sse({"event":"done", "message":"Review pending. Changes are unverified."})
                return
            if check_result.get("status") == "passed":
                yield _sse({"event": "verify_done",
                            "message": "Sandbox checks passed — all proposed changes are clean."})
                yield _sse({"event": "done",
                            "message": "All changes verified. Review the diffs and apply when ready."})
                return

            failed_cmds = [c["name"] for c in check_result.get("commands", []) if c.get("status") == "failed"]
            yield _sse({"event": "verify_fail",
                        "message": f"Checks failed ({', '.join(failed_cmds)}) — running auto-repair on sandbox…"})

            if not _env_bool("DEPGUARD_AUTO_REPAIR", False) or len(single_session_files) != len(merged_patches):
                yield _sse({"event": "done",
                            "message": "Repair unavailable or overlapping files. Review the failed checks."})
                return

            yield _sse({"event": "phase", "phase": "repair", "message": "Repair Agent reading errors…"})
            max_attempts = max(1, _env_int("DEPGUARD_REPAIR_MAX_ATTEMPTS", 1))
            repair_agent = RepairAgent(str(temp_root))
            temp_changed = [str(temp_root / f) for f in _filter_source_files(list(merged_patches.keys()))]

            repaired = False
            repair_report: dict = {}
            for attempt_num in range(1, max_attempts + 1):
                yield _sse({"event": "repair_attempt",
                            "message": f"Repair attempt {attempt_num}/{max_attempts}…",
                            "attempt": attempt_num})
                repair_report = await asyncio.to_thread(repair_agent.repair_sync, check_result, temp_changed)
                check_result = await asyncio.to_thread(checker.run)
                if check_result.get("status") == "passed":
                    repaired = True
                    break
                if repair_report.get("status") not in {"success", "partial"}:
                    break

            # Sync repaired file contents back into sessions so the diff the user reviews
            # reflects any fixes.  Only update single-session files — multi-session files
            # keep their individual patches so each session's diff stays focused on its
            # own changes (delta application in apply_preview handles merging at write time).
            for rel_path, sid in file_to_session.items():
                if rel_path not in single_session_files:
                    continue
                s = PREVIEW_SESSIONS.get(sid)
                if not s or not repaired:
                    continue
                repaired_file = temp_root / rel_path
                if repaired_file.exists():
                    try:
                        s["files_patched"][rel_path] = repaired_file.read_text(encoding="utf-8")
                    except OSError:
                        pass

            if repaired:
                yield _sse({"event": "repair_done",
                            "message": "Repair succeeded — diffs updated with fixes.",
                            "previews": [_preview_response(PREVIEW_SESSIONS[sid]) for sid in req.session_ids],
                            "files_repaired": repair_report.get("files_repaired", [])})
                yield _sse({"event": "done",
                            "message": "All changes verified and repaired. Review the diffs and apply when ready."})
            else:
                yield _sse({"event": "repair_fail",
                            "message": "Repair could not resolve all issues — review diffs carefully."})
                yield _sse({"event": "done",
                            "message": "Some issues remain after repair. Review the diffs carefully before applying."})

        except Exception as exc:
            logger.error("batch-sandbox-check-stream error: %s", exc)
            yield _sse({"event": "error", "message": str(exc)})
        finally:
            if temp_parent:
                shutil.rmtree(str(temp_parent), ignore_errors=True)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
