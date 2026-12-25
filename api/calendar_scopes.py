"""Google Calendar permissions. All are optional at sign-in."""
# Read-only: when the owner is free.
CALENDAR_SCOPES = [
    "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
    "https://www.googleapis.com/auth/calendar.freebusy",
]
# Adding a hold when the owner clicks the button (api.calendar_holds).
CALENDAR_EVENT_SCOPES = ["https://www.googleapis.com/auth/calendar.events.owned"]
ALL_CALENDAR_SCOPES = CALENDAR_SCOPES + CALENDAR_EVENT_SCOPES
