"""Disposable, offline migration exercise. No package install or model call."""
import tempfile
import time
from pathlib import Path
from threading import RLock
from uuid import uuid4
from fastapi import HTTPException
from agents.scanner import ScannerAgent
from agents.watchdog import WatchdogAgent

# Invented package versions and review data, deliberately separate from live results.
VERSIONS = {
    "parcelkit": ("1.8.2", "2.0.0"), "marina-auth": ("3.2.1", "4.1.0"),
    "quay-cache": ("1.2.0", "1.4.0"), "tide-log": ("2.3.0", "2.5.1"),
    "cove-http": ("0.8.2", "0.8.5"), "wharf-cli": ("1.5.6", "1.5.7"),
    "harbor-db": ("2.8.1", "2.8.1"), "jetty-env": ("1.2.0", "1.2.0"),
    "lighthouse-id": ("3.0.0", "3.0.0"), "pier-core": ("1.0.3", "1.0.3"),
    "port-config": ("4.1.0", "4.1.0"), "wake-json": ("2.4.1", "2.4.1"),
}

OLD = '''from parcelkit import estimate


def shipping_quote(order):
    """Return the shipping fee in cents."""
    fee = estimate(order["weight"], order["zone"])
    return {"currency": "USD", "amount": fee}
'''
NEW = '''from parcelkit import quote


def shipping_quote(order):
    """Return the shipping fee in cents."""
    rate = quote(grams=order["weight"], zone=order["zone"])
    return {"currency": "USD", "amount": rate.cents}
'''
STUB = '''"""Local stand-in for two incompatible versions. Never installed."""
from pathlib import Path
from collections import namedtuple

pins = Path(__file__).with_name("requirements.txt").read_text()
if "parcelkit==2.0.0" in pins:
    Rate = namedtuple("Rate", "cents")
    def quote(*, grams, zone):
        return Rate(grams * zone)
else:
    def estimate(weight, zone):
        return weight * zone
'''
TEST = '''from shipping import shipping_quote

def test_local_delivery():
    assert shipping_quote({"weight": 125, "zone": 1}) == {"currency": "USD", "amount": 125}

def test_international_delivery():
    assert shipping_quote({"weight": 200, "zone": 3})["amount"] == 600
'''
_samples = {}
_lock = RLock()


def create():
    with _lock:
        for name, (handle, started) in list(_samples.items()):
            if time.monotonic() - started > 3600:
                handle.cleanup()
                del _samples[name]
        if len(_samples) >= 50:
            raise HTTPException(429, "Too many sample projects. Restart the local server.")
        handle = tempfile.TemporaryDirectory(prefix="depguard-sample-")
        root = Path(handle.name).resolve() / "harbor-api"
        (root / "tests").mkdir(parents=True)
        (root / "requirements.txt").write_text(''.join(f"{k}=={v[0]}\n" for k,v in VERSIONS.items()))
        (root / "shipping.py").write_text(OLD)
        (root / "parcelkit.py").write_text(STUB)
        (root / "tests" / "test_shipping.py").write_text(TEST)
        _samples[str(root)] = handle, time.monotonic()
        return report(str(root))


def is_sample(folder):
    return str(Path(folder).resolve()) in _samples


def report(folder):
    root = Path(folder).resolve()
    if not is_sample(root):
        raise HTTPException(404, "Sample expired. Open a new example.")
    packages = []
    for manifest in ScannerAgent(str(root)).scan():
        for item in manifest["packages"]:
            name, current = item["name"], item["version"]
            latest = VERSIONS[name][1]
            packages.append(dict(name=name, current_version=current, latest_version=latest,
                file_path=manifest["file_path"], ecosystem="pip", cves=[],
                severity=WatchdogAgent()._classify_severity(current, latest, [])))
    return {"folder_path": str(root), "packages": packages, "sample": True}


def preview(folder, package):
    root = Path(folder).resolve()
    info = next((p for p in report(folder)["packages"] if p["name"] == package), None)
    if not info or info["current_version"] == info["latest_version"]:
        raise HTTPException(400, "No sample update for this dependency.")
    original, patched = {}, {}
    if package == "parcelkit" and (root / "shipping.py").read_text() != NEW:
        original["shipping.py"] = (root / "shipping.py").read_text()
        patched["shipping.py"] = NEW
    pin = "requirements.txt"
    original[pin] = (root / pin).read_text()
    patched[pin] = original[pin].replace(f"{package}=={info['current_version']}\n",
                                         f"{package}=={info['latest_version']}\n")
    return dict(session_id=uuid4().hex, folder_path=str(root), package_info=info,
                files_original=original, files_patched=patched, created_at=time.time())
