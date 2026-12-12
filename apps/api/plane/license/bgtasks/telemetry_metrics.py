# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Compatibility task for messages queued before upstream telemetry was disabled."""

import logging

from celery import shared_task

logger = logging.getLogger(__name__)


@shared_task
def push_instance_metrics():
    """Drain any legacy queued task without collecting or sending data."""
    logger.debug("Upstream telemetry is disabled")
