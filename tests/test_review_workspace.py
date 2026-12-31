import asyncio
import json
import time
from pathlib import Path

import pytest
from fastapi import HTTPException

from api import main as api
from api.changes import merge, write_changes, restore


def test_offsets_and_conflicts():
    assert merge("a\nb\nc\n", "a\nb\nC\n", "prefix\na\nb\nc\n") == "prefix\na\nb\nC\n"
    assert merge("a\nb\nc\n", "a\nb\nC\n", "b\nc\n") == "b\nC\n"
    with pytest.raises(HTTPException, match="Overlapping"):
        merge("a\n", "b\n", "c\n")
    with pytest.raises(HTTPException):
        merge("a\n", "b\na\n", "c\na\n")


@pytest.mark.parametrize("insert", [True, False])
@pytest.mark.parametrize("accept_last", [True, False])
def test_partial_hunks_do_not_replay(tmp_path, insert, accept_last):
    text = "".join(f"line{i}\n" for i in range(20))
    original = text if insert else "old\n" + text
    updated = ("new\n" if insert else "") + text
    final = updated.replace("line19", "last")
    path = tmp_path / "notes"
    path.write_text(original)
    api.PREVIEW_SESSIONS["partial"] = {
        "session_id":"partial", "folder_path":str(tmp_path), "created_at":time.time(),
        "package_info":{}, "files_original":{"notes":original}, "files_patched":{"notes":final},
    }
    def decide(choice):
        return api.apply_preview_selection(api.ApplyPreviewSelectionRequest(
            session_id="partial", decisions={"notes":{"hunks":{"hunk_001":choice}}}))
    first = decide("accept")
    assert path.read_text() == updated
    assert len(first["preview"]["files"][0]["hunks"]) == 1
    last = decide("accept" if accept_last else "reject")
    assert last["complete"]
    assert path.read_text() == (final if accept_last else updated)
    restore(tmp_path, last["checkpoint_id"])
    assert path.read_text() == original


def test_undo_respects_manual_changes(tmp_path):
    session = {"folder_path":str(tmp_path)}
    target = tmp_path / "file.txt"
    other = tmp_path / "untouched"
    target.write_bytes(b"first\r\n")
    write_changes(session, {"file.txt":("first\n", "last\n")})
    assert target.read_bytes() == b"last\r\n"
    other.write_text("local")
    target.write_text("hand-edited")
    with pytest.raises(HTTPException):
        restore(tmp_path, session["checkpoint_id"])
    assert target.read_text() == "hand-edited" and other.read_text() == "local"


def test_no_partial_write_on_conflict(tmp_path):
    for name in ('a','b'):
        (tmp_path / name).write_text(name)
    with pytest.raises(HTTPException):
        write_changes({"folder_path":str(tmp_path)}, {"a":("a","new"), "b":("old","changed")})
    assert (tmp_path / "a").read_text() == "a"


def test_skipped_not_reported_as_success(tmp_path):
    (tmp_path / "package.json").write_text('{"scripts":{}}')
    api.PREVIEW_SESSIONS['empty'] = dict(folder_path=str(tmp_path),files_patched={"app.js":"const x=2;"})
    async def read():
        result = await api.batch_sandbox_check_stream(api.BatchSandboxCheckRequest(
            folder_path=str(tmp_path), session_ids=['empty']))
        return [json.loads(x[6:])["event"] async for x in result.body_iterator]
    assert asyncio.run(read()) == ["phase","verify_skipped","done"]
    api.PREVIEW_SESSIONS.pop("empty")


def test_sample_checks_real_selected_contents_then_undo():
    data = api.open_sample()
    root = Path(data["folder_path"])
    preview = api.sample_preview(api.UpdateRequest(folder_path=str(root),package_info=data["packages"][0]))
    req = api.ApplyPreviewRequest(session_id=preview["session_id"], strict=True, run_checks=False,
        decisions={"requirements.txt":{"file_decision":"accept"}})
    assert api.check_selection(req)["status"] == "failed"
    req.decisions["shipping.py"] = {"file_decision":"accept"}
    assert api.check_selection(req)["status"] == "passed"
    assert (root/"shipping.py").read_text() == api.sample.OLD
    result = api.apply_preview(req)
    assert (root/"shipping.py").read_text() == api.sample.NEW
    restore(root,result["checkpoint_id"])
    assert (root/"shipping.py").read_text() == api.sample.OLD


def test_version_prefixes(tmp_path):
    path = tmp_path/"requirements.txt"
    path.write_text("app==1.0\napp-extra==1.0\napp==1.0.1\n")
    assert api._dependency_preview_content(str(path),"app","1.0","2.0")[1] == "app==2.0\napp-extra==1.0\napp==1.0.1\n"


def test_strict_review_rejects_unchecked_or_different_selection():
    data = api.open_sample()
    root = Path(data["folder_path"])
    preview = api.sample_preview(api.UpdateRequest(folder_path=str(root), package_info=data["packages"][0]))
    req = api.ApplyPreviewRequest(
        session_id=preview["session_id"], strict=True, run_checks=False,
        decisions={name: {"file_decision": "accept"} for name in ["shipping.py", "requirements.txt"]},
    )
    with pytest.raises(HTTPException, match="Run checks"):
        api.apply_preview(req)
    assert api.check_selection(req)["status"] == "passed"
    del req.decisions["shipping.py"]
    with pytest.raises(HTTPException, match="Run checks"):
        api.apply_preview(req)
    assert (root / "shipping.py").read_text() == api.sample.OLD
    api.discard_preview(req.session_id)


def test_temp_tree_skips_environment_and_symlinks(tmp_path):
    import shutil

    (tmp_path / ".env").write_text("ignored")
    (tmp_path / "link").symlink_to(tmp_path / ".env")
    (tmp_path / "source.py").write_text("old")
    copy = api._copy_project_to_temp(tmp_path, {"source.py": "new"})
    try:
        assert {p.name for p in copy.iterdir()} == {"source.py"}
        assert (copy / "source.py").read_text() == "new"
        assert (tmp_path / "source.py").read_text() == "old"
    finally:
        shutil.rmtree(copy.parent)


@pytest.mark.parametrize("filename,before,after,version", [
    ("requirements.txt", "# app==1.2\napp==1.2  # pin\n", "# app==1.2\napp==2.0  # pin\n", "1.2"),
    ("package.json", '{"dependencies":{"app":"^1.2","app-lib":"1.2"}}',
     '{"dependencies":{"app":"^2.0","app-lib":"1.2"}}', "^1.2"),
])
def test_manifest_preview_is_local_and_read_only(tmp_path, filename, before, after, version):
    path = tmp_path / filename
    path.write_text(before)
    preview = api.preview_manifest(api.UpdateRequest(folder_path=str(tmp_path), package_info=dict(
        name="app", current_version=version, latest_version="2.0", ecosystem="npm", file_path=str(path),
    )))
    assert path.read_text() == before
    assert api.PREVIEW_SESSIONS[preview["session_id"]]["files_patched"] == {filename: after}
    api.discard_preview(preview["session_id"])
