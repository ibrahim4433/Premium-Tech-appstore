import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import sanitizer  # noqa: E402
import update as update_mod  # noqa: E402


class TestBuildAndFrontendXSS(unittest.TestCase):
    """F-01, F-04, F-08: Stored XSS escaping, CSP readiness, and SRI hygiene."""

    def test_update_seo_html_escapes_xss_and_noscript_breakout(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            html_path = Path(tmpdir) / "index.html"
            html_path.write_text(
                "<html><body><noscript><div id='seo-apps-list'>\n"
                "<!-- SEO_APPS_START -->\n<!-- SEO_APPS_END -->\n"
                "</div></noscript></body></html>",
                encoding="utf-8",
            )
            malicious_apps = [
                {
                    "name": 'Pwn<img src=x onerror="alert(1)">',
                    "description": '</noscript><script>alert("seo")</script><noscript>',
                },
                {
                    "name": r"Quote\'Test & <svg onload=1>",
                    "description": "http://iptv.example:80/get.php?username=foo&password=bar",
                },
            ]
            old_cwd = os.getcwd()
            try:
                os.chdir(tmpdir)
                update_mod.update_seo_html(malicious_apps)
            finally:
                os.chdir(old_cwd)

            rendered = html_path.read_text(encoding="utf-8")
            m = re.search(r"<!-- SEO_APPS_START -->(.*?)<!-- SEO_APPS_END -->", rendered, re.DOTALL)
            self.assertIsNotNone(m)
            seo_block = m.group(1)

            self.assertNotIn("<img", seo_block)
            self.assertNotIn("<script", seo_block)
            self.assertNotIn("</noscript>", seo_block)
            self.assertNotIn("<svg", seo_block)
            self.assertIn("&lt;img", seo_block)
            self.assertIn("&lt;/noscript&gt;", seo_block)
            self.assertNotIn("username=foo", seo_block)
            self.assertIn("[redacted-url]", seo_block)

    def test_index_html_csp_sri_and_privacy_hygiene(self):
        html_text = (REPO_ROOT / "index.html").read_text(encoding="utf-8")

        # No executable inline <script> blocks (JSON-LD and external src scripts only)
        for match in re.finditer(r"<script\b([^>]*)>(.*?)</script>", html_text, re.DOTALL | re.IGNORECASE):
            attrs, body = match.group(1), match.group(2)
            if 'type="application/ld+json"' in attrs:
                continue
            self.assertIn("src=", attrs.lower(), f"Executable inline <script> found: {match.group(0)[:80]}")
            self.assertEqual(body.strip(), "", "External <script> tag must have empty body")

        # No inline event handlers in index.html
        self.assertIsNone(
            re.search(r"\bon(?:click|error|load|input|change|submit|mouseover)\s*=", html_text, re.IGNORECASE),
            "Inline event handler attribute found in index.html",
        )

        # No third-party ui-avatars.com fallback
        self.assertNotIn("ui-avatars.com", html_text)

        # Referrer & CSP meta tags present
        self.assertIn('<meta name="referrer" content="strict-origin-when-cross-origin">', html_text)
        self.assertIn('http-equiv="Content-Security-Policy"', html_text)
        self.assertIn("script-src 'self'", html_text)

        # All cdnjs <link> tags must include integrity + crossorigin="anonymous"
        cdnjs_links = re.findall(r"<link\b[^>]*cdnjs\.cloudflare\.com[^>]*>", html_text, re.IGNORECASE)
        self.assertGreaterEqual(len(cdnjs_links), 2)
        for tag in cdnjs_links:
            self.assertIn("integrity=\"sha512-", tag)
            self.assertIn('crossorigin="anonymous"', tag)
            self.assertIn('referrerpolicy="no-referrer"', tag)

    def test_app_js_has_escaping_and_no_inline_handlers(self):
        app_js = (REPO_ROOT / "js" / "app.js").read_text(encoding="utf-8")
        self.assertIn("function escapeHtml(", app_js)
        self.assertNotIn("safeFavName", app_js)
        self.assertNotIn("ui-avatars.com", app_js)
        self.assertIsNone(
            re.search(r'\bon(?:error|click)\s*=\s*"', app_js, re.IGNORECASE),
            "Inline HTML event handler attribute found inside js/app.js",
        )
        # Favorites download URL helper should not append chat_id/msg_id to small Worker downloads
        dl_match = re.search(r"function getDownloadUrl\(app\)\s*\{(.*?)\n\}", app_js, re.DOTALL)
        self.assertIsNotNone(dl_match)
        self.assertNotIn("&chat_id=", dl_match.group(1))


class TestTelegramIngestionAuth(unittest.TestCase):
    """F-02: Strict chat & sender allowlisting in scripts/update.py."""

    def setUp(self):
        self._orig_env = {
            k: os.environ.get(k)
            for k in ("TELEGRAM_CHANNEL_ID", "TELEGRAM_GROUP_ID", "TELEGRAM_ADMIN_USER_IDS")
        }
        os.environ["TELEGRAM_CHANNEL_ID"] = "-1001423595432"
        os.environ["TELEGRAM_GROUP_ID"] = "-1002471318704"
        os.environ.pop("TELEGRAM_ADMIN_USER_IDS", None)
        update_mod.ADMIN_CACHE.clear()

    def tearDown(self):
        for k, v in self._orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_empty_env_secrets_fall_back_to_defaults(self):
        # Unset GitHub secrets arrive as empty strings; must not disable the allowlist
        os.environ["TELEGRAM_CHANNEL_ID"] = ""
        os.environ["TELEGRAM_GROUP_ID"] = ""
        self.assertEqual(update_mod.get_allowed_channel_ids(), {"-1001423595432"})
        self.assertEqual(update_mod.get_allowed_group_ids(), {"-1002471318704"})
        msg = {"chat": {"id": -1001423595432, "type": "channel"}, "caption": "x"}
        self.assertTrue(update_mod.is_authorized_app_post({"channel_post": msg}, msg))

    def test_rejects_random_private_dm_by_default(self):
        msg = {
            "chat": {"id": 987654321, "type": "private"},
            "from": {"id": 987654321, "username": "attacker"},
            "caption": "🧩 تطبيق Pwn<img src=x onerror=alert(1)>",
        }
        update = {"update_id": 1, "message": msg}
        self.assertFalse(update_mod.is_authorized_app_post(update, msg))

    def test_accepts_allowlisted_channel_post(self):
        msg = {
            "chat": {"id": -1001423595432, "type": "channel"},
            "caption": "🧩 تطبيق LegitApp",
        }
        update = {"update_id": 2, "channel_post": msg}
        self.assertTrue(update_mod.is_authorized_app_post(update, msg))

    def test_rejects_unlisted_channel_post(self):
        msg = {
            "chat": {"id": -1009999999999, "type": "channel"},
            "caption": "🧩 تطبيق EvilApp",
        }
        update = {"update_id": 3, "channel_post": msg}
        self.assertFalse(update_mod.is_authorized_app_post(update, msg))

    def test_admin_dm_forward_allowlist(self):
        os.environ["TELEGRAM_ADMIN_USER_IDS"] = "111222333"
        good_msg = {
            "chat": {"id": 111222333, "type": "private"},
            "from": {"id": 111222333},
            "forward_from_chat": {"id": -1001423595432, "type": "channel"},
        }
        bad_fwd_msg = {
            "chat": {"id": 111222333, "type": "private"},
            "from": {"id": 111222333},
            "forward_from_chat": {"id": -1008888888888, "type": "channel"},
        }
        other_user_msg = {
            "chat": {"id": 444555666, "type": "private"},
            "from": {"id": 444555666},
            "forward_from_chat": {"id": -1001423595432, "type": "channel"},
        }
        self.assertTrue(update_mod.is_authorized_app_post({"message": good_msg}, good_msg))
        self.assertFalse(update_mod.is_authorized_app_post({"message": bad_fwd_msg}, bad_fwd_msg))
        self.assertFalse(update_mod.is_authorized_app_post({"message": other_user_msg}, other_user_msg))

    def test_is_admin_sender_blocks_attacker_owned_group(self):
        spoofed_anon_group = {
            "chat": {"id": -1009999999999, "type": "supergroup"},
            "sender_chat": {"id": -1009999999999, "type": "supergroup"},
            "from": {"id": 1087968824, "username": "GroupAnonymousBot"},
        }
        self.assertFalse(update_mod.is_admin_sender(spoofed_anon_group))

        legit_anon_group = {
            "chat": {"id": -1002471318704, "type": "supergroup"},
            "sender_chat": {"id": -1002471318704, "type": "supergroup"},
        }
        self.assertTrue(update_mod.is_admin_sender(legit_anon_group))


class TestSecretsAndCredentials(unittest.TestCase):
    """F-03 & F-05: Zero hardcoded Telegram API secrets; zero exposed IPTV creds."""

    def test_no_hardcoded_telegram_api_credentials(self):
        api_id_re = re.compile(r"^\s*API_ID\s*=\s*['\"]?\d{3,}", re.MULTILINE)
        api_hash_re = re.compile(r"API_HASH\s*=\s*['\"][0-9a-fA-F]{32}['\"]")
        scan_dirs = ("scripts", "worker", "streamer", "js", ".github")
        for rel in scan_dirs:
            base = REPO_ROOT / rel
            if not base.exists():
                continue
            for path in base.rglob("*"):
                if path.is_dir() or "__pycache__" in path.parts or path.suffix == ".pyc":
                    continue
                content = path.read_text(encoding="utf-8", errors="ignore")
                self.assertIsNone(api_id_re.search(content), f"Hardcoded API_ID found in {path}")
                self.assertIsNone(api_hash_re.search(content), f"Hardcoded API_HASH found in {path}")

    def test_get_telegram_api_credentials_requires_env(self):
        old_id = os.environ.pop("TELEGRAM_API_ID", None)
        old_hash = os.environ.pop("TELEGRAM_API_HASH", None)
        try:
            with self.assertRaises(RuntimeError):
                sanitizer.get_telegram_api_credentials()
            os.environ["TELEGRAM_API_ID"] = "123456"
            os.environ["TELEGRAM_API_HASH"] = "a" * 32
            self.assertEqual(sanitizer.get_telegram_api_credentials(), (123456, "a" * 32))
        finally:
            if old_id is None:
                os.environ.pop("TELEGRAM_API_ID", None)
            else:
                os.environ["TELEGRAM_API_ID"] = old_id
            if old_hash is None:
                os.environ.pop("TELEGRAM_API_HASH", None)
            else:
                os.environ["TELEGRAM_API_HASH"] = old_hash

    def test_credential_redactor_and_live_catalog_clean(self):
        samples = [
            "http://iptv.example:80/get.php?username=demo_user&password=demo_pass&type=m3u_plus",
            "username= demo_user\npassword= demo_pass",
            "👤 اسم المستخدم (User): demo_user\n🔑 كلمة المرور (Password): demo_pass",
            "👤 USERNAME : demo_user\n🔑 PASSWORD : demo_pass",
            "U== demo_user\nP== demo_pass",
        ]
        for sample in samples:
            self.assertTrue(sanitizer.contains_credentials(sample))
            cleaned = sanitizer.redact_credentials(sample)
            self.assertFalse(sanitizer.contains_credentials(cleaned), f"Failed to redact: {cleaned}")

        benign = "Enpass password manager protects your vaults. كود داونلودر لتطبيق 6912029"
        self.assertFalse(sanitizer.contains_credentials(benign))
        self.assertEqual(sanitizer.redact_credentials(benign), benign)

        # Verify actual apps.json is clean
        apps = json.loads((REPO_ROOT / "apps.json").read_text(encoding="utf-8"))
        for app in apps:
            for field in ("description", "description_en"):
                val = app.get(field, "")
                self.assertFalse(
                    sanitizer.contains_credentials(val),
                    f"Unredacted credential in apps.json ID={app.get('id')} ({field})",
                )

        # Verify index.html SEO block is clean
        html_text = (REPO_ROOT / "index.html").read_text(encoding="utf-8")
        m = re.search(r"<!-- SEO_APPS_START -->(.*?)<!-- SEO_APPS_END -->", html_text, re.DOTALL)
        self.assertIsNotNone(m)
        self.assertFalse(sanitizer.contains_credentials(m.group(1)))


class TestSupplyChainAndStaging(unittest.TestCase):
    """F-07: SHA-pinned workflows and clean allowlisted dist/ build."""

    def test_all_workflow_actions_pinned_to_full_sha(self):
        uses_re = re.compile(r"^\s*-?\s*uses:\s*([^\s#]+)")
        workflows_dir = REPO_ROOT / ".github" / "workflows"
        workflow_files = list(workflows_dir.glob("*.yml")) + list(workflows_dir.glob("*.yaml"))
        self.assertGreaterEqual(len(workflow_files), 6)
        for wf in workflow_files:
            for line_no, line in enumerate(wf.read_text(encoding="utf-8").splitlines(), 1):
                m = uses_re.match(line)
                if not m:
                    continue
                ref = m.group(1)
                self.assertRegex(
                    ref,
                    r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+@[0-9a-f]{40}$",
                    f"Unpinned GitHub Action in {wf.name}:{line_no}: {ref}",
                )

    def test_build_site_stages_only_public_assets(self):
        candidates = []
        if os.name == "nt":
            candidates.extend([
                r"C:\Program Files\Git\bin\bash.exe",
                r"C:\Program Files\Git\usr\bin\bash.exe",
            ])
        which_bash = shutil.which("bash")
        if which_bash:
            candidates.append(which_bash)

        bash = None
        for cand in candidates:
            if not cand or not os.path.exists(cand):
                continue
            probe = subprocess.run([cand, "-c", "true"], capture_output=True, check=False)
            if probe.returncode == 0:
                bash = cand
                break

        if not bash:
            self.skipTest("Working bash executable not available")

        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "dist"
            out_dir_arg = out_dir.as_posix()
            res = subprocess.run(
                [bash, "scripts/build_site.sh", out_dir_arg],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, f"build_site.sh failed: {res.stderr}")

            for expected in (
                "index.html",
                "apps.json",
                "banners.json",
                "manifest.json",
                "sw.js",
                "_headers",
                ".nojekyll",
                ".well-known/security.txt",
                "js/app.js",
                "js/pwa-init.js",
                "css/style.css",
            ):
                self.assertTrue((out_dir / expected).exists(), f"Missing public file in dist/: {expected}")

            for forbidden in (
                "scripts",
                "worker",
                "streamer",
                "tests",
                "README.md",
                "LICENSE",
                "offset.txt",
                "pending_app.json",
                ".github",
            ):
                self.assertFalse((out_dir / forbidden).exists(), f"Internal file leaked into dist/: {forbidden}")


if __name__ == "__main__":
    unittest.main()
