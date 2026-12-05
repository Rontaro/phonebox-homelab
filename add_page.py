#!/usr/bin/env python3
"""Add (or remove) the Homelab page on the PhoneBox agent of this computer.

Run it on the PC where PhoneBox runs: it talks to the local settings API on http://127.0.0.1:8765 only.
  python add_page.py            add the "homelab" page (or update it) as the last page
  python add_page.py --remove   remove the page again
Before changing anything it saves the current settings, as the API returns them, to settings-backup-<time>.json
next to this file (keys and tokens are already left out by the API).
"""
import argparse, json, os, time, urllib.request

BASE = "http://127.0.0.1:8765"
HERE = os.path.dirname(os.path.abspath(__file__))
PAGE_ID = "homelab"


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--remove", action="store_true", help="remove the Homelab page")
    ap.add_argument("--title", default="Homelab", help="page title")
    a = ap.parse_args()

    with urllib.request.urlopen(BASE + "/api/settings") as r:
        version = r.headers["X-Config-Version"]
        raw = r.read()
    s = json.loads(raw.decode("utf-8"))
    backup = os.path.join(HERE, time.strftime("settings-backup-%Y%m%d-%H%M%S.json"))
    with open(backup, "wb") as f:
        f.write(raw)

    pages = [p for p in s["pages"] if p["id"] != PAGE_ID]
    if not a.remove:
        page = {"id": PAGE_ID, "title": a.title, "icon": "\U0001f5a5", "enabled": True,
                # the panel does not see touches inside a widget's frame, so it would go back home while you read
                "idleSec": 900, "widgets": []}
        pages.append(page)
        enabled = [p["id"] for p in pages if p.get("enabled", True)]
        i = enabled.index(PAGE_ID)
        nav = {"prev": enabled[i - 1], "next": enabled[(i + 1) % len(enabled)]}
        with open(os.path.join(HERE, "homelab-widget.html"), encoding="utf-8") as f:
            html = f.read()
        html = html.replace("const NAV = { prev: '', next: '' };", "const NAV = " + json.dumps(nav) + ";", 1)
        page["widgets"] = [{"id": "w", "type": "html", "x": 0, "y": 0, "w": 12, "h": 6,
                            "options": {"html": html, "transparent": True}}]
    s["pages"] = pages

    req = urllib.request.Request(BASE + "/api/settings", data=json.dumps(s).encode("utf-8"), method="PUT",
                                 headers={"Content-Type": "application/json", "X-Config-Version": version})
    with urllib.request.urlopen(req) as r:
        print(("removed" if a.remove else "saved") + f" (HTTP {r.status}); previous settings in {backup}")


if __name__ == "__main__":
    main()
