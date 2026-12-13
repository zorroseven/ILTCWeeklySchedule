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
- Overnight shifts (18:00-02:00) sit under their own date's LABEL, the
  others on the Sunday-first grid (hover-checked 2026-12-05, CST Mac): where
  labels and grid differ, a night shift is one column right of a day shift
  of the same date, and Saturday's night shift is on the NEXT page.
  _day_at/read_shifts/_find_card take the kind into account.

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
- Speed work 2026-12-05 (Maddie #33, wiped -> filled 85 s -> ~19-20 s):
  - The Create form always lands at the same place, so the time button,
    employee field, list row, "No repeat" and "On" positions are remembered
    per form rect (_form_key). Every remembered click is checked: times
    via _times_shown, the employee via its tag, the list only clicked once
    hit-testing shows it is open (a click there without it hits the form).
  - The form's reported rect can stay frozen a few points off after the
    zoom; _near_form accepts within 25 points. Infloww sometimes opens a
    small ~280-wide "Create shift(s)" popup instead: Esc and click again.
  - Day boxes are clicked in the gap above the first card (_TOP_STRIP),
    which never moves - the strip under the cards moves as cards land.
    The cursor jumps there (no hover popups on the way). The calendar
    ignores clicks ~0.15 s after a save: wait, then re-click every 0.3 s
    while nothing opened.
  - A save is "done" on a new "successfully created" message below the
    ones seen before (or more messages than saves in the last 5 s), else
    after 0.55 s; a Confirm box later than that is answered by the next
    create (_late_confirm).
  - Pressing weekday buttons through accessibility is applied late, so
    reading them back unticked days again (wrong days saved) - they are
    mouse clicks. Text is typed as one key event (mac_auto.TypeString).
  - mac_auto.frontmost_pid asks accessibility: NSWorkspace's answer goes
    stale without a run loop (cost 0.45 s per create).
  - A day 7 in a group (next Sunday, e.g. the site's Saturday Main) rides
    on the repeat: Sunday ticked, ending next Sunday. Only the test script
    merges that so far; schedule_worker still makes it separately.
  - Fixed the same day: night shifts were read a day late (see the
    overnight quirk above). A "+N more" list closes with its x (Esc rarely
    does on a Mac); page turns wait for the header to change, not 1.5 s;
    schedule_worker makes Saturday-only shifts last (fewer page turns).
    Maddie real run: refill from empty 36.5 s, 2 wrong shifts fixed 23.8 s,
    a check with nothing to do 10.5 s (site reading not counted).
  - Remove model weekly button (app, job "remove"): the Test run's
    deleting with nothing added after (last week's Sunday Main is put
    back; next Sunday's early shift is deleted even with no site Main).
    Runs on accounts the site has blank too.
  - A just-started Infloww (Mac) shows Employees as a closed sidebar
    section: hovering shows nothing, a click opens it
    (_open_employees_item; Dashboard first if Employees is not there).
  - Test run button (app): wipes EVERY shift of the week (job "wipe"),
    last week's Sunday Main put back as it was, then the site's full
    schedule; logs "wiped in" / "filled in". Maddie: 32 s + 25 s.
  - A delete reads the shift's popup ("Repeats: Weekly on ..., until ...")
    to know which days it took (_days_covered); delete_wrong deletes a
    second old repeat right away instead of after a refresh.
  - The FIRST click on a time button was unchecked and once saved
    Infloww's default 09:00-17:00 (Piikac on Maddie): every preset click
    is now checked, and the times are checked once more before OK.
- Verified 2026-12-05: accounts 29-33 cleared and rebuilt from the site
  (all five read back right after a few passes; ~95 s per account from
  empty). Earlier: a real Run on Zoey (UTC+01:00) - delete all future,
  repeat and one-day creates, next-Sunday Main - read back matching the
  site.
