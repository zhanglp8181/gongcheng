# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import pytest

from plane.db.models import Profile


@pytest.mark.unit
def test_new_profile_defaults_to_simplified_chinese_but_accepts_explicit_language():
    assert Profile().language == "zh-CN"
    assert Profile(language="en").language == "en"
