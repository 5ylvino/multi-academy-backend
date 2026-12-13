# Expo push notifications for the mobile app

The mobile app (Expo, `multi-academy-mobile-app`) registers each phone with `PUT /api/v1/me/push-devices`. The worker then sends every inbox notice and every announcement that goes live to the right phones through Expo's push service, which relays to Apple (APNs) and Google (FCM).

| Setting | Value |
| --- | --- |
| `MASMS_PUSH_PROVIDER` | `expo` to send; `none` (default) keeps registrations but sends nothing |
| `MASMS_EXPO_ACCESS_TOKEN` | Optional. Needed only when **enhanced push security** is on in the Expo project |

**Where the keys go:** the API's settings (`MASMS_*`): `.env` locally, the host's secret manager in production, never git. Restart the API and the worker after changing one. The full commented list is in [.env.example](../../.env.example).

**How to set it up**

1. Create an account at expo.dev and an EAS project for the app (`eas init` in the app's folder). The project id goes in the app's `app.json` (`extra.eas.projectId`).
2. Apple: `eas credentials` creates the APNs key for the iOS bundle id (needs the Apple Developer account). Google: upload the FCM V1 service account key for the Android package in the Expo project's **Credentials** page.
3. Recommended: turn on **enhanced push security** in the Expo project's settings, create an access token there (**Access tokens → Create**), and set it as `MASMS_EXPO_ACCESS_TOKEN`. Without it, anyone holding a phone's push token could send to that phone.
4. Set `MASMS_PUSH_PROVIDER=expo` and restart the API and the worker.

**What is sent**

- Inbox notices (messages, report cards, attendance, invoices, ...). Health and safeguarding notices show only "You have a new notice" on the lock screen; message and payslip notices never show their content. The app icon's badge is the unread notice count.
- Announcements: the school's name and the title, once, when they go live (scheduled ones at their publish time). Withdrawn ones, and any more than a day late because the worker was down, are not sent.
- Only to phones whose sign-in is still live and whose account is active. Signing out, a password change or the school signing someone out stops pushes to that phone straight away.

**Good to know**

- Expo's push service is free. It accepts 600 notifications a second per project; the worker sends in batches of 100.
- Every 15 minutes the worker reads Expo's delivery receipts and drops phones the app was removed from (`DeviceNotRegistered`). Phones that haven't opened the app for 120 days are dropped too.
- If Expo is down, the outbox retries with backoff; a retry can buzz a phone twice, which is the right trade for school notices.
- Logs: `push.unreachable`, `push.failed` (Expo refused the request), `push.refused` (one message refused, with Expo's error code). No names or notice text are logged.

---

All external services: [index](./README.md).
