"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  Activity,
  Archive,
  Bell,
  BriefcaseBusiness,
  ChartNoAxesCombined,
  ChevronDown,
  ClipboardList,
  FilePlus2,
  FileText,
  FolderKanban,
  Gavel,
  House,
  Landmark,
  Menu,
  Settings,
  Shield,
  Users,
  X,
} from "lucide-react";
import { useEffect, useState } from "react";
import { ApiError, type UserRole } from "@/lib/api";
import { useAuth } from "./auth-provider";

type NavItem = {
  label: string;
  href: string;
  icon: typeof House;
};

const commonItems: NavItem[] = [
  { label: "Notifications", href: "/notifications", icon: Bell },
];

const navigation: Record<UserRole, NavItem[]> = {
  complainant: [
    { label: "Overview", href: "/complainant/dashboard", icon: House },
    { label: "My complaints", href: "/complainant/complaints", icon: FileText },
    { label: "Submit complaint", href: "/complainant/complaints/new", icon: FilePlus2 },
    ...commonItems,
  ],
  huduma_staff: [
    { label: "Overview", href: "/huduma/dashboard", icon: House },
    { label: "Reports", href: "/reports", icon: ChartNoAxesCombined },
    ...commonItems,
  ],
  registry_officer: [
    { label: "Overview", href: "/registry/dashboard", icon: House },
    { label: "Complaint queue", href: "/registry/complaints", icon: ClipboardList },
    { label: "Registered cases", href: "/registry/cases", icon: FolderKanban },
    { label: "Advocate access", href: "/registry/advocate-access", icon: Users },
    { label: "Reports", href: "/reports", icon: ChartNoAxesCombined },
    ...commonItems,
  ],
  investigator: [
    { label: "Overview", href: "/investigator/dashboard", icon: House },
    { label: "Assigned cases", href: "/investigator/cases", icon: BriefcaseBusiness },
    ...commonItems,
  ],
  adr_officer: [
    { label: "Overview", href: "/adr/dashboard", icon: House },
    { label: "ADR referrals", href: "/adr/referrals", icon: Gavel },
    ...commonItems,
  ],
  admin: [
    { label: "Overview", href: "/admin/dashboard", icon: House },
    { label: "User management", href: "/admin/users", icon: Users },
    { label: "Complaint categories", href: "/admin/categories", icon: Archive },
    { label: "Audit log", href: "/admin/audit-logs", icon: Shield },
    { label: "Background jobs", href: "/admin/jobs", icon: Activity },
    { label: "System status", href: "/admin/system", icon: Settings },
    { label: "Reports", href: "/reports", icon: ChartNoAxesCombined },
    { label: "Finance", href: "/finance", icon: Landmark },
    ...commonItems,
  ],
  finance_officer: [
    { label: "Financial records", href: "/finance", icon: Landmark },
    ...commonItems,
  ],
  advocate: [
    { label: "Overview", href: "/advocate/dashboard", icon: House },
    { label: "Authorised cases", href: "/advocate/cases", icon: BriefcaseBusiness },
    ...commonItems,
  ],
};

const roleLabels: Record<UserRole, string> = {
  complainant: "Complainant portal",
  huduma_staff: "Huduma staff",
  registry_officer: "Registry workspace",
  investigator: "Investigation workspace",
  adr_officer: "ADR workspace",
  admin: "Administration",
  finance_officer: "Finance workspace",
  advocate: "Advocate portal",
};

export function DashboardShell({
  title,
  roleLabel,
  children,
}: {
  title: string;
  roleLabel?: string;
  children: React.ReactNode;
}) {
  const { user, logout, authorizedRequest } = useAuth();
  const router = useRouter();
  const pathname = usePathname();
  const [menuOpen, setMenuOpen] = useState(false);
  const [profileOpen, setProfileOpen] = useState(false);
  const [logoutError, setLogoutError] = useState("");
  const [unreadCount, setUnreadCount] = useState<number | null>(null);
  const role = user?.role ?? "complainant";
  const items = navigation[role];
  const label = roleLabel ?? roleLabels[role];

  useEffect(() => {
    let active = true;
    authorizedRequest<Array<{ id: string }>>("/api/v1/notifications?unread_only=true")
      .then((items) => {
        if (active) setUnreadCount(items.length);
      })
      .catch(() => {
        if (active) setUnreadCount(null);
      });
    return () => {
      active = false;
    };
  }, [authorizedRequest]);

  async function signOut() {
    setLogoutError("");
    try {
      await logout();
      router.replace("/login");
    } catch (caught) {
      setLogoutError(
        caught instanceof ApiError
          ? `You were signed out locally, but the server could not revoke the session: ${caught.message}`
          : "You were signed out locally, but the server could not confirm session revocation.",
      );
    }
  }

  return (
    <div className="workspace">
      {menuOpen && (
        <button
          className="workspace-backdrop"
          aria-label="Close navigation"
          onClick={() => setMenuOpen(false)}
        />
      )}
      <aside className={`workspace-sidebar${menuOpen ? " is-open" : ""}`}>
        <Link className="brand-lockup" href={items[0].href} aria-label="TerraCase home">
          <span className="brand-mark" aria-hidden="true">T</span>
          <span>
            <strong>TerraCase</strong>
            <small>Advocates Complaints Commission</small>
          </span>
        </Link>
        <div className="workspace-nav-label">{label}</div>
        <nav className="workspace-nav" aria-label="Workspace navigation">
          {items.map(({ href, label: itemLabel, icon: Icon }) => {
            const active = pathname === href || (href !== items[0].href && pathname.startsWith(`${href}/`));
            return (
              <Link
                className={`workspace-nav-link${active ? " is-active" : ""}`}
                href={href}
                key={href}
                aria-current={active ? "page" : undefined}
                onClick={() => setMenuOpen(false)}
              >
                <Icon size={18} strokeWidth={1.8} aria-hidden="true" />
                <span>{itemLabel}</span>
                {href === "/notifications" && unreadCount !== null && unreadCount > 0 && (
                  <span className="nav-count" aria-label={`${unreadCount} unread`}>
                    {unreadCount > 99 ? "99+" : unreadCount}
                  </span>
                )}
              </Link>
            );
          })}
        </nav>
        <div className="sidebar-foot">
          <span className="institution-seal" aria-hidden="true"><Shield size={16} /></span>
          <span><strong>Confidential workspace</strong><small>Access is role restricted</small></span>
        </div>
      </aside>

      <div className="workspace-frame">
        <header className="workspace-topbar">
          <button
            type="button"
            className="icon-button mobile-menu-button"
            aria-label={menuOpen ? "Close navigation" : "Open navigation"}
            aria-expanded={menuOpen}
            onClick={() => setMenuOpen((open) => !open)}
          >
            {menuOpen ? <X size={20} /> : <Menu size={20} />}
          </button>
          <div className="topbar-context">
            <span className="topbar-overline">TerraCase</span>
            <span className="topbar-divider">/</span>
            <span>{label}</span>
          </div>
          <div className="topbar-actions">
            <Link
              className="icon-button notification-button"
              href="/notifications"
              aria-label={unreadCount === null ? "Notifications (count unavailable)" : `Notifications, ${unreadCount} unread`}
              title={unreadCount === null ? "Unread count unavailable" : `${unreadCount} unread`}
            >
              <Bell size={19} strokeWidth={1.8} />
              {unreadCount !== null && unreadCount > 0 && <span className="notification-dot" />}
            </Link>
            <div className="profile-wrap">
              <button
                className="profile-button"
                type="button"
                aria-expanded={profileOpen}
                onClick={() => setProfileOpen((open) => !open)}
              >
                <span className="profile-avatar" aria-hidden="true">
                  {(user?.name ?? "U").split(/\s+/).map((part) => part[0]).slice(0, 2).join("").toUpperCase()}
                </span>
                <span className="profile-copy">
                  <strong>{user?.name ?? "Account"}</strong>
                  <small>{user?.email}</small>
                </span>
                <ChevronDown size={16} aria-hidden="true" />
              </button>
              {profileOpen && (
                <div className="profile-menu" role="menu">
                  <div className="profile-menu-user">
                    <strong>{user?.name}</strong>
                    <span>{user?.email}</span>
                  </div>
                  <Link href="/settings/security" role="menuitem" onClick={() => setProfileOpen(false)}>Security settings</Link>
                  <button type="button" role="menuitem" onClick={signOut}>Sign out</button>
                </div>
              )}
            </div>
          </div>
        </header>

        <main className="workspace-content">
          <div className="page-titlebar">
            <div>
              <p className="eyebrow">{label}</p>
              <h1>{title}</h1>
            </div>
          </div>
          {logoutError && <p className="alert alert-error" role="alert">{logoutError}</p>}
          {children}
        </main>
      </div>
    </div>
  );
}
