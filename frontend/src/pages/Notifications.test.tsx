/**
 * Component tests for Notifications.tsx — the two-tier role gate (canRead:
 * RISK_MANAGER/CFO/ADMIN for the whole page, canManageRecipients: ADMIN-only
 * for the recipients CRUD actions), the dispatch/re-send confirm flows and their
 * honest per-status result, load/delete failures, and the empty-state banner.
 */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const {
  previewNotificationsMock,
  fetchNotificationLogMock,
  fetchNotificationRecipientsMock,
  dispatchNotificationsMock,
  deleteNotificationRecipientMock,
  useAuthMock,
} = vi.hoisted(() => ({
  previewNotificationsMock: vi.fn(),
  fetchNotificationLogMock: vi.fn(),
  fetchNotificationRecipientsMock: vi.fn(),
  dispatchNotificationsMock: vi.fn(),
  deleteNotificationRecipientMock: vi.fn(),
  useAuthMock: vi.fn(),
}));

vi.mock("../api/client", () => ({
  previewNotifications: previewNotificationsMock,
  fetchNotificationLog: fetchNotificationLogMock,
  fetchNotificationRecipients: fetchNotificationRecipientsMock,
  dispatchNotifications: dispatchNotificationsMock,
  deleteNotificationRecipient: deleteNotificationRecipientMock,
}));
vi.mock("../auth/AuthContext", () => ({ useAuth: useAuthMock }));
vi.mock("../components/NotificationRecipientDialog", () => ({ default: () => null }));

import Notifications from "./Notifications";

const RECIPIENT = {
  recipient_id: 1,
  role: "RISK_MANAGER",
  display_name: "דנה כהן",
  email: "dana@x.com",
  phone: "050-1234567",
  channels: ["EMAIL"],
  min_severity: "warning",
  is_active: true,
};

const ALERT = {
  recipient_role: "RISK_MANAGER",
  recipient_name: "נמען א",
  channel: "EMAIL",
  contact: "dana@x.com",
  alert_type: "critical_incident",
  severity: "critical",
  title: "כותרת ההתראה",
  message: "אירוע בנכס חיפה",
  property_ids: [1],
  value: 1,
  threshold: 1,
  status: null,
  delivery: "inbox",
  last_sent_at: null,
};
const SENT = { ...ALERT, message: "אירוע בנכס אילת", last_sent_at: "2026-12-29T08:00:00" };
const SMS = { ...ALERT, channel: "SMS", contact: "050-1", delivery: "simulated" };

/** An axios-shaped rejection carrying the server's own `detail`. */
const serverError = (detail: string) =>
  Object.assign(new Error("request failed"), { isAxiosError: true, response: { status: 500, data: { detail } } });

const asUser = (role: string) => useAuthMock.mockReturnValue({ user: { user_id: 1, full_name: "x", role } });

/** Clicks a send button once it is enabled, and returns the confirmation it opens. */
async function openConfirm(button: RegExp, dialogName: string) {
  await waitFor(() => expect(screen.getByRole("button", { name: button })).toBeEnabled());
  await userEvent.click(screen.getByRole("button", { name: button }));
  return screen.findByRole("dialog", { name: dialogName });
}

async function sendAndConfirm() {
  const dialog = await openConfirm(/שליחה עכשיו/, "שליחת התראות");
  await userEvent.click(within(dialog).getByRole("button", { name: "שליחה" }));
}

function renderPage(client = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return render(<Notifications />, { wrapper });
}

describe("Notifications", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    previewNotificationsMock.mockResolvedValue([]);
    fetchNotificationLogMock.mockResolvedValue([]);
    fetchNotificationRecipientsMock.mockResolvedValue([RECIPIENT]);
  });
  afterEach(() => vi.restoreAllMocks());

  it("shows an access-denied message for FIELD_WORKER and never fetches anything", () => {
    useAuthMock.mockReturnValue({ user: { user_id: 1, full_name: "x", role: "FIELD_WORKER" } });
    renderPage();
    expect(screen.getByText(/זמין למנהלי סיכונים/)).toBeInTheDocument();
    expect(previewNotificationsMock).not.toHaveBeenCalled();
    expect(fetchNotificationRecipientsMock).not.toHaveBeenCalled();
  });

  it("CFO can read the page but does not see recipient management controls", async () => {
    useAuthMock.mockReturnValue({ user: { user_id: 1, full_name: "x", role: "CFO" } });
    renderPage();
    expect(await screen.findByText("דנה כהן")).toBeInTheDocument();
    expect(screen.queryByText("נמען חדש")).not.toBeInTheDocument();
    expect(screen.queryByText("פעולות")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("עריכה")).not.toBeInTheDocument();
  });

  it("ADMIN sees recipient management controls", async () => {
    useAuthMock.mockReturnValue({ user: { user_id: 1, full_name: "x", role: "ADMIN" } });
    renderPage();
    expect(await screen.findByText("דנה כהן")).toBeInTheDocument();
    expect(screen.getByText("נמען חדש")).toBeInTheDocument();
    expect(screen.getByText("פעולות")).toBeInTheDocument();
    expect(screen.getByLabelText("עריכה")).toBeInTheDocument();
  });

  it("shows the all-clear banner when there are no active alerts", async () => {
    useAuthMock.mockReturnValue({ user: { user_id: 1, full_name: "x", role: "RISK_MANAGER" } });
    renderPage();
    expect(await screen.findByText("אין כרגע התראות סף פעילות הממתינות לניתוב.")).toBeInTheDocument();
  });

  it("dispatch is disabled with no active alerts, even for a read-allowed role", async () => {
    useAuthMock.mockReturnValue({ user: { user_id: 1, full_name: "x", role: "RISK_MANAGER" } });
    renderPage();
    await screen.findByText("אין כרגע התראות סף פעילות הממתינות לניתוב.");
    expect(screen.getByText("שליחה עכשיו").closest("button")).toBeDisabled();
  });

  it("confirming sends only the new alerts (force=false) and reports each outcome", async () => {
    previewNotificationsMock.mockResolvedValue([ALERT, SMS, SENT]);
    dispatchNotificationsMock.mockResolvedValue([
      { ...ALERT, status: "delivered" },
      { ...ALERT, status: "delivered" },
      { ...ALERT, status: "delivered" },
      { ...SMS, status: "simulated" },
      { ...SMS, status: "simulated" },
    ]);
    asUser("RISK_MANAGER");
    renderPage();

    // The confirmation is an in-app dialog (a native window.confirm() is silently
    // suppressed in embedded browsers, which made this button do nothing there).
    const dialog = await openConfirm(/שליחה עכשיו \(2\)/, "שליחת התראות");
    expect(dialog).toHaveTextContent("התראה אחת לתיבת הדואר במערכת של משתמש אחד");
    expect(dialog).toHaveTextContent("התראה אחת ב-SMS/Push בהדמיה בלבד");
    expect(dispatchNotificationsMock).not.toHaveBeenCalled();
    await userEvent.click(within(dialog).getByRole("button", { name: "שליחה" }));

    expect(dispatchNotificationsMock).toHaveBeenCalledWith(false);
    const result = await screen.findByText("3 התראות נכנסו לתיבות הדואר במערכת · 2 הודמו (SMS/Push)");
    expect(result.closest(".MuiAlert-root")).toHaveClass("MuiAlert-standardSuccess");
  });

  it("canceling the dispatch confirm does not call dispatchNotifications", async () => {
    previewNotificationsMock.mockResolvedValue([ALERT]);
    asUser("ADMIN");
    renderPage();

    const dialog = await openConfirm(/שליחה עכשיו/, "שליחת התראות");
    await userEvent.click(within(dialog).getByRole("button", { name: "ביטול" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(dispatchNotificationsMock).not.toHaveBeenCalled();
  });

  it("the preview shows each alert's message, how it arrives and whether it was sent", async () => {
    previewNotificationsMock.mockResolvedValue([
      ALERT,
      SENT,
      { ...SMS, message: "אירוע בנכס עכו" },
      { ...ALERT, message: "אירוע בנכס יפו", delivery: "unreachable" },
    ]);
    asUser("CFO");
    renderPage();
    const row = async (text: string) => within((await screen.findByText(text)).closest("tr")!);

    expect((await row("אירוע בנכס חיפה")).getByText("תיבת דואר במערכת")).toBeInTheDocument();
    expect((await row("אירוע בנכס חיפה")).getByText("ממתין לשליחה")).toBeInTheDocument();
    expect((await row("אירוע בנכס אילת")).getByText(/^נשלח ב-\d{2}:\d{2}$/)).toBeInTheDocument();
    expect((await row("אירוע בנכס עכו")).getByText("הדמיה בלבד")).toBeInTheDocument();
    expect((await row("אירוע בנכס יפו")).getByText("אין משתמש תואם")).toBeInTheDocument();
    expect((await row("אירוע בנכס יפו")).getByText("לא ניתן לשליחה")).toBeInTheDocument();
    // The unreachable one isn't counted as waiting.
    expect(screen.getByRole("button", { name: "שליחה עכשיו (2)" })).toBeInTheDocument();
  });

  it("offers no re-send while nothing was sent yet", async () => {
    previewNotificationsMock.mockResolvedValue([ALERT]);
    asUser("ADMIN");
    renderPage();
    await screen.findByText("ממתין לשליחה");
    expect(screen.queryByRole("button", { name: "שליחה חוזרת" })).not.toBeInTheDocument();
  });

  it("when everything was sent, send is disabled and re-send asks separately, then forces", async () => {
    previewNotificationsMock.mockResolvedValue([SENT]);
    dispatchNotificationsMock.mockResolvedValue([{ ...SENT, status: "delivered" }]);
    asUser("ADMIN");
    renderPage();

    const dialog = await openConfirm(/שליחה חוזרת/, "שליחה חוזרת");
    expect(screen.getByText("שליחה עכשיו").closest("button")).toBeDisabled();
    expect(dialog).toHaveTextContent("גם למי שכבר קיבל אותן");
    await userEvent.click(within(dialog).getByRole("button", { name: "שליחה חוזרת" }));

    expect(dispatchNotificationsMock).toHaveBeenCalledWith(true);
    expect(await screen.findByText("התראה אחת נכנסה לתיבת הדואר במערכת")).toBeInTheDocument();
  });

  it.each([
    ["undeliverable", "אחת לא נמסרה (אין משתמש תואם)"],
    ["failed", "אחת נכשלה"],
  ])("warns when a record came back %s", async (status, text) => {
    previewNotificationsMock.mockResolvedValue([ALERT]);
    dispatchNotificationsMock.mockResolvedValue([{ ...ALERT, status }]);
    asUser("ADMIN");
    renderPage();
    await sendAndConfirm();
    expect((await screen.findByText(text)).closest(".MuiAlert-root")).toHaveClass("MuiAlert-standardWarning");
  });

  it("says nothing new was sent when the server returns no records", async () => {
    previewNotificationsMock.mockResolvedValue([ALERT]);
    dispatchNotificationsMock.mockResolvedValue([]);
    asUser("ADMIN");
    renderPage();
    await sendAndConfirm();
    const result = await screen.findByText(/אין התראות חדשות לשליחה/);
    expect(result.closest(".MuiAlert-root")).toHaveClass("MuiAlert-standardInfo");
  });

  it("refreshes the preview, log, navbar badge and mailbox queries after a send", async () => {
    previewNotificationsMock.mockResolvedValue([ALERT]);
    dispatchNotificationsMock.mockResolvedValue([{ ...ALERT, status: "delivered" }]);
    asUser("ADMIN");
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidate = vi.spyOn(client, "invalidateQueries");
    renderPage(client);
    await sendAndConfirm();
    await screen.findByText(/נכנסה לתיבת הדואר/);
    for (const key of ["notifications-preview", "nav-notifications-preview", "notifications-log", "emails"]) {
      expect(invalidate).toHaveBeenCalledWith({ queryKey: [key] });
    }
  });

  it("shows the server's own message when the send fails", async () => {
    previewNotificationsMock.mockResolvedValue([ALERT]);
    dispatchNotificationsMock.mockRejectedValue(serverError("שירות ההתראות כבוי"));
    asUser("ADMIN");
    renderPage();
    await sendAndConfirm();
    expect(await screen.findByText("שירות ההתראות כבוי")).toBeInTheDocument();
  });

  it("the log shows a Hebrew status and the alert's message", async () => {
    const entry = { ...ALERT, sent_at: "2026-12-29T08:00:00" };
    fetchNotificationLogMock.mockResolvedValue([
      { ...entry, log_id: 1, status: "delivered" },
      { ...entry, log_id: 2, status: "failed", message: "אירוע בנכס אילת" },
    ]);
    asUser("CFO");
    renderPage();
    expect(await screen.findByText("נמסר לתיבת הדואר")).toBeInTheDocument();
    expect(screen.getByText("נכשל")).toBeInTheDocument();
    expect(screen.getByText("אירוע בנכס אילת")).toBeInTheDocument();
  });

  it("does not claim there are no alerts before they load", () => {
    previewNotificationsMock.mockReturnValue(new Promise(() => {}));
    fetchNotificationLogMock.mockReturnValue(new Promise(() => {}));
    asUser("CFO");
    renderPage();
    expect(screen.queryByText(/אין כרגע התראות/)).not.toBeInTheDocument();
    expect(screen.queryByText("עדיין לא נשלחו התראות.")).not.toBeInTheDocument();
  });

  it("failed loads show errors rather than empty states, and can be retried", async () => {
    previewNotificationsMock.mockRejectedValueOnce(new Error("x"));
    fetchNotificationLogMock.mockRejectedValue(new Error("x"));
    fetchNotificationRecipientsMock.mockRejectedValue(new Error("x"));
    asUser("ADMIN");
    renderPage();
    const previewError = await screen.findByText("טעינת ההתראות הפעילות נכשלה.");
    expect(await screen.findByText("טעינת יומן ההתראות נכשלה.")).toBeInTheDocument();
    expect(await screen.findByText("טעינת הנמענים נכשלה.")).toBeInTheDocument();
    expect(screen.queryByText(/אין כרגע התראות/)).not.toBeInTheDocument();
    expect(screen.queryByText("עדיין לא נשלחו התראות.")).not.toBeInTheDocument();

    const alert = previewError.closest<HTMLElement>(".MuiAlert-root")!;
    await userEvent.click(within(alert).getByRole("button", { name: "ניסיון חוזר" }));
    expect(await screen.findByText("אין כרגע התראות סף פעילות הממתינות לניתוב.")).toBeInTheDocument();
  });

  it("reports a failed recipient delete", async () => {
    deleteNotificationRecipientMock.mockRejectedValue(new Error("x"));
    asUser("ADMIN");
    renderPage();
    await userEvent.click(await screen.findByLabelText("מחיקה"));
    const dialog = await screen.findByRole("dialog", { name: "מחיקת נמען" });
    await userEvent.click(within(dialog).getByRole("button", { name: "מחיקה" }));
    expect(await screen.findByText("מחיקת הנמען נכשלה.")).toBeInTheDocument();
  });
});
