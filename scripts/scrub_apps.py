"""
Idempotent scrubber for apps.json and index.html (F-05, F-01).
Redacts exposed IPTV/Xtream credentials from app descriptions and regenerates
the HTML-escaped SEO block in index.html.
"""

import json
import os
import sys

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(SCRIPTS_DIR)
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

from sanitizer import redact_credentials, sanitize_text  # noqa: E402

APPS_FILE = os.path.join(REPO_ROOT, "apps.json")


def scrub_apps(apps_path=APPS_FILE):
    with open(apps_path, "r", encoding="utf-8") as f:
        apps = json.load(f)

    modified_apps = []
    for app in apps:
        changed = False
        for field in ("description", "description_en"):
            original = app.get(field)
            if isinstance(original, str) and original:
                scrubbed = redact_credentials(original)
                if scrubbed != original:
                    app[field] = scrubbed
                    changed = True
        for field in ("name", "version"):
            original = app.get(field)
            if isinstance(original, str) and original:
                cleaned = sanitize_text(original)
                if cleaned != original:
                    app[field] = cleaned
                    changed = True
        if changed:
            modified_apps.append((app.get("id"), app.get("name")))

    if modified_apps:
        with open(apps_path, "w", encoding="utf-8") as f:
            json.dump(apps, f, ensure_ascii=False, separators=(",", ":"))

    return apps, modified_apps


def main():
    os.chdir(REPO_ROOT)
    apps, modified_apps = scrub_apps()
    print(f"Scrubbed {len(modified_apps)} app entries in apps.json:")
    for app_id, name in modified_apps:
        print(f"  - ID={app_id} | {name}")

    # Regenerate HTML-escaped SEO section in index.html if update.py is available
    from update import update_seo_html  # noqa: E402

    update_seo_html(apps)
    print("Regenerated escaped SEO block in index.html.")


if __name__ == "__main__":
    main()
