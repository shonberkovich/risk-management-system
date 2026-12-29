import AddIcon from "@mui/icons-material/Add";
import DeleteIcon from "@mui/icons-material/Delete";
import EditIcon from "@mui/icons-material/Edit";
import NotificationsActiveIcon from "@mui/icons-material/NotificationsActive";
import RefreshIcon from "@mui/icons-material/Refresh";
import SendIcon from "@mui/icons-material/Send";
import Alert from "@mui/material/Alert";
import Box from "@mui/material/Box";
import Button from "@mui/material/Button";
import Card from "@mui/material/Card";
import CardContent from "@mui/material/CardContent";
import Chip from "@mui/material/Chip";
import CircularProgress from "@mui/material/CircularProgress";
import IconButton from "@mui/material/IconButton";
import Stack from "@mui/material/Stack";
import Table from "@mui/material/Table";
import TableBody from "@mui/material/TableBody";
import TableCell from "@mui/material/TableCell";
import TableHead from "@mui/material/TableHead";
import TableRow from "@mui/material/TableRow";
import Tooltip from "@mui/material/Tooltip";
import Typography from "@mui/material/Typography";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import {
  deleteNotificationRecipient,
  dispatchNotifications,
  fetchNotificationLog,
  fetchNotificationRecipients,
  previewNotifications,
  type NotificationDelivery,
  type NotificationPreview,
  type NotificationRecipient,
  type NotificationStatus,
} from "../api/client";
import { apiErrorMessage } from "../api/errors";
import { useAuth } from "../auth/AuthContext";
import { useConfirmDialog } from "../components/ConfirmDialog";
import NotificationRecipientDialog from "../components/NotificationRecipientDialog";
import { DATA_TABLE_SX, NAME_CELL_SX, WRAP_CELL_CLASS } from "../components/responsiveTable";
import { ROLE_LABELS, formatDateTime, formatTime } from "../format";

const ALERT_TYPE_LABELS: Record<string, string> = {
  geographic_exposure: "חשיפה גיאוגרפית מרוכזת",
  incident_concentration: "ריכוז אירועים בנכס",
  critical_incident: "אירוע קריטי",
};
const SEVERITY_LABELS: Record<string, string> = { warning: "אזהרה", critical: "קריטי" };
const SEVERITY_COLOR: Record<string, "warning" | "error"> = { warning: "warning", critical: "error" };
const CHANNEL_LABELS: Record<string, string> = { EMAIL: "אימייל", SMS: "SMS", PUSH: "Push" };

const DELIVERY_LABELS: Record<NotificationDelivery, string> = {
  inbox: "תיבת דואר במערכת",
  simulated: "הדמיה בלבד",
  unreachable: "אין משתמש תואם",
};
const DELIVERY_COLOR: Record<NotificationDelivery, "info" | "default" | "error"> = {
  inbox: "info",
  simulated: "default",
  unreachable: "error",
};
const STATUS_LABELS: Record<NotificationStatus, string> = {
  delivered: "נמסר לתיבת הדואר",
  simulated: "הדמיה בלבד",
  undeliverable: "אין משתמש תואם",
  failed: "נכשל",
};
const STATUS_COLOR: Record<NotificationStatus, "success" | "default" | "warning" | "error"> = {
  delivered: "success",
  simulated: "default",
  undeliverable: "warning",
  failed: "error",
};

const MESSAGE_CELL_SX = { minWidth: { xs: 220, md: 280 } };

const alertCount = (n: number) => (n === 1 ? "התראה אחת" : `${n} התראות`);

/** Says who a send would really reach, before it happens. */
function confirmMessage(items: NotificationPreview[], intro: string): string {
  const inbox = items.filter((n) => n.delivery === "inbox");
  const people = new Set(inbox.map((n) => n.contact)).size;
  const simulated = items.filter((n) => n.delivery === "simulated").length;
  const parts = [intro];
  if (inbox.length > 0) {
    parts.push(
      `${alertCount(inbox.length)} ל${inbox.length === 1 ? "תיבת" : "תיבות"} הדואר במערכת של ${
        people === 1 ? "משתמש אחד" : `${people} משתמשים`
      }.`,
    );
  }
  if (simulated > 0) {
    parts.push(`${alertCount(simulated)} ב-SMS/Push בהדמיה בלבד: רישום ביומן, בלי הודעה לטלפון.`);
  }
  return parts.join(" ");
}

/** What a send actually did, from the statuses the server returned. */
function dispatchResult(sent: NotificationPreview[]): { severity: "success" | "info" | "warning"; text: string } {
  if (sent.length === 0) return { severity: "info", text: "לא נשלח דבר: אין התראות חדשות לשליחה." };
  const count = (status: NotificationStatus) => sent.filter((n) => n.status === status).length;
  const [delivered, simulated, undeliverable, failed] = [
    count("delivered"),
    count("simulated"),
    count("undeliverable"),
    count("failed"),
  ];
  const parts: string[] = [];
  if (delivered > 0) {
    parts.push(
      delivered === 1 ? "התראה אחת נכנסה לתיבת הדואר במערכת" : `${delivered} התראות נכנסו לתיבות הדואר במערכת`,
    );
  }
  if (simulated > 0) parts.push(`${simulated === 1 ? "אחת הודמה" : `${simulated} הודמו`} (SMS/Push)`);
  if (undeliverable > 0) {
    parts.push(`${undeliverable === 1 ? "אחת לא נמסרה" : `${undeliverable} לא נמסרו`} (אין משתמש תואם)`);
  }
  if (failed > 0) parts.push(failed === 1 ? "אחת נכשלה" : `${failed} נכשלו`);
  return {
    severity: undeliverable + failed > 0 ? "warning" : delivered > 0 ? "success" : "info",
    text: parts.join(" · "),
  };
}

function LoadError({ error, fallback, onRetry }: { error: unknown; fallback: string; onRetry: () => void }) {
  return (
    <Alert
      severity="error"
      sx={{ mb: 1.5 }}
      action={
        <Button color="inherit" size="small" onClick={onRetry}>
          ניסיון חוזר
        </Button>
      }
    >
      {apiErrorMessage(error, fallback)}
    </Alert>
  );
}

/** Title + full message: several alerts share a title, only the message names the property. */
function AlertTextCell({ title, message }: { title: string; message: string }) {
  return (
    <TableCell className={WRAP_CELL_CLASS} sx={MESSAGE_CELL_SX}>
      <Typography variant="body2" sx={{ fontWeight: 600 }}>
        {title}
      </Typography>
      <Typography variant="caption" color="text.secondary" display="block">
        {message}
      </Typography>
    </TableCell>
  );
}

const NOTIFICATIONS_ROLES = ["RISK_MANAGER", "CFO", "ADMIN"];
const RECIPIENTS_WRITE_ROLES = ["ADMIN"];

/** TODO_SPEC.md §5, "מסכי אינטגרציה והתראות" — the alert-routing preview, sending the alerts
 * (EMAIL goes to real users' mailboxes in this app; SMS/Push are simulated, see
 * services/notifications.py), the send log, and managing who alerts are routed to. */
export default function Notifications() {
  const { user } = useAuth();
  const queryClient = useQueryClient();
  const canRead = !!user && NOTIFICATIONS_ROLES.includes(user.role);
  const canManageRecipients = !!user && RECIPIENTS_WRITE_ROLES.includes(user.role);

  const [dialogRecipient, setDialogRecipient] = useState<NotificationRecipient | null>(null);
  const [dialogOpen, setDialogOpen] = useState(false);
  const [confirmDialog, confirm] = useConfirmDialog();

  const preview = useQuery({ queryKey: ["notifications-preview"], queryFn: previewNotifications, enabled: canRead });
  const log = useQuery({ queryKey: ["notifications-log"], queryFn: () => fetchNotificationLog(), enabled: canRead });
  const recipients = useQuery({
    queryKey: ["notification-recipients"],
    queryFn: fetchNotificationRecipients,
    enabled: canRead,
  });

  const refreshPreview = () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: ["notifications-preview"] }),
      queryClient.invalidateQueries({ queryKey: ["nav-notifications-preview"] }), // Navbar's badge
    ]);

  const dispatchMutation = useMutation({
    mutationFn: (force: boolean) => dispatchNotifications(force),
    // Also after a failure: part of the batch may have gone out before the error.
    onSettled: () => {
      refreshPreview();
      queryClient.invalidateQueries({ queryKey: ["notifications-log"] });
      queryClient.invalidateQueries({ queryKey: ["emails"] }); // mail lists + unread badges
    },
  });

  const removeRecipientMutation = useMutation({
    mutationFn: deleteNotificationRecipient,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["notification-recipients"] });
      refreshPreview();
    },
  });

  if (!canRead) {
    return <Alert severity="error">מסך זה זמין למנהלי סיכונים, סמנכ"לי כספים ומנהלי מערכת בלבד.</Alert>;
  }

  const openCreate = () => {
    setDialogRecipient(null);
    setDialogOpen(true);
  };
  const openEdit = (r: NotificationRecipient) => {
    setDialogRecipient(r);
    setDialogOpen(true);
  };

  const alerts = preview.data ?? [];
  // Unreachable targets never count as waiting, or the button could never settle.
  const reachable = alerts.filter((n) => n.delivery !== "unreachable");
  const waiting = reachable.filter((n) => n.last_sent_at === null);
  const unreachableCount = alerts.length - reachable.length;
  const someAlreadySent = waiting.length < reachable.length;
  const sendBusy = dispatchMutation.isPending || preview.isFetching;
  const result = dispatchMutation.isSuccess ? dispatchResult(dispatchMutation.data) : null;

  const sendNew = async () => {
    const confirmed = await confirm({
      title: "שליחת התראות",
      message: confirmMessage(waiting, "יישלחו רק התראות שעוד לא נשלחו:"),
      confirmLabel: "שליחה",
    });
    if (confirmed) dispatchMutation.mutate(false);
  };
  const resendAll = async () => {
    const confirmed = await confirm({
      title: "שליחה חוזרת",
      message: confirmMessage(reachable, "כל ההתראות הפעילות יישלחו שוב, גם למי שכבר קיבל אותן:"),
      confirmLabel: "שליחה חוזרת",
    });
    if (confirmed) dispatchMutation.mutate(true);
  };

  return (
    <Stack spacing={3}>
      <Stack direction="row" spacing={1} alignItems="center">
        <NotificationsActiveIcon color="primary" fontSize="large" />
        <Box>
          <Typography variant="h5" sx={{ fontWeight: 700 }}>
            התראות
          </Typography>
          <Typography variant="caption" color="text.secondary">
            ניתוב התראות סף (חשיפה גיאוגרפית, ריכוז אירועים, אירועים קריטיים) לנמענים. אימייל נכנס לתיבת הדואר
            במערכת של המשתמש עם אותה כתובת, ואם אין כזה, של כל המשתמשים הפעילים באותו תפקיד. SMS ו-Push הם הדמיה
            בלבד.
          </Typography>
        </Box>
      </Stack>

      {preview.data && preview.data.length === 0 && !preview.isError && !dispatchMutation.data && (
        <Alert severity="success">אין כרגע התראות סף פעילות הממתינות לניתוב.</Alert>
      )}

      <Card variant="outlined">
        <CardContent>
          <Stack direction="row" justifyContent="space-between" alignItems="center" flexWrap="wrap" useFlexGap spacing={1} sx={{ mb: 1.5 }}>
            <Typography variant="subtitle2" sx={{ fontWeight: 700 }}>
              תצוגה מקדימה — מי מקבל התראה כרגע{preview.data ? ` (${alerts.length})` : ""}
            </Typography>
            <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
              <Button
                size="small"
                startIcon={<RefreshIcon />}
                onClick={() => preview.refetch()}
                disabled={preview.isFetching}
              >
                רענון
              </Button>
              {someAlreadySent && (
                <Button size="small" variant="outlined" disabled={sendBusy} onClick={resendAll}>
                  שליחה חוזרת
                </Button>
              )}
              <Button
                size="small"
                variant="contained"
                color="warning"
                startIcon={<SendIcon />}
                disabled={sendBusy || waiting.length === 0}
                onClick={sendNew}
              >
                {waiting.length > 0 ? `שליחה עכשיו (${waiting.length})` : "שליחה עכשיו"}
              </Button>
            </Stack>
          </Stack>

          {result && (
            <Alert severity={result.severity} sx={{ mb: 1.5 }}>
              {result.text}
            </Alert>
          )}
          {dispatchMutation.isError && (
            <Alert severity="error" sx={{ mb: 1.5 }}>
              {apiErrorMessage(dispatchMutation.error, "שליחת ההתראות נכשלה.")}
            </Alert>
          )}
          {preview.isError && (
            <LoadError
              error={preview.error}
              fallback="טעינת ההתראות הפעילות נכשלה."
              onRetry={() => preview.refetch()}
            />
          )}
          {reachable.length > 0 && waiting.length === 0 && !result && (
            <Typography variant="body2" color="text.secondary" sx={{ mb: 1.5 }}>
              אין התראות חדשות: כולן כבר נשלחו ב-24 השעות האחרונות.
            </Typography>
          )}
          {unreachableCount > 0 && (
            <Alert severity="warning" sx={{ mb: 1.5 }}>
              {unreachableCount === 1 ? "התראה אחת לא תגיע" : `${unreachableCount} התראות לא יגיעו`} לאיש: אין משתמש
              פעיל עם הכתובת או עם התפקיד של הנמען.
            </Alert>
          )}

          {!preview.data ? (
            !preview.isError && <CircularProgress size={20} />
          ) : alerts.length > 0 ? (
            <Box sx={{ overflowX: "auto" }}>
              <Table size="small" sx={DATA_TABLE_SX}>
                <TableHead>
                  <TableRow>
                    <TableCell>סוג התראה</TableCell>
                    <TableCell>חומרה</TableCell>
                    <TableCell>פירוט</TableCell>
                    <TableCell>נמען</TableCell>
                    <TableCell>ערוץ</TableCell>
                    <TableCell>אופן קבלה</TableCell>
                    <TableCell>מצב</TableCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  {alerts.map((n, idx) => (
                    <TableRow key={idx}>
                      <TableCell>{ALERT_TYPE_LABELS[n.alert_type] ?? n.alert_type}</TableCell>
                      <TableCell>
                        <Chip size="small" label={SEVERITY_LABELS[n.severity] ?? n.severity} color={SEVERITY_COLOR[n.severity]} />
                      </TableCell>
                      <AlertTextCell title={n.title} message={n.message} />
                      <TableCell className={WRAP_CELL_CLASS} sx={NAME_CELL_SX}>
                        {n.recipient_name} ({ROLE_LABELS[n.recipient_role] ?? n.recipient_role})
                      </TableCell>
                      <TableCell>{CHANNEL_LABELS[n.channel] ?? n.channel}</TableCell>
                      <TableCell>
                        <Chip size="small" variant="outlined" label={DELIVERY_LABELS[n.delivery]} color={DELIVERY_COLOR[n.delivery]} />
                      </TableCell>
                      <TableCell>
                        {n.delivery === "unreachable" ? (
                          <Chip size="small" label="לא ניתן לשליחה" />
                        ) : n.last_sent_at ? (
                          <Chip
                            size="small"
                            // Always within the last 24 hours, so the hour is enough; the date would widen the table.
                            label={`נשלח ב-${formatTime(n.last_sent_at)}`}
                            title={formatDateTime(n.last_sent_at)}
                            color="success"
                          />
                        ) : (
                          <Chip size="small" label="ממתין לשליחה" color="warning" />
                        )}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </Box>
          ) : (
            <Typography variant="body2" color="text.secondary">
              אין כרגע התראות סף פעילות.
            </Typography>
          )}
        </CardContent>
      </Card>

      <Card variant="outlined">
        <CardContent>
          <Typography variant="subtitle2" sx={{ fontWeight: 700, mb: 1.5 }}>
            יומן התראות שנשלחו{log.data ? ` (${log.data.length})` : ""}
          </Typography>
          {log.isError && (
            <LoadError error={log.error} fallback="טעינת יומן ההתראות נכשלה." onRetry={() => log.refetch()} />
          )}
          {!log.data ? (
            !log.isError && <CircularProgress size={20} />
          ) : log.data.length > 0 ? (
            <Box sx={{ overflowX: "auto" }}>
              <Table size="small" sx={DATA_TABLE_SX}>
                <TableHead>
                  <TableRow>
                    <TableCell>נשלח בתאריך</TableCell>
                    <TableCell>סוג</TableCell>
                    <TableCell>חומרה</TableCell>
                    <TableCell>פירוט</TableCell>
                    <TableCell>נמען</TableCell>
                    <TableCell>ערוץ</TableCell>
                    <TableCell>יעד</TableCell>
                    <TableCell>סטטוס</TableCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  {log.data.map((l) => (
                    <TableRow key={l.log_id} hover>
                      <TableCell>{formatDateTime(l.sent_at)}</TableCell>
                      <TableCell>{ALERT_TYPE_LABELS[l.alert_type] ?? l.alert_type}</TableCell>
                      <TableCell>
                        <Chip size="small" label={SEVERITY_LABELS[l.severity] ?? l.severity} color={SEVERITY_COLOR[l.severity]} />
                      </TableCell>
                      <AlertTextCell title={l.title} message={l.message} />
                      <TableCell className={WRAP_CELL_CLASS} sx={NAME_CELL_SX}>
                        {l.recipient_name}
                      </TableCell>
                      <TableCell>{CHANNEL_LABELS[l.channel] ?? l.channel}</TableCell>
                      <TableCell sx={{ direction: "ltr", textAlign: "right" }}>{l.contact}</TableCell>
                      <TableCell>
                        <Chip size="small" label={STATUS_LABELS[l.status] ?? l.status} color={STATUS_COLOR[l.status] ?? "default"} />
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </Box>
          ) : (
            <Typography variant="body2" color="text.secondary">
              עדיין לא נשלחו התראות.
            </Typography>
          )}
        </CardContent>
      </Card>

      <Card variant="outlined">
        <CardContent>
          <Stack direction="row" justifyContent="space-between" alignItems="center" flexWrap="wrap" useFlexGap spacing={1} sx={{ mb: 1.5 }}>
            <Typography variant="subtitle2" sx={{ fontWeight: 700 }}>
              נמענים{recipients.data ? ` (${recipients.data.length})` : ""}
            </Typography>
            {canManageRecipients && (
              <Button size="small" variant="outlined" startIcon={<AddIcon />} onClick={openCreate}>
                נמען חדש
              </Button>
            )}
          </Stack>
          {recipients.isError && (
            <LoadError
              error={recipients.error}
              fallback="טעינת הנמענים נכשלה."
              onRetry={() => recipients.refetch()}
            />
          )}
          {removeRecipientMutation.isError && (
            <Alert severity="error" sx={{ mb: 1.5 }}>
              {apiErrorMessage(removeRecipientMutation.error, "מחיקת הנמען נכשלה.")}
            </Alert>
          )}
          {!recipients.data ? (
            !recipients.isError && <CircularProgress size={20} />
          ) : (
            <Box sx={{ overflowX: "auto" }}>
              <Table size="small" sx={DATA_TABLE_SX}>
                <TableHead>
                  <TableRow>
                    <TableCell>שם</TableCell>
                    <TableCell>תפקיד</TableCell>
                    <TableCell>ערוצים</TableCell>
                    <TableCell>סף חומרה</TableCell>
                    <TableCell>סטטוס</TableCell>
                    {canManageRecipients && <TableCell align="left">פעולות</TableCell>}
                  </TableRow>
                </TableHead>
                <TableBody>
                  {recipients.data.map((r) => (
                    <TableRow key={r.recipient_id} hover>
                      <TableCell className={WRAP_CELL_CLASS} sx={NAME_CELL_SX}>
                        {r.display_name}
                      </TableCell>
                      <TableCell>
                        <Chip size="small" label={ROLE_LABELS[r.role] ?? r.role} />
                      </TableCell>
                      <TableCell>{r.channels.map((c) => CHANNEL_LABELS[c] ?? c).join(", ")}</TableCell>
                      <TableCell>{r.min_severity === "critical" ? "קריטי בלבד" : "אזהרה ומעלה"}</TableCell>
                      <TableCell>
                        <Chip size="small" label={r.is_active ? "פעיל" : "לא פעיל"} color={r.is_active ? "success" : "default"} />
                      </TableCell>
                      {canManageRecipients && (
                        <TableCell align="left">
                          <Tooltip title="עריכה">
                            <IconButton size="small" onClick={() => openEdit(r)}>
                              <EditIcon fontSize="small" />
                            </IconButton>
                          </Tooltip>
                          <Tooltip title="מחיקה">
                            <IconButton
                              size="small"
                              disabled={removeRecipientMutation.isPending}
                              onClick={async () => {
                                const confirmed = await confirm({
                                  title: "מחיקת נמען",
                                  message: `למחוק את הנמען "${r.display_name}"?`,
                                  confirmLabel: "מחיקה",
                                  destructive: true,
                                });
                                if (confirmed) removeRecipientMutation.mutate(r.recipient_id);
                              }}
                            >
                              <DeleteIcon fontSize="small" />
                            </IconButton>
                          </Tooltip>
                        </TableCell>
                      )}
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </Box>
          )}
        </CardContent>
      </Card>

      <NotificationRecipientDialog open={dialogOpen} recipient={dialogRecipient} onClose={() => setDialogOpen(false)} />
      {confirmDialog}
    </Stack>
  );
}
