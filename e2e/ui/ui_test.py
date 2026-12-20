from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    b = p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
    pg = b.new_page(viewport={"width": 800, "height": 900})
    errs = []
    pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto("http://127.0.0.1:8765/")
    pg.wait_for_selector("#astart", timeout=10000)
    pg.fill("#areq", "My TV and a lamp are offline")
    pg.click("#astart")
    pg.wait_for_selector("#aplan", timeout=20000)
    pg.locator("#agent").screenshot(path="plan.png")
    txt = pg.inner_text("#agent")
    assert "Approve plan" in txt and "light.dylan_s_lamp" in txt and "Needs you" in txt, txt[:500]
    pg.click("#aplan")
    pg.wait_for_function("document.querySelector('#agent').innerText.includes('Finished')", timeout=30000)
    pg.locator("#agent").screenshot(path="done.png")
    txt = pg.inner_text("#agent")
    print("after:", [l for l in txt.splitlines() if l.startswith(("✓", "✗", "↺", "–"))])
    assert pg.locator("[data-undo]").count() >= 1
    pg.locator("[data-undo]").first.click()
    pg.wait_for_function("document.querySelector('#agent').innerText.includes('undone by the owner')", timeout=10000)
    # chat
    pg.fill("#areq", "Why is Dylan's lamp dead?")
    pg.click("#achat")
    pg.wait_for_function("document.querySelector('#agent').innerText.includes('unavailable for 20 days')", timeout=20000)
    pg.locator("#agent").screenshot(path="chat.png")
    print("page errors:", errs)
    b.close()
