# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Initialize the first test administrator through Plane's normal HTTP flow."""

import argparse
import http.cookiejar
import json
import os
from pathlib import Path
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, message, headers, new_url):
        return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, default=6677)
    parser.add_argument("--email", required=True)
    parser.add_argument("--password-file", type=Path, required=True)
    args = parser.parse_args()

    origin = f"http://{args.host}:{args.port}"
    headers = {"Host": f"{args.host}:{args.port}", "Origin": origin}
    cookies = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookies), NoRedirect())

    def get_json(path: str) -> dict:
        request = urllib.request.Request(f"http://127.0.0.1:{args.port}{path}", headers=headers)
        with opener.open(request, timeout=5) as response:
            return json.load(response)

    for attempt in range(60):
        try:
            response = get_json("/api/instances/")
            instance = response.get("instance")
            break
        except (OSError, urllib.error.URLError, json.JSONDecodeError):
            if attempt == 59:
                print("Administrator initialization failed: the API did not become ready.", file=sys.stderr)
                return 1
            time.sleep(2)

    if not isinstance(instance, dict):
        print("Instance is not registered; administrator was not created.", file=sys.stderr)
        return 1
    if instance.get("is_setup_done"):
        print("Instance is already initialized; existing administrator and password were not changed.")
        return 0

    try:
        fd = os.open(args.password_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        password = args.password_file.read_text(encoding="utf-8").strip()
    else:
        password = secrets.token_urlsafe(36)
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            output.write(password + "\n")

    csrf = get_json("/auth/get-csrf-token/").get("csrf_token")
    if not csrf:
        print("Administrator initialization failed: no CSRF token.", file=sys.stderr)
        return 1
    form = urllib.parse.urlencode(
        {
            "csrfmiddlewaretoken": csrf,
            "first_name": "管理员",
            "last_name": "",
            "company_name": "中国联通软件研究院",
            "email": args.email,
            "password": password,
            "is_telemetry_enabled": "False",
        }
    ).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{args.port}/api/instances/admins/sign-up/",
        data=form,
        headers={**headers, "Referer": origin + "/god-mode/"},
        method="POST",
    )
    try:
        response = opener.open(request, timeout=15)
        status = response.status
        location = response.headers.get("Location", "")
    except urllib.error.HTTPError as error:
        status = error.code
        location = error.headers.get("Location", "")
    if status not in (301, 302, 303) or "error_code=" in location:
        print(f"Administrator initialization failed (HTTP {status}); see API logs.", file=sys.stderr)
        return 1
    if not get_json("/api/instances/").get("instance", {}).get("is_setup_done"):
        print("Administrator initialization could not be confirmed; see API logs.", file=sys.stderr)
        return 1
    print(f"Administrator initialized for {args.email}. Password file: {args.password_file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
