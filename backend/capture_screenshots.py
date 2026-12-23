import asyncio
import os
from pathlib import Path
from playwright.async_api import async_playwright

# TW-491-Übergang (entfernen ab 2027-03-31): THREADWEAVER_SCREENSHOT_DIR als Rückfall.
SCREENSHOT_DIR = (
    os.getenv("KIKOKON_SCREENSHOT_DIR")
    or os.getenv("THREADWEAVER_SCREENSHOT_DIR")
    or str(Path(__file__).resolve().parent.parent / "docs" / "screenshots" / "kikokon")
)

async def capture_all():
    os.makedirs(SCREENSHOT_DIR, exist_ok=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context(viewport={"width": 1400, "height": 900})
        page = await context.new_page()

        # 1. Dashboard
        print("Capturing 01_dashboard.png...")
        await page.goto("http://localhost:3000/", wait_until="networkidle")
        await page.wait_for_timeout(2000)
        await page.screenshot(path=os.path.join(SCREENSHOT_DIR, "01_dashboard.png"))

        # 2. Projects & Threads
        print("Capturing 02_projects.png...")
        await page.goto("http://localhost:3000/projects", wait_until="networkidle")
        await page.wait_for_timeout(2000)
        await page.screenshot(path=os.path.join(SCREENSHOT_DIR, "02_projects.png"))

        # 3. Tasks & Backlog
        print("Capturing 03_tasks.png...")
        await page.goto("http://localhost:3000/tasks", wait_until="networkidle")
        await page.wait_for_timeout(2000)
        await page.screenshot(path=os.path.join(SCREENSHOT_DIR, "03_tasks.png"))

        # 4. Compliance & DSGVO
        print("Capturing 04_compliance.png...")
        await page.goto("http://localhost:3000/compliance", wait_until="networkidle")
        await page.wait_for_timeout(2000)
        await page.screenshot(path=os.path.join(SCREENSHOT_DIR, "04_compliance.png"))

        # 5. Service Desk & BMC Helix
        print("Capturing 05_servicedesk.png...")
        await page.goto("http://localhost:3000/servicedesk", wait_until="networkidle")
        await page.wait_for_timeout(2000)
        await page.screenshot(path=os.path.join(SCREENSHOT_DIR, "05_servicedesk.png"))

        await browser.close()
        print("All screenshots successfully captured!")

if __name__ == "__main__":
    asyncio.run(capture_all())
