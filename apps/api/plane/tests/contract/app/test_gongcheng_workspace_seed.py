# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import pytest

from plane.bgtasks.workspace_seed_task import workspace_seed
from plane.db.models import Cycle, Issue, IssueView, Label, Module, Page, Project, ProjectMember, State, User


@pytest.mark.contract
@pytest.mark.django_db
def test_new_workspace_creates_connected_gongcheng_example(workspace, create_user, mock_celery, settings):
    settings.WEB_URL = "https://example.test"
    workspace_seed.run(workspace.id)

    project = Project.objects.get(workspace=workspace)
    bot = User.objects.get(username=f"bot_user_{workspace.id}")
    assert bot.display_name == "共程"
    assert project.name == workspace.name
    assert ProjectMember.objects.filter(project=project, member=create_user).exists()
    assert project.cover_image is None
    assert dict(State.objects.filter(project=project).values_list("group", "name")) == {
        "backlog": "待梳理",
        "unstarted": "待开始",
        "started": "进行中",
        "completed": "已完成",
        "cancelled": "已取消",
    }
    assert set(Label.objects.filter(project=project).values_list("name", flat=True)) == {"管理", "基本概念"}
    assert set(Module.objects.filter(project=project).values_list("name", flat=True)) == {
        "核心流程",
        "团队入门",
        "工作区设置",
    }
    assert IssueView.objects.filter(project=project, name="项目紧急任务").exists()

    issues = list(Issue.objects.filter(project=project).order_by("sequence_id"))
    assert len(issues) == 7 and issues[0].name == "欢迎使用共程"
    assert all(issue.state_id and issue.description_html for issue in issues)
    cycles = list(Cycle.objects.filter(project=project).values_list("name", flat=True))
    assert set(cycles) == {"周期一：项目准备", "周期二：协作推进"}
    pages = list(Page.objects.filter(workspace=workspace).values_list("name", "description_html"))
    assert len(pages) == 2
    contents = [project.description, *(issue.description_html for issue in issues), *(text for _, text in pages)]
    assert all("plane.so" not in text.lower() and "makeplane" not in text.lower() for text in contents)
