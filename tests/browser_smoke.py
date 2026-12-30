"""Optional smoke test. Use a Python with Playwright and installed Chrome."""
import os
import sys
import time
import subprocess
from tempfile import TemporaryDirectory
from pathlib import Path
from urllib.request import urlopen
from playwright.sync_api import sync_playwright

base = Path(__file__).resolve().parents[1]
os.chdir(base)
runtime = base / "runtime"
runtime.mkdir(exist_ok=True)
port = 18763
url = f"http://127.0.0.1:{port}"
code = """
import uvicorn
from pathlib import Path
from pilot.api import create_app
from pilot.store import Store
import os
os.environ['PILOT_MODEL'] = os.environ['PILOT_EMBED_MODEL'] = ''
uvicorn.run(create_app(Store(Path(os.environ['PILOT_TEST_DIR'])/'test.db')),host='127.0.0.1',port=18763,log_level='warning')
"""
python = base / ".venv/Scripts/python.exe"
temp = TemporaryDirectory(dir=runtime)
process = subprocess.Popen([str(python) if python.exists() else sys.executable, "-c", code],
                           env={**os.environ, "PILOT_TEST_DIR": temp.name})
try:
    for _ in range(80):
        if process.poll() is not None:
            raise RuntimeError("Test server did not start")
        try:
            urlopen(url, timeout=2).close()
            break
        except OSError:
            time.sleep(.3)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.set_default_timeout(5000)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.on("console",lambda msg: print(msg.type, msg.text[:350]) if msg.type in ("warning","error") else None)
        page.goto(url)
        page.locator(".agenda").first.wait_for()
        page.screenshot(path=runtime/"desktop.png")
        page.locator(".examples button").first.click()
        page.locator(".proposal").wait_for()
        page.screenshot(path=runtime/"coordination.png")
        assert page.locator(".trace .line").count() >= 10
        assert "Coordination Agent" in page.locator(".trace").inner_text()
        assert "协调" in page.locator(".plan-steps").inner_text()
        page.get_by_text("换个时间", exact=True).click()
        page.locator(".proposal").nth(1).wait_for()
        assert "11:00" in page.locator(".move").last.inner_text()
        page.get_by_text("确认改期",exact=True).click()
        page.get_by_text("已执行",exact=True).wait_for()
        assert "11:00" in page.locator(".schedule").inner_text()
        page.reload()
        page.locator(".recents button").first.click()
        page.get_by_text("已执行",exact=True).wait_for()
        page.get_by_text("长期记忆",exact=True).first.click()
        page.get_by_label("偏好").fill("周六保留绘画时间")
        page.get_by_text("保存",exact=True).click()
        page.get_by_text("周六保留绘画时间").wait_for()
        page.locator(".new").click()
        page.get_by_label("输入消息").fill("导师最近布置的实验什么时候交？如果还没记，帮我加到待办")
        page.get_by_label("发送", exact=True).click()
        page.get_by_text("确认加入待办", exact=True).wait_for()
        assert "校园导航最短路径实验报告" in page.locator(".proposal").inner_text()
        page.get_by_text("确认加入待办", exact=True).click()
        page.get_by_text("已执行", exact=True).wait_for()
        page.locator(".new").click()
        page.get_by_label("输入消息").fill("明天通知里的组会和那天的课、实习会议冲突吗？")
        page.get_by_label("发送", exact=True).click()
        page.locator(".pending-run .choice").nth(1).wait_for()
        page.reload()
        page.locator(".pending-run .choice").nth(1).click()
        page.locator(".assistant .bubble").filter(has_text="课题组组会").wait_for()
        assert page.locator(".plan-steps .success").count() == 4
        assert not page.locator(".pending-run").count()
        page.locator(".new").click()
        page.set_viewport_size({"width":390, "height":844})
        page.screenshot(path=runtime/"mobile.png")
        page.get_by_text("查询课表",exact=True).click()
        page.locator(".inspect").click()
        assert "read_courses" in page.locator(".trace").inner_text()
        assert "read_work" not in page.locator(".trace").inner_text()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        assert not errors, errors
        print("Browser flow OK")
        browser.close()
finally:
    process.terminate()
    process.wait(timeout=10)
    temp.cleanup()
