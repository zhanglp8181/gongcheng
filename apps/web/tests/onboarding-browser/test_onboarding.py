# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Run with a local Vite server; see README.md in this directory."""

import os
from pathlib import Path
import unittest

from playwright.sync_api import sync_playwright


class OnboardingConsentTest(unittest.TestCase):
    def test_profile_submission_does_not_write_marketing_consent(self):
        address = os.environ.get("GONGCHENG_ONBOARDING_TEST_URL", "http://127.0.0.1:41681/")
        chromium_path = os.environ.get("GONGCHENG_CHROMIUM_PATH")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=chromium_path, args=["--no-sandbox"])
            try:
                for instance in ("self_managed", "hosted"):
                    with self.subTest(instance=instance):
                        page = browser.new_page(viewport={"width": 900, "height": 900})
                        errors = []
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        try:
                            page.goto(f"{address}?instance={instance}", wait_until="networkidle")
                            page.get_by_text("团队成员将看到这个姓名。", exact=True).wait_for(timeout=20000)
                            self.assertNotIn("marketing", page.locator("body").inner_text().lower())
                            page.locator("#first_name").fill("测试用户")
                            page.get_by_role("button", name="继续", exact=True).click(timeout=10000)
                            page.wait_for_function("window.onboardingTest.onboardingSteps.length === 1", timeout=10000)
                            state = page.evaluate("window.onboardingTest")
                            self.assertEqual(len(state["userUpdates"]), 1)
                            self.assertEqual(state["userUpdates"][0]["first_name"], "测试用户")
                            self.assertEqual(state["profileUpdates"], [])
                            self.assertEqual(errors, [])
                        finally:
                            page.close()
            finally:
                browser.close()

    def test_profile_failure_does_not_advance_onboarding(self):
        address = os.environ.get("GONGCHENG_ONBOARDING_TEST_URL", "http://127.0.0.1:41681/")
        chromium_path = os.environ.get("GONGCHENG_CHROMIUM_PATH")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=chromium_path, args=["--no-sandbox"])
            try:
                page = browser.new_page()
                page.goto(f"{address}?fail_profile=1&password_setup=1", wait_until="networkidle")
                page.get_by_text("团队成员将看到这个姓名。", exact=True).wait_for(timeout=20000)
                page.get_by_text("Set a password", exact=True).click()
                page.locator("#first_name").fill("测试用户")
                page.locator("#password").fill("Example-password-123!")
                page.locator("#confirm-password").fill("Example-password-123!")
                page.get_by_role("button", name="继续", exact=True).click(timeout=10000)
                page.wait_for_function("window.onboardingTest.toasts.length === 1", timeout=10000)
                state = page.evaluate("window.onboardingTest")
                self.assertEqual(state["onboardingSteps"], [])
                self.assertEqual(state["profileUpdates"], [])
                self.assertEqual(state["passwordAttempts"], 0)
                self.assertEqual(state["toasts"][0]["type"], "error")
                self.assertIn("更新失败", state["toasts"][0]["message"])
                page.evaluate("window.onboardingTest.failProfile = false")
                page.get_by_role("button", name="继续", exact=True).click(timeout=10000)
                page.wait_for_function("window.onboardingTest.onboardingSteps.length === 1", timeout=10000)
                state = page.evaluate("window.onboardingTest")
                self.assertEqual(len(state["userUpdates"]), 2)
                self.assertEqual(state["passwordAttempts"], 1)
                self.assertEqual(state["profileUpdates"], [])
            finally:
                browser.close()

    def test_password_failure_does_not_advance_onboarding(self):
        address = os.environ.get("GONGCHENG_ONBOARDING_TEST_URL", "http://127.0.0.1:41681/")
        chromium_path = os.environ.get("GONGCHENG_CHROMIUM_PATH")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=chromium_path, args=["--no-sandbox"])
            try:
                page = browser.new_page()
                page.goto(f"{address}?password_setup=1&fail_password=1", wait_until="networkidle")
                page.get_by_text("Set a password", exact=True).click()
                page.locator("#first_name").fill("测试用户")
                page.locator("#password").fill("Example-password-123!")
                page.locator("#confirm-password").fill("Example-password-123!")
                page.get_by_role("button", name="继续", exact=True).click(timeout=10000)
                page.wait_for_function("window.onboardingTest.toasts.length === 1", timeout=10000)
                state = page.evaluate("window.onboardingTest")
                self.assertEqual(state["passwordAttempts"], 1)
                self.assertEqual(state["onboardingSteps"], [])
                self.assertEqual(state["profileUpdates"], [])
                self.assertEqual(state["toasts"][0]["type"], "error")
                self.assertIn("密码", state["toasts"][0]["message"])
                page.evaluate("window.onboardingTest.failPassword = false")
                page.get_by_role("button", name="继续", exact=True).click(timeout=10000)
                page.wait_for_function("window.onboardingTest.onboardingSteps.length === 1", timeout=10000)
                state = page.evaluate("window.onboardingTest")
                self.assertEqual(state["passwordAttempts"], 2)
                self.assertEqual(state["profileUpdates"], [])
            finally:
                browser.close()

    def test_admin_welcome_uses_brand_and_fits_narrow_viewport(self):
        address = os.environ.get("GONGCHENG_ONBOARDING_TEST_URL", "http://127.0.0.1:41681/")
        chromium_path = os.environ.get("GONGCHENG_CHROMIUM_PATH")
        admin = Path(__file__).resolve().parents[3] / "admin"
        styles = list((admin / "build" / "client" / "assets").glob("globals-*.css"))
        self.assertEqual(len(styles), 1, "Build the admin app before checking its welcome popup")
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, executable_path=chromium_path, args=["--no-sandbox"])
            try:
                for width in (1440, 320):
                    with self.subTest(width=width):
                        page = browser.new_page(viewport={"width": width, "height": 900})
                        errors = []
                        page.on("pageerror", lambda error: errors.append(str(error)))
                        try:
                            page.goto(f"{address}popup.html", wait_until="networkidle")
                            page.add_style_tag(path=styles[0])
                            page.get_by_text("要开始使用共程，您需要创建或加入一个工作区。", exact=True).wait_for()
                            page.get_by_role("img", name="共程 · 项目与数字员工协作平台，中国联通软件研究院").wait_for()
                            popup = page.locator("#root > div").bounding_box()
                            self.assertIsNotNone(popup)
                            self.assertGreaterEqual(popup["x"], 0)
                            self.assertLessEqual(popup["x"] + popup["width"], width + 1)
                            self.assertNotIn("Plane", page.locator("body").inner_text())
                            self.assertEqual(errors, [])
                        finally:
                            page.close()
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
