# Google Calendar availability

Draft Queue includes a read-only availability checker beside the original email and reply editor. It checks **all calendars owned by the signed-in Google account**, including hidden calendars. Shared calendars owned by other accounts are excluded.

## Google setup

1. In the Google Cloud project used by `credentials-web.json`, enable **Google Calendar API**.
2. Add these scopes to the OAuth consent configuration:
   - `https://www.googleapis.com/auth/calendar.calendarlist.readonly`
   - `https://www.googleapis.com/auth/calendar.freebusy`
3. Restart the API after deploying the updated code. Existing users must sign in again and grant Calendar access. Old Gmail-only connections continue to work for Gmail, but Calendar checks require the additional consent. If the OAuth app is in testing, the account must be an allowed test user.
4. Open `/drafts`, select a message, and use **Calendar availability**. Choose a start, end, and meeting duration, then select **Check availability**.

The app uses its existing encrypted, account-scoped Google credential store. No new API key, database, or worker is needed for Calendar. Local OAuth redirect settings remain unchanged.

## What the feedback means

- Inputs and displayed results use the browser's time zone; requests carry explicit UTC timestamps.
- The selected range can cover at most 14 days. Available windows must fit the selected meeting duration.
- Busy intervals from owned calendars are merged before free windows are calculated. All-day events and recurring events are handled by Google's free/busy service.
- The check includes evenings and weekends within the chosen range; it does not infer working hours or anyone else's availability.
- At most 20 available windows are displayed. Results include the check time and can become stale as calendars change.
- If any calendar fails or is omitted from Google's response, availability is reported as unknown rather than free. More than 50 owned calendars is explicitly unsupported.
- The app does not read event titles/descriptions, save calendar results, send them to OpenAI, insert them into replies automatically, or create/update events. Review the windows and add relevant times to your working reply yourself.

## Validation

```bash
python -m pytest -q tests/test_calendar_availability.py
npm --prefix frontend run test:ui
npm --prefix frontend run build
```

Automated tests mock Google. Before release, use a test account with two owned calendars, overlapping busy events, an all-day event, and a shared calendar owned by someone else. Verify the shared calendar is excluded, busy times merge, reconsent works, and a revoked permission never produces a free-time claim.

References: [Google free/busy API](https://developers.google.com/workspace/calendar/api/v3/reference/freebusy/query), [Google Calendar scopes](https://developers.google.com/workspace/calendar/api/auth).
