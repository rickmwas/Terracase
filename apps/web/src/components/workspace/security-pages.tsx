"use client";

import { FormEvent, useState } from "react";
import { useRouter } from "next/navigation";
import { DashboardShell } from "@/components/auth/dashboard-shell";
import { ProtectedRoute } from "@/components/auth/protected-route";
import { useAuth } from "@/components/auth/auth-provider";
import { ErrorState, InlineNotice, Panel } from "./ui";

export function AccountSecurityPage() {
  const { authorizedRequest, logout } = useAuth();
  const router = useRouter();
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function changePassword(event: FormEvent) {
    event.preventDefault();
    setError("");
    if (newPassword !== confirmPassword) {
      setError("The new password and confirmation do not match.");
      return;
    }

    setBusy(true);
    try {
      await authorizedRequest<void>("/api/v1/auth/password/change", {
        method: "POST",
        body: JSON.stringify({
          current_password: currentPassword,
          new_password: newPassword,
        }),
      });
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "The password could not be changed.");
      setBusy(false);
      return;
    }

    try {
      await logout();
    } catch {
      setError("Your password was changed, but the sign-out request could not be confirmed. Please sign in again.");
    } finally {
      router.replace("/login");
    }
  }

  return (
    <ProtectedRoute role={["complainant", "huduma_staff", "registry_officer", "investigator", "adr_officer", "admin", "advocate", "finance_officer"]}>
      <DashboardShell title="Security settings">
        <div className="page-intro"><p>Change your account password. Changing it revokes all active sessions, including this one.</p></div>
        {error && <ErrorState message={error} />}
        <Panel title="Change password">
          <form className="form-grid" onSubmit={changePassword}>
            <div className="field">
              <label htmlFor="current-password">Current password</label>
              <input id="current-password" type="password" autoComplete="current-password" value={currentPassword} onChange={(event) => setCurrentPassword(event.target.value)} required />
            </div>
            <div className="field">
              <label htmlFor="new-password">New password</label>
              <input id="new-password" type="password" autoComplete="new-password" minLength={12} maxLength={128} value={newPassword} onChange={(event) => setNewPassword(event.target.value)} required />
              <p className="field-hint">Use 12–128 characters with at least one uppercase letter, lowercase letter, and number.</p>
            </div>
            <div className="field">
              <label htmlFor="confirm-password">Confirm new password</label>
              <input id="confirm-password" type="password" autoComplete="new-password" minLength={12} maxLength={128} value={confirmPassword} onChange={(event) => setConfirmPassword(event.target.value)} required />
            </div>
            <div className="button-row">
              <button className="button button-primary" type="submit" disabled={busy}>{busy ? "Updating…" : "Change password"}</button>
            </div>
          </form>
        </Panel>
        <InlineNotice tone="info">You will be signed out after the password change. Sign in again with your new password.</InlineNotice>
      </DashboardShell>
    </ProtectedRoute>
  );
}
