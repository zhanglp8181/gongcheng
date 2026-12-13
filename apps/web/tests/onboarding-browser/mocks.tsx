/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

export const testState = {
  userUpdates: [] as unknown[],
  profileUpdates: [] as unknown[],
  onboardingSteps: [] as unknown[],
};
(window as unknown as { onboardingTest: typeof testState }).onboardingTest = testState;

export function useUser() {
  return {
    data: {
      id: "sample",
      first_name: "测试",
      last_name: "",
      avatar_url: "",
      display_name: "测试",
      is_password_autoset: false,
    },
    updateCurrentUser: async (value: unknown) => void testState.userUpdates.push(value),
  };
}

export function useUserProfile() {
  return { updateUserProfile: async (value: unknown) => void testState.profileUpdates.push(value) };
}

export function useInstance() {
  return { config: { is_self_managed: new URLSearchParams(window.location.search).get("instance") !== "hosted" } };
}

export function useTheme() {
  return { isNewUserPopup: true, toggleNewUserPopup: () => {} };
}

export default function MockLink({ href, children, ...props }: React.AnchorHTMLAttributes<HTMLAnchorElement>) {
  return (
    <a href={href} {...props}>
      {children}
    </a>
  );
}

export class AuthService {
  async requestCSRFToken() {
    return { csrf_token: "sample" };
  }
  async setPassword() {}
}

export function UserImageUploadModal() {
  return null;
}

export function setToast() {}
