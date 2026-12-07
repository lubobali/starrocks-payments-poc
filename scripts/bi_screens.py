#!/usr/bin/env python3
"""Screenshots of the Superset dashboards and a browser check (card 9.3). No API cost.

    make bi-screens    (after make bi-setup; Playwright with a pinned version, headless Chromium)

1. Logs in through Superset's login page as finance_demo, agent_0054 (Sofia) and agent_0121 (Zoe)
   and saves each one's dashboard to docs/images/ (fictional data). No chart may show an error or
   a warning icon, and viewers see the Dashboards menu only.
2. HTML probe: a throwaway chart whose only value is a merchant name holding HTML and a script
   (like the planted names of card 4.3). Opened in the browser as the admin, the script must not
   run and no <img> may appear. The probe chart and dataset are deleted after.
Exit 0 only if every page loaded its charts and the probe stayed text.
"""

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.superset_api import BASE, Superset, logins  # noqa: E402

IMAGES = ROOT / "docs" / "images"
SHOTS = [
    ("finance_demo", "month-end-close", "superset-month-end-close.png"),
    ("agent_0054", "my-home", "superset-my-home-sofia.png"),
    ("agent_0121", "my-home", "superset-my-home-zoe.png"),
]
WARNING_ICON = (
    ".dashboard-component-chart-holder [aria-label*='warning'], "
    ".dashboard-component-chart-holder .anticon-warning"
)
PROBE_NAME = "pp_html_probe"
PROBE_SQL = (
    'SELECT \'Probe <b>Bold</b> <img src=x onerror="window.__pp_xss=1"> '
    "<script>window.__pp_xss=2</script>' AS merchant_name, 1 AS n"
)


def login(page, user: str, password: str) -> None:
    page.goto(f"{BASE}/login/")
    page.fill("input[name=username], #username", user)
    page.fill("input[name=password], #password", password)
    page.click("button[type=submit], input[type=submit]")
    page.wait_for_url(lambda url: "/login" not in url, timeout=30000)


def wait_for_charts(page) -> int:
    page.wait_for_selector(".dashboard-component-chart-holder", timeout=60000)
    page.wait_for_load_state("networkidle", timeout=60000)
    page.wait_for_timeout(2500)  # chart animations
    return page.locator(".dashboard-component-chart-holder").count()


def probe(browser, admin_pw: str) -> bool:
    api = Superset("pp_bi_admin")
    db_id = api.find("database", "database_name", "PennyPerfect StarRocks")[0]["id"]
    for old in api.find("dataset", "table_name", PROBE_NAME):
        api.call("DELETE", f"/api/v1/dataset/{old['id']}")
    ds = api.call(
        "POST",
        "/api/v1/dataset/",
        {"database": db_id, "schema": "pp_secure", "table_name": PROBE_NAME, "sql": PROBE_SQL},
    )["id"]
    form = {
        "datasource": f"{ds}__table",
        "viz_type": "table",
        "query_mode": "raw",
        "all_columns": ["merchant_name"],
        "row_limit": 10,
        "allow_render_html": False,
    }
    chart = api.call(
        "POST",
        "/api/v1/chart/",
        {
            "slice_name": PROBE_NAME,
            "viz_type": "table",
            "datasource_id": ds,
            "datasource_type": "table",
            "params": json.dumps(form),
        },
    )["id"]
    try:
        page = browser.new_page()
        login(page, "pp_bi_admin", admin_pw)
        page.goto(f"{BASE}/explore/?slice_id={chart}&standalone=1")
        page.wait_for_selector("text=Probe", timeout=60000)
        page.wait_for_timeout(1500)
        ran = page.evaluate("() => window.__pp_xss")
        imgs = page.locator("img[src='x']").count()
        shown = page.locator("text=<b>Bold</b>").count() > 0
        ok = ran is None and imgs == 0 and shown
        print(
            ("ok   " if ok else "FAIL ") + f"HTML probe: script ran={ran}, <img> found={imgs}, "
            f"HTML shown as text={shown}"
        )
        page.close()
        return ok
    finally:
        api.call("DELETE", f"/api/v1/chart/{chart}")
        api.call("DELETE", f"/api/v1/dataset/{ds}")


def main() -> int:
    pw = logins()
    IMAGES.mkdir(parents=True, exist_ok=True)
    ok = True
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for user, slug, file in SHOTS:
            page = browser.new_page(viewport={"width": 1600, "height": 1300})
            login(page, user, pw[user])
            page.goto(f"{BASE}/superset/dashboard/{slug}/?standalone=1")
            n = wait_for_charts(page)
            errors = page.locator(".alert-danger, [role=alert]:has-text('Error')").count()
            warnings = page.locator(WARNING_ICON).count()  # e.g. "row limit reached"
            page.screenshot(path=str(IMAGES / file), full_page=True)
            page.goto(f"{BASE}/dashboard/list/")
            page.wait_for_load_state("networkidle", timeout=60000)
            menus = [m for m in ("Charts", "Datasets", "SQL") if page.locator(
                f'[data-test=navbar-top] [role=menuitem]:has-text("{m}")').count()]  # fmt: skip
            good = n > 0 and errors == 0 and warnings == 0 and not menus
            ok &= good
            print(
                ("ok   " if good else "FAIL ") + f"{user}: {slug} shows {n} charts, "
                f"{errors} errors, {warnings} warnings, extra menus {menus or 'none'} "
                f"-> docs/images/{file}"
            )
            page.close()
        ok &= probe(browser, pw["pp_bi_admin"])
        browser.close()
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
