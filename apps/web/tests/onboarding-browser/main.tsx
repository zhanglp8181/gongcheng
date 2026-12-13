/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { createRoot } from "react-dom/client";
import { ProfileSetupStep } from "../../components/onboarding/steps/profile/root";
import { testState } from "./mocks";

createRoot(document.getElementById("root")!).render(
  <ProfileSetupStep handleStepChange={(step) => testState.onboardingSteps.push(step)} />
);
