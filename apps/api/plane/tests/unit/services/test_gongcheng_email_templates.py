# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from unittest import mock

import pytest
from django.template.loader import render_to_string

from plane.bgtasks.forgot_password_task import forgot_password
from plane.bgtasks.magic_link_code_task import magic_link
from plane.utils.email import generate_plain_text_from_html


@pytest.mark.unit
@pytest.mark.parametrize(
    ("template", "context", "expected"),
    [
        (
            "auth/forgot_password.html",
            {"email": "person@example.test", "forgot_password_url": "https://example.test/reset?x=1&y=2"},
            ["person@example.test", "https://example.test/reset?x=1&y=2"],
        ),
        (
            "auth/magic_signin.html",
            {"email": "person@example.test", "code": "493827"},
            ["person@example.test", "493827"],
        ),
        ("exports/analytics.html", {}, ["CSV"]),
        (
            "invitations/project_invitation.html",
            {
                "email": "person@example.test",
                "first_name": "小王",
                "project_name": "示例项目",
                "invitation_url": "https://example.test/project",
            },
            ["小王", "示例项目", "https://example.test/project"],
        ),
        (
            "invitations/workspace_invitation.html",
            {
                "email": "person@example.test",
                "first_name": "小王",
                "workspace_name": "示例工作区",
                "abs_url": "https://example.test/workspace",
            },
            ["小王", "示例工作区", "https://example.test/workspace"],
        ),
        (
            "notifications/project_addition.html",
            {
                "email": "person@example.test",
                "inviter_first_name": "小王",
                "project_name": "示例项目",
                "workspace_name": "示例工作区",
                "project_url": "https://example.test/project",
            },
            ["小王", "示例项目", "示例工作区", "https://example.test/project"],
        ),
        (
            "notifications/webhook-deactivate.html",
            {"email": "person@example.test", "message": "请求失败", "webhook_url": "https://example.test/webhook"},
            ["请求失败", "https://example.test/webhook"],
        ),
        ("user/email_updated.html", {"email": "person@example.test"}, ["person@example.test"]),
        (
            "user/user_activation.html",
            {"email": "person@example.test", "profile_url": "https://example.test/profile"},
            ["person@example.test", "https://example.test/profile"],
        ),
        (
            "user/user_deactivation.html",
            {"email": "person@example.test", "login_url": "https://example.test/login"},
            ["person@example.test", "https://example.test/login"],
        ),
        ("test_email.html", {}, ["邮件配置测试"]),
    ],
)
def test_email_keeps_business_fields_without_upstream_branding(template, context, expected):
    rendered = render_to_string("emails/" + template, context)
    plain_text = generate_plain_text_from_html(rendered)
    assert "共程" in rendered and "中国联通软件研究院" in rendered
    assert all(value in plain_text for value in expected)
    assert all(value not in rendered.lower() for value in ("plane.so", "makeplane", "planepowers"))


@pytest.mark.unit
def test_email_escapes_names_and_notification_preserves_changes():
    invitation = render_to_string(
        "emails/invitations/project_invitation.html",
        {"project_name": "<项目>", "email": "person@example.test", "invitation_url": "https://example.test/invite"},
    )
    assert "&lt;项目&gt;" in invitation and "<项目>" not in invitation
    context = {
        "issue": {"issue_identifier": "DEMO-1", "name": "演示工作项"},
        "issue_url": "https://example.test/issue",
        "project_url": "https://example.test/project",
        "user_preference": "https://example.test/preferences",
        "receiver": {"email": "person@example.test"},
        "workspace": "demo",
        "project": "示例项目",
        "entity_type": "issue",
        "summary": "更新人",
        "actors_involved": 1,
        "data": [
            {
                "actor_detail": {"first_name": "小王", "last_name": ""},
                "changes": {
                    "state": {"old_value": ["Backlog"], "new_value": ["Done"]},
                    "priority": {"old_value": ["low"], "new_value": ["high"]},
                },
            }
        ],
        "comments": [],
    }
    rendered = render_to_string("emails/notifications/issue-updates.html", context)
    assert all(
        value in rendered
        for value in ("共程", "DEMO-1", "演示工作项", "Backlog", "Done", "low", "high", "https://example.test/issue")
    )
    assert all(value not in rendered.lower() for value in ("plane.so", "makeplane", "planepowers", "plane-marketing"))


@pytest.mark.unit
@pytest.mark.parametrize(
    ("module", "task", "args", "expected"),
    [
        ("magic_link_code_task", magic_link, ("person@example.test", "unused", "493827"), "493827"),
        (
            "forgot_password_task",
            forgot_password,
            ("小王", "person@example.test", "uid", "token", "https://example.test"),
            "https://example.test/accounts/reset-password/?uidb64=uid&token=token&email=person@example.test",
        ),
    ],
)
def test_authentication_email_task_sends_subject_and_plain_text_link_or_code(module, task, args, expected):
    path = "plane.bgtasks." + module
    configuration = ("mail.example.test", "user", "password", "25", "0", "0", "sender@example.test")
    with (
        mock.patch(path + ".get_email_configuration", return_value=configuration),
        mock.patch(path + ".get_connection"),
        mock.patch(path + ".EmailMultiAlternatives") as email,
    ):
        task.run(*args)
    assert "共程" in email.call_args.kwargs["subject"]
    assert expected in email.call_args.kwargs["body"]
    assert email.call_args.kwargs["to"] == ["person@example.test"]
    email.return_value.attach_alternative.assert_called_once()
    email.return_value.send.assert_called_once()
