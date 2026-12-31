"""Drive a real Chromium review. Optional documentation capture requires FFmpeg."""
import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

MEDIA = Path(__file__).resolve().parents[1] / "docs" / "media"
FPS = 12

# These two overlays annotate the recording only. All application content
# comes from the served build, including the diff, test results and undo.
OVERLAYS = """
const bar = document.createElement("div");
bar.id = "captions";
bar.style.cssText = 'position:fixed;inset:auto 0 0;height:88px;background:#0e1d22;display:flex;align-items:center;padding:0 52px;z-index:9998;pointer-events:none;font:500 21px "Geist Variable",sans-serif;color:white;border-top:1px solid #2c464a';
bar.innerHTML = '<span style="width:210px;color:#65e4be;font-size:15px;font-weight:650;letter-spacing:1.3px"></span><span></span>';
const pointer = document.createElement("div");
pointer.id = "pointer";
pointer.style.cssText = 'position:fixed;left:0;top:0;display:none;z-index:9999;border-radius:50%;pointer-events:none;filter:drop-shadow(0 1px 1px #11232670);';
pointer.innerHTML = '<svg width="28" height="32" viewBox="0 0 28 32"><path fill="#102127" stroke="white" stroke-width="2" stroke-linejoin="round" d="M2 2L4 27L11 20L16 30L21 27L16 18L26 17Z"/></svg>';
document.body.append(bar, pointer);
"""


class Tour:
    def __init__(self, page, record):
        self.page = page
        self.encoder = None
        self.x, self.y = 970, 589
        if record:
            MEDIA.mkdir(parents=True, exist_ok=True)
            page.evaluate(OVERLAYS)
            page.add_style_tag(content=".rail {height:calc(100dvh - 88px)}")
            self.encoder = subprocess.Popen([
                "ffmpeg", "-loglevel", "error", "-y", "-f", "image2pipe",
                "-framerate", str(FPS), "-vcodec", "mjpeg", "-i", "-",
                "-c:v", "libx264", "-threads", "4", "-preset", "veryfast",
                "-crf", "15", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                str(MEDIA / "demo.mp4"),
            ], stdin=subprocess.PIPE)

    def hold(self, seconds):
        if self.encoder:
            frame = self.page.screenshot(type="jpeg", quality=96)
            for _ in range(round(FPS * seconds)):
                self.encoder.stdin.write(frame)

    def caption(self, section, text, seconds):
        if self.encoder:
            self.page.locator("#captions span").evaluate_all(
                "(els,words) => els.forEach((el,i)=>el.textContent=words[i])", [section, text])
            self.hold(seconds)

    def image(self, filename):
        if self.encoder:
            self.page.screenshot(
                path=MEDIA / filename, clip={"x": 0, "y": 0, "width": 1440, "height": 900},
                style="#pointer, #captions { visibility:hidden !important }",
            )

    def click(self, target):
        if isinstance(target, str):
            target = self.page.get_by_text(target, exact=True)
        expect(target).to_be_enabled()
        if self.encoder:
            box = target.bounding_box()
            x = box["x"] + box["width"] * .5
            y = box["y"] + box["height"] * .5
            assert 0 < y < 890
            for i in range(1, 10):
                t = (i / 9) ** 2 * (3 - 2 * i / 9)
                px, py = self.x + t * (x - self.x), self.y + t * (y - self.y)
                self.page.mouse.move(px, py)
                self.page.locator("#pointer").evaluate(
                    "(e,xy)=>Object.assign(e.style,{display:'block',left:xy[0]+'px',top:xy[1]+'px'})",
                    [px - 2, py - 2])
                self.hold(1 / FPS)
            self.x, self.y = x, y
            self.page.locator("#pointer").evaluate(
                "e=>e.style.boxShadow='0 0 0 5px #31d4aa99'")
            self.hold(.17)
            self.page.locator("#pointer").evaluate("e=>e.style.boxShadow='none'")
        target.click()

    def finish(self):
        if self.encoder:
            self.encoder.stdin.close()
            if self.encoder.wait():
                raise RuntimeError("Video encoding failed")
            self.page.locator("#pointer,#captions").evaluate_all("els=>els.forEach(el=>el.remove())")


def workflow(page, tour):
    updates = page.locator(".filters button").filter(has_text="Updates")
    shipping = page.get_by_label("Include shipping.py line 1")
    apply = page.get_by_text("Apply selected", exact=True)
    tour.image("open.png")
    tour.caption("01   /   OPEN", "Try a migration in a disposable Python project. No model key required.", 3)
    tour.click("Try sample project")
    expect(updates).to_contain_text("6")
    tour.caption("02   /   INSPECT", "The scanner finds 12 dependencies. Six have updates in this offline example.", 3.5)
    tour.click(updates)
    expect(page.locator(".filters [aria-pressed=true]")).to_contain_text("Updates")
    tour.image("inventory.png")
    tour.caption("02   /   INSPECT", "Parcelkit 2.0 changes how the shipping service calculates a fee.", 3)
    tour.click("Preview update")
    expect(shipping).to_be_checked()
    tour.caption("03   /   REVIEW", "The preview pairs a version bump with a change to the Python call site.", 3.5)
    tour.click(shipping)
    expect(page.get_by_text("1 of 2 changes selected")).to_be_visible()
    tour.caption("04   /   TEST", "What happens if we change only requirements.txt?", 2.5)
    tour.click("Run checks")
    tour.hold(.7)
    expect(page.get_by_text("Checks failed")).to_be_visible()
    expect(apply).to_be_disabled()
    expect(page.locator(".outcome")).to_contain_text("estimate")
    tour.caption("04   /   TEST", "Pytest catches a broken import. The new API no longer exports estimate.", 4)
    tour.click(shipping)
    expect(page.locator(".outcome")).to_have_count(0)
    expect(apply).to_be_disabled()
    tour.caption("05   /   FIX", "Include shipping.py to call quote() and read the amount from rate.cents.", 3.5)
    tour.click("Run checks")
    tour.hold(.7)
    expect(page.get_by_text("Checks passed")).to_be_visible()
    expect(page.locator(".outcome")).to_contain_text("2 passed")
    tour.image("review.png")
    tour.caption("05   /   FIX", "Both tests pass on a temporary copy with the selected edits.", 3)
    tour.click("Apply selected")
    tour.caption("06   /   APPLY", "Review the confirmation before writing either file.", 2.5)
    tour.click("Confirm write")
    expect(updates).to_contain_text("5")
    expect(page.get_by_text("Undo changes")).to_be_enabled()
    tour.caption("06   /   APPLY", "Two files changed in the sample project. Five updates remain.", 3.5)
    tour.click("Undo changes")
    expect(updates).to_contain_text("6")
    expect(page.get_by_text("Restored the previous files.")).to_be_visible()
    tour.caption("07   /   UNDO", "Undo restores the two original files. Parcelkit is back at 1.8.2.", 4)


def additional_checks(page):
    page.get_by_role("searchbox").fill("missing-pkg")
    page.get_by_text("Clear filters").click()
    page.get_by_text("Preview update").click()
    page.get_by_text("Deselect all").click()
    expect(page.get_by_text("Run checks")).to_be_disabled()
    page.get_by_text("Select all").click()
    for width in (360, 390, 768, 1024, 1280):
        page.set_viewport_size({"width": width, "height": 840})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
    page.get_by_text("Discard preview").click()
    page.get_by_text("Switch project").click()
    with tempfile.TemporaryDirectory() as folder:
        page.locator("#path").fill(folder)
        page.get_by_text("Scan project", exact=True).click()
        expect(page.get_by_text("No supported dependencies found.")).to_be_visible()
        # Supply a fixed registry report for this extra case. The resulting
        # manifest preview, check and write all go to the real local API.
        path = Path(folder) / "requirements.txt"
        path.write_text("fixture==1.0\n")
        report = dict(
            phase="Completed", folder_path=folder,
            packages=[dict(name="fixture", current_version="1.0", latest_version="2.0",
                           file_path=str(path), ecosystem="pip", severity="HIGH", cves=[])],
        )
        page.route("**/api/scan-stream?*", lambda route: route.fulfill(
            status=200, content_type="text/event-stream", body="data: " + json.dumps(report) + "\n\n"))
        page.get_by_text("Rescan", exact=True).click()
        page.get_by_text("Preview manifest").click()
        run = page.get_by_text("Run checks")
        expect(run).to_be_disabled()
        page.get_by_label("I trust this project", exact=False).check()
        run.click()
        expect(page.get_by_text("Checks passed")).to_be_visible()
        assert path.read_text() == "fixture==1.0\n"
        page.get_by_text("Apply selected").click()
        page.get_by_text("Confirm write").click()
        undo = page.get_by_text("Undo changes")
        expect(undo).to_be_enabled()
        assert path.read_text() == "fixture==2.0\n"
        undo.click()
        expect(page.get_by_text("Restored the previous files.")).to_be_visible()
        assert path.read_text() == "fixture==1.0\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record", action="store_true", help="Refresh docs/media from the running app")
    args = parser.parse_args()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
        page = browser.new_page(viewport={"width": 1440, "height": 988 if args.record else 900})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        expect.set_options(timeout=20000)
        page.goto("http://127.0.0.1:5173", wait_until="networkidle")
        tour = Tour(page, args.record)
        try:
            workflow(page, tour)
        finally:
            tour.finish()
        additional_checks(page)
        assert not errors, errors
        browser.close()
        print("Passed review, failed and passed checks, apply, undo, responsive layout and local scan.")
