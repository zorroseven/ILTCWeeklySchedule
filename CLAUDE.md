# ILTC Weekly Schedule - notes for Claude

Copies the week's chatter schedule from the ILTC scheduling site (in Chrome)
into Infloww's Employees > Shift schedule, by reading both apps through the
OS accessibility tree and driving the real mouse/keyboard. See README.md for
the file layout. Runs on Windows (uiautomation) and macOS (mac_auto.py, the
same API on the Mac accessibility tree) - keep the Windows version working,
and put Mac-specific code beside it (`if MAC:`), not in place of it.

## How the user wants it run
- Speed first (goal ~1 min per account). Skip what is already right; only
  fix what differs from the site. No read-back/verification passes and no
  extra Settings round trips unless asked.
- Delete wrong shifts BEFORE creating. A wrong chatter's schedule is always
  deleted with one "This and all future shifts" (the delete box defaults to
  "This shift only" - select the radio via accessibility and check it), then
  one refresh + delete pass for a second old repeat. Never day by day.
- Create from the empty grey strip in the creator's day box (creator + date
  prefilled), click the blue time preset, type the employee. One-day shift =
  just OK; multi-day = Repeat weekly + days + end date.
- Test on a few accounts (e.g. 29-33), never all 43 unless asked. Time only
  the Infloww work per account, not the site reading.

## Shift times
Infloww zone UTC+01:00 in the current config (the original default was
UTC+02:00, EU). Grave 10:00-18:00, Afternoon 18:00-02:00, Main 02:00-10:00
with day_offset 1: the site's days are EST, so the site's Main is the NEXT
day in Infloww. The site's Saturday Main becomes a one-day shift on next
week's Sunday; this week's Sunday 02:00 Main belongs to last week and is
never deleted (schedule_shared.carried_in). Changing the zone or slot times
makes every existing shift look wrong, so don't change them unasked.

## Creator codes (site account -> Infloww creator)
- A code with a Main/Free family means the non-free one unless the account
  says Free ("DSTY" = DSTY Main).
- Spooky = SPK VIP. Athena = ATH (resolves to ATH VIP). Athena Free = ATH FREE.
- Trippie Bri = TRI VIP, TrippieBRI FREE* = TRI FREE, TrippieBri OFTV* =
  TRI OFTV. Never plain "TRI - trippie bri".
- Cluelo Paid = CLU PAID, Bianca = BIANCA, Izzy = IZZY, Eva Elfie FREE* =
  EVA 2 (user unsure).
Codes live in schedule_config.json next to the installed app (close the app
before editing it; it overwrites the file).

## Infloww quirks found the hard way
- Calendar day LABELS can be a day off from the shift cards under them
  (seen 2026-11-28 on a PC set to UTC-06:00 with Infloww on UTC+01:00:
  labels "Sat 28 .. Fri 4" over the shifts of Sun 29 .. Sat 5). The shift
  grid is Sunday-first; clicking a day box fills the Create form with the
  LABEL's date. infloww_core keeps both per page (_VIEW "start" = label
  date for clicking, "grid" = real date for reading/deleting). If dates look
  a day off, hover a card - its tooltip shows the real date - before
  changing code.
- Infloww must be maximized on the MAIN screen: the code uses screen
  positions (top bar y < 70, header y > 300). A window moved to a second
  monitor fails with "Infloww is open but its page did not load".
- Infloww drops its accessibility tree when nobody reads it; _awake /
  _wait_page_loaded wake it with a click on the page heading.
- A shift's details popup left open by the mouse covers the week arrow -
  move the mouse off the calendar before paging.
- Overnight shifts (18:00-02:00) are also drawn on the next day.

## Building and installing (Windows)
`powershell -ExecutionPolicy Bypass -File build.ps1` builds
dist\ILTC WEEKLY SCHEDULE (needs `pip install pyinstaller` in .venv). The
user runs the installed copy in %LOCALAPPDATA%\Programs\ILTC WEEKLY SCHEDULE:
copy the new exe, _internal\ and worker\ there, keeping its
schedule_config.json and logs. The worker can be run from source for
testing: `schedule_worker.py --pick job.json` (read the site) and
`--sync-batch job.json` (jobs with dry_run true = preview).

## macOS (branch mac-port)
- mac_auto.py stands in for `uiautomation` (AX roles mapped to UIA control
  type names); uia_util/infloww_core/site_core pick it when MAC.
- Repo lives in ~/Developer (not Documents: macOS blocks a homemade app from
  Documents without asking). `bash mac/make_app.sh` makes
  ~/Applications/ILTC WEEKLY SCHEDULE.app; it needs Accessibility in System
  Settings. Re-running make_app.sh re-signs the app and macOS forgets that
  permission - avoid unless needed; the app runs the repo's code directly.
- Testing from Claude: the shell has no Accessibility permission, so run code
  through the app: `bash mac/run_probe.sh py script.py` (or worker args like
  `--pick job.json`); output in mac/probe-out/.
- While an Infloww form (modal) is open, Chromium on a Mac hides everything
  outside it from accessibility - dropdown lists included - and the employee
  list ignores arrow keys. infloww_core finds such a list by hit-testing
  (mac_auto.hidden_popup) and clicks rows by position, checking the result
  inside the form (_mac_pick, _mac_choose). The time picker fallback
  (_set_time, used only when no blue preset matches) is not ported.
- Forms zoom open; _settled waits before reading positions on a Mac.
- Weekday ticks are read from the button's "_active_" CSS class, not pixels.
- The "Shift assignment details" Confirm box (employee not yet on the
  creator) hides the form from accessibility and comes ~0.7 s after OK, so
  _after_ok watches 1.5 s before believing the form closed (else shifts are
  logged as created but never saved). With no blue preset, the Mac reopens
  the form once instead of using the time picker.
- While a form is open the page's tree holds ONLY that form (no "app"
  element), so _portals then uses the page itself as the holder. A small
  140x120 "Create shift(s)" popup by a day box is not the form (_dialog
  wants it wider than 250 on a Mac). If the calendar can't be read, _header
  presses Esc and closes boxes once before giving up.
- The employee list opens above the field and shrinks as typing filters it:
  _mac_popup waits for two equal readings. A first click on the field may
  only close a date picker left open by _set_date, so _mac_pick clicks again.
- ILTC_TRACE=<file> makes infloww_core._trace log create/pick details.
- Verified 2026-12-05: accounts 29-33 cleared and rebuilt from the site
  (all five read back right after a few passes; ~95 s per account from
  empty). Earlier: a real Run on Zoey (UTC+01:00) - delete all future,
  repeat and one-day creates, next-Sunday Main - read back matching the
  site.
