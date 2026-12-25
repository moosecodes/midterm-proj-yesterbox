# Google Calendar availability

Draft Queue includes a read-only availability checker beside the original email and reply editor. It checks **all calendars owned by the signed-in Google account**, including hidden calendars. Shared calendars owned by other accounts are excluded.

## Google setup

1. In the Google Cloud project used by `credentials-web.json`, enable **Google Calendar API**.
2. Add these scopes to the OAuth consent configuration:
   - `https://www.googleapis.com/auth/calendar.calendarlist.readonly`
   - `https://www.googleapis.com/auth/calendar.freebusy`
   - `https://www.googleapis.com/auth/calendar.events.owned` (only for **Add hold to calendar**)
3. Restart the API after deploying the updated code. Existing users must sign in again and grant Calendar access. Old Gmail-only connections continue to work for Gmail, but Calendar checks require the additional consent. If the OAuth app is in testing, the account must be an allowed test user.
4. Open `/drafts`, select a message, and use **Calendar availability**. Choose a start, end, and meeting duration, then select **Check availability**.

The app uses its existing encrypted, account-scoped Google credential store. No new API key, database, or worker is needed for Calendar. Local OAuth redirect settings remain unchanged.

## Availability in generated replies

When an email asks for a date or time to meet, **Generate suggested reply** checks the same calendars and writes your availability into the reply:

| The sender | The reply |
| --- | --- |
| Offers a specific time | Says whether you are free then. If none of the times work, it suggests others. |
| Names one period on one day ("tomorrow between 3 and 5") | Suggests the first free time in it. |
| Names several days ("next week") | Lists free windows, for up to three days. |
| Asks when you are available | Lists free windows from the next five weekdays. |

- Without a stated time, windows are Monday to Friday, 9 AM to 5 PM in the browser's time zone. A meeting is assumed to take 30 minutes unless the email says otherwise.
- Times are read and written in the browser's time zone, unless the sender names another.
- OpenAI reads the email to work out which dates the sender means, which is one extra AI call for emails that appear to involve scheduling. Free/busy results are never sent to it: Yesterbox writes the availability sentences itself.
- If Calendar access is missing, a lookup fails, or the dates have passed, the reply keeps a placeholder and the page explains why.
- Questions a calendar cannot answer, such as a delivery date, keep their placeholder.
- Generating a reply never changes your calendar. Check the dates and times before saving the draft.

## Holding a time

When a reply states your availability, **Add hold to calendar** appears below it. Check the title, start and length, then select it. Nothing is added until you do.

- The hold is a tentative event on your main calendar. It blocks the time, has no guests and notifies no one. Google Calendar has no draft events.
- The time is checked again first. If you are no longer free, nothing is added.
- The reply then says the time is penciled in. If you had edited that sentence, your text is left alone and the page shows the sentence to add.
- Each email gets at most one hold, even if you select the button twice or a request is interrupted.
- Regenerating the reply keeps the hold and refers to its current time. If you deleted it in Google Calendar, a new time is suggested.
- Confirm, move or delete the hold in Google Calendar. Yesterbox does not remove it if you never send the reply.
- Without the events permission, availability still works, and the button asks you to reconnect Google.

## What the manual check means

- Inputs and displayed results use the browser's time zone; requests carry explicit UTC timestamps.
- The selected range can cover at most 14 days. Available windows must fit the selected meeting duration.
- Busy intervals from owned calendars are merged before free windows are calculated. All-day events and recurring events are handled by Google's free/busy service.
- The check includes evenings and weekends within the chosen range; it does not infer working hours or anyone else's availability.
- At most 20 available windows are displayed. Results include the check time and can become stale as calendars change.
- If any calendar fails or is omitted from Google's response, availability is reported as unknown rather than free. More than 50 owned calendars is explicitly unsupported.
- The app does not read event titles/descriptions, send calendar results to OpenAI, or change your calendar, except when you select **Add hold to calendar**. Results of the manual check are not saved or added to the reply. Availability in a generated reply is stored as part of that encrypted working reply.

## Validation

```bash
python -m pytest -q tests/test_calendar_availability.py tests/test_reply_availability.py tests/test_calendar_holds.py
npm --prefix frontend run test:ui
npm --prefix frontend run build
```

Automated tests mock Google. Before release, use a test account with two owned calendars, overlapping busy events, an all-day event, and a shared calendar owned by someone else. Verify the shared calendar is excluded, busy times merge, reconsent works, and a revoked permission never produces a free-time claim.

References: [Google free/busy API](https://developers.google.com/workspace/calendar/api/v3/reference/freebusy/query), [Google Calendar scopes](https://developers.google.com/workspace/calendar/api/auth).
