# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from unittest import mock

import pytest
from django.core.management import call_command
from django.utils import timezone

from plane.celery import app
from plane.license.api.serializers import InstanceSerializer
from plane.license.bgtasks.telemetry_metrics import push_instance_metrics
from plane.license.models import Instance


@pytest.mark.unit
@pytest.mark.django_db
def test_registration_and_legacy_telemetry_task_do_not_contact_upstream():
    with (
        mock.patch("requests.sessions.Session.request", side_effect=AssertionError("unexpected network")) as request,
        mock.patch.object(push_instance_metrics, "delay", side_effect=AssertionError("unexpected task")),
    ):
        call_command("register_instance", "isolated-test")
        push_instance_metrics.run()
    instance = Instance.objects.first()
    assert instance.instance_name == "共程"
    assert instance.latest_version == instance.current_version
    assert instance.is_telemetry_enabled is False
    assert "push-instance-metrics" not in app.conf.beat_schedule
    request.assert_not_called()


@pytest.mark.unit
@pytest.mark.django_db
def test_legacy_telemetry_setting_is_inert_and_cannot_be_reenabled_via_api():
    instance = Instance.objects.create(
        instance_name="Existing instance",
        instance_id="existing-instance",
        current_version="1",
        last_checked_at=timezone.now(),
        is_telemetry_enabled=True,
    )
    assert InstanceSerializer(instance).data["is_telemetry_enabled"] is False
    serializer = InstanceSerializer(
        instance, data={"instance_name": "Preserved", "is_telemetry_enabled": True}, partial=True
    )
    assert serializer.is_valid(), serializer.errors
    serializer.save()
    instance.refresh_from_db()
    assert instance.instance_name == "Preserved"
    assert instance.is_telemetry_enabled is True  # Historical value preserved; effective policy remains disabled.
    assert InstanceSerializer(instance).data["is_telemetry_enabled"] is False
