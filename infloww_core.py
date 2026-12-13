"""
Drives Infloww's Employees > Shift schedule page through Windows UI
Automation: filter the calendar to one creator, read every shift in the
week, create weekly-repeating shifts and delete ones that should not be
there.

Infloww is Electron, so its page text comes through the accessibility
tree exactly. The one thing the tree does not expose is which weekday
buttons are ticked in the repeat options; that is read from the button's
colour (ticked = solid blue).
"""
import re
import os
import time
import datetime

from schedule_shared import (infloww_windows, INFLOWW_CLOSED, parse_clock, clock_12h,
                             norm_name, DAY_NAMES)
from uia_util import (auto, MAC, dfs, find, find_all, name_of, rect, center, visible, activate, bring_to_front,
                      wait_for, click, hover, type_text, select_all_and_type, pixel)

_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DAY_NUM = re.compile(r"(?<!\d)(\d{1,2})(?!\d)")


class InflowwError(RuntimeError):
    pass


class ShiftGone(InflowwError):
    """The shift to delete is not on the calendar any more - usually taken
    by an earlier "This and all future shifts" of the same repeat."""


class EmployeeProblem(InflowwError):
    """A create that failed in a way a deactivated employee would cause -
    worth checking Manage employees and trying again."""
    def __init__(self, employee, message):
        super().__init__(message)
        self.employee = employee


class EmployeeNotPicked(EmployeeProblem):
    pass


class ShiftRejected(EmployeeProblem):
    """OK was pressed but the Create form stayed open. `said` is any new
    text Infloww showed (field errors, a toast)."""
    def __init__(self, employee, said):
        said = [s for s in said if s][:4]
        message = "Infloww did not accept the shift (the form stayed open)"
        if said:
            message += " - Infloww said: " + " | ".join(said)
        super().__init__(employee, message)
        self.said = said


# --- window and page --------------------------------------------------------

def get_window():
    wins = infloww_windows()
    if not wins:
        raise InflowwError(INFLOWW_CLOSED)
    for hwnd, title, cls in wins:
        if title == "Infloww Home":
            return auto.ControlFromHandle(hwnd)
    for hwnd, title, cls in wins:
        if "Messages" not in title:
            return auto.ControlFromHandle(hwnd)
    return auto.ControlFromHandle(wins[0][0])


_TZ_LABEL = re.compile(r"^UTC[+-]\d\d:\d\d$")


def _y0(window):
    """Screen y of the window's top. The heights below were measured on a
    maximized Windows window (top at 0); on a Mac the window starts under
    the menu bar, so they count from the window's own top there."""
    return rect(window)[1] if MAC else 0


def _top_bar_timezone(window):
    return find(window, lambda n: _TZ_LABEL.match(name_of(n)) is not None
                and rect(n)[1] - _y0(window) < 70 and visible(n), 25)


def _tz_dropdown(window):
    """Open Settings from the top bar and return the Regular time zone
    dropdown's current-value text."""
    if find(window, lambda n: name_of(n) == "Regular time zone" and visible(n)) is None:
        tz = _top_bar_timezone(window)
        if tz is None:
            # Something is covering the top bar (a popup or dialog) - Esc
            # closes most of them.
            auto.SendKeys("{Esc}", waitTime=0.8)
            tz = _top_bar_timezone(window)
        if tz is None:
            raise InflowwError("could not find the time zone in Infloww's top bar - "
                               "is a popup or dialog open in Infloww?")
        click(tz, 1.5)
    heading = wait_for(lambda: find(window, lambda n: n.ControlTypeName == "TextControl"
                                    and name_of(n) == "Regular time zone" and visible(n)), 6)
    if heading is None:
        raise InflowwError("clicking the time zone did not open Settings")
    hl, ht, hr, hb = rect(heading)
    current = find(window, lambda n: n.ControlTypeName == "TextControl" and visible(n)
                   and name_of(n).startswith("(UTC") and abs(rect(n)[0] - hl) < 40
                   and hb < rect(n)[1] < hb + 70)
    if current is None:
        raise InflowwError("could not find the Regular time zone dropdown")
    return current


def _close_settings(window):
    """The X in the Settings page's top-right corner."""
    settings = find(window, lambda n: n.ControlTypeName == "TextControl" and name_of(n) == "Settings"
                    and visible(n) and rect(n)[1] - _y0(window) < 140)
    st = rect(settings)[1] if settings is not None else 87 + _y0(window)
    closers = [n for n in find_all(window, lambda n: n.ControlTypeName == "ImageControl" and visible(n))
               if abs(rect(n)[1] - st) < 25 and rect(n)[0] > rect(window)[2] - 120]
    if closers:
        click(max(closers, key=lambda n: rect(n)[0]), 1.5)
    else:
        auto.SendKeys("{Esc}", waitTime=1.0)


# The exact Settings zone to use per offset: ones without daylight saving.
# A zone that has it (Guadalajara/Mexico City, "... Time (US ...)") moves
# weekly-repeating shifts an hour when its clocks change - seen on
# 2026-10-25: 02:00-10:00 repeats came out as 01:00-09:00.
FIXED_ZONES = {
    "UTC-05:00": "(UTC-05:00) Bogota, Lima, Quito",
    "UTC-06:00": "(UTC-06:00) Central America",
    "UTC+02:00": "(UTC+02:00) Harare, Pretoria",
}


def ensure_timezone(window, want, force=False):
    """Make Settings > Your preferences > Regular time zone the fixed zone
    for `want` (e.g. "UTC-06:00" -> "(UTC-06:00) Central America"); for an
    offset not in FIXED_ZONES, any "(UTC-06:00) ..." zone without
    "Time (" will do. Shift times are entered in that zone, so this
    happens before anything else. Returns the zone it was set to before.

    Checked in Settings, not the top bar, which does not always agree with
    the zone picked.
    """
    if want.startswith("UTC") and not force:
        top = _top_bar_timezone(window)
        if top is not None and name_of(top) == want:
            return f"({want}) (top bar)"     # already there - no Settings round trip
    prefix = f"({want})" if want.startswith("UTC") else want.split(")", 1)[0] + ")"
    # `want` may also be a full label, e.g. "(UTC+02:00) Gaza, Hebron", to
    # put the user's own zone back after a run.
    exact = FIXED_ZONES.get(want) or (want if want.startswith("(") else None)

    def ok(label):
        return label == exact if exact else (label.startswith(prefix) and "Time (" not in label)

    current = _tz_dropdown(window)
    before = name_of(current)
    try:
        if ok(before) and not force:
            return before
        click(current, 0.8)
        type_text(exact.split(") ", 1)[1] if exact else want, 1.0)
        options = wait_for(lambda: [o for o in _popup_options(window, lambda s: s.startswith(prefix))
                                    if ok(name_of(o))], 5) or []
        if not options:
            auto.SendKeys("{Esc}", waitTime=0.3)
            raise InflowwError(f"Infloww has no Regular time zone {exact or prefix}")
        click(options[0], 1.5)
        if not wait_for(lambda: ok(name_of(_tz_dropdown(window))), 5):
            raise InflowwError(f"could not set Infloww's Regular time zone to {exact or prefix}")
        return before
    finally:
        _close_settings(window)


def _schedule_tab(window):
    return find(window, lambda n: n.ControlTypeName == "TabItemControl"
                and name_of(n) == "Shift schedule" and visible(n))


def _wait_page_loaded(window):
    """Bring Infloww forward and wait until its page can be read. Infloww
    drops its accessibility tree while nobody reads it, and right after
    waking it the page can still read as an empty frame for a few
    seconds - so keep waking it, up to ~15s."""
    for attempt in range(15):
        activate(window, 0.3 if attempt == 0 else 1.0)
        if (find(window, lambda n: n.ControlTypeName == "MenuItemControl", max_depth=20)
                and _top_bar_timezone(window) is not None):
            return
        if attempt % 3 == 1:
            # The wake-up message alone sometimes is not enough; a real
            # click into the page is (seen 2026-11-08: 0 -> readable). The
            # page heading ("Manage employees", "Shift schedule") at the
            # top-left is a spot where a click does nothing.
            l, t, r, b = rect(window)
            auto.Click(l + 190, t + 101, waitTime=1.0)
    raise InflowwError("Infloww is open but its page did not load - is it still "
                       "starting, or waiting for you to log in?")


def _awake(window):
    """Infloww can go blank to UI Automation in the middle of a run too:
    a cheap check before each step, waking it if it did."""
    # Clicks land on whatever window is on top - make sure that is Infloww.
    bring_to_front(window.NativeWindowHandle)
    if find(window, lambda n: n.ControlTypeName == "MenuItemControl", max_depth=20) is None:
        _wait_page_loaded(window)


def wait_until_readable(window):
    """Ready to start: page readable, and no form or box left open by an
    earlier attempt (they cover the page and block every click)."""
    _wait_page_loaded(window)
    _close_boxes(window)


def _close_boxes(window, wait=1.0):
    """Cancel every form or box left open, topmost first."""
    for _ in range(4):
        box = _in_portals(window, lambda n: n.ControlTypeName == "CustomControl" and visible(n)
                          and _button(n, "Cancel") is not None)
        if box is None:
            return
        _invoke(_button(box, "Cancel"), wait)


def _open_employees_item(window, item, arrived):
    """Employees in the sidebar > `item` ("Shift schedule" / "Manage
    employees"), then wait for `arrived(window)`."""
    menu = lambda name: find(window, lambda n: n.ControlTypeName == "MenuItemControl"
                             and name_of(n) == name and visible(n))
    employees = menu("Employees")
    if employees is None and menu("Dashboard") is not None:
        # Some other screen is showing: go to Infloww's home first.
        click(menu("Dashboard"), 1.5)
        employees = wait_for(lambda: menu("Employees"), 5)
    if employees is None:
        raise InflowwError('could not find "Employees" in Infloww\'s sidebar')
    link = menu(item)              # the Employees section may be open already
    if link is None and not MAC:
        # Windows: hovering Employees opens a submenu: Manage employees /
        # Shift schedule.
        hover(*center(employees), settle=1.0)
        link = wait_for(lambda: menu(item), 5)
    if link is None:
        # A just-started Infloww (seen on a Mac 2026-12-13) has Employees as
        # a closed section in the sidebar: a click opens it.
        click(employees, 0.5)
        link = wait_for(lambda: menu(item), 5)
    if link is None:
        raise InflowwError(f'opening "Employees" in Infloww\'s sidebar did not show "{item}"')
    click(link, 2.0)
    if wait_for(lambda: arrived(window), 8) is None:
        raise InflowwError(f"could not open Employees > {item} in Infloww")


def open_shift_schedule(window):
    """Bring Infloww forward and get it onto Employees > Shift schedule."""
    _wait_page_loaded(window)
    if _schedule_tab(window) is None:
        _open_employees_item(window, "Shift schedule", _schedule_tab)
    # The page also has a Shift history tab; the calendar and its Create
    # button only exist on Shift schedule.
    if _button(window, "Create shift(s)") is None:
        click(_schedule_tab(window), 1.5)
    if wait_for(lambda: _button(window, "Create shift(s)"), 6) is None:
        raise InflowwError("the Shift schedule calendar did not load in Infloww")


def _button(root, label):
    return find(root, lambda n: n.ControlTypeName == "ButtonControl" and name_of(n) == label
                and visible(n))


def _confirm_button(window):
    """The Confirm button of Infloww's "Shift assignment details" box."""
    return _in_portals(window, lambda n: n.ControlTypeName == "ButtonControl"
                       and name_of(n) == "Confirm" and visible(n))


def _invoke(node, wait=0.8, what="a button"):
    if node is None:
        raise InflowwError(f"could not find {what} in Infloww - is a popup or dialog in the way?")
    try:
        node.GetInvokePattern().Invoke()
        time.sleep(wait)
    except Exception:
        click(node, wait)


def refresh(window):
    _awake(window)
    search = _button(window, "Search")
    if search is None:
        raise InflowwError('no "Search" button on the Shift schedule page')
    _invoke(search, 1.5)
    v = _VIEW.get(window.NativeWindowHandle)
    if v:
        v["start"] = v["grid"] = None   # the page may have moved; read the header again


# --- creator filter -----------------------------------------------------------

def _filter_combo(window, label):
    lbl = find(window, lambda n: n.ControlTypeName == "TextControl" and name_of(n) == label
               and visible(n))
    if lbl is None:
        raise InflowwError(f'no "{label}" filter on the Shift schedule page')
    ll, lt, lr, lb = rect(lbl)
    combos = [c for c in find_all(window, lambda n: n.ControlTypeName == "ComboBoxControl"
                                  and visible(n))
              if rect(c)[0] > lr and abs(rect(c)[1] - lt) < 25]
    if not combos:
        raise InflowwError(f'no dropdown next to "{label}"')
    return min(combos, key=lambda c: rect(c)[0])


def _code_prefix(code):
    return code.strip().casefold() + " - "


def _label_code(label):
    """"ATH Free - Jakara Free" -> "ath free"."""
    return label.split(" - ", 1)[0].strip().casefold()


def _portals(window):
    """Everything Infloww renders outside its main page: the Create form,
    dropdown lists, hover cards, confirmations. Each is a small sibling of
    the "app" element, so searching these instead of the whole window is
    the difference between ~0.2s and ~20s on a busy calendar - and it
    means a name on a calendar card can never be mistaken for a dropdown
    option."""
    doc = find(window, lambda n: n.ControlTypeName == "DocumentControl", 12 if MAC else 6)
    kids = doc.GetChildren() if doc is not None else []
    if not kids:
        return []
    holder = kids[0]
    if MAC:
        # The Mac tree may leave out the wrapper Windows shows: the portals'
        # parent is whichever node has the "app" element as a child.
        # While a form is open the page holds nothing but that form (the
        # rest is hidden), so with no "app" anywhere the page itself holds
        # the portals (seen 2026-12-05: the form taken for the holder and
        # searched for itself - not found, left open over the calendar).
        holder = doc
        for cand in [doc] + kids:
            if any(c.AutomationId == "app" for c in cand.GetChildren()):
                holder = cand
                break
    return [c for c in holder.GetChildren()
            if c.AutomationId != "app" and not c.AutomationId.startswith("intercom")]


def _in_portals(window, pred, max_depth=40):
    for portal in _portals(window):
        hit = find(portal, pred, max_depth)
        if hit is not None:
            return hit
    return None


def _is_form(n):
    return n.ControlTypeName == "CustomControl" and name_of(n).startswith(
        ("Create shift", "Edit shift", "Delete"))


def _popup_options(window, pred):
    out = []
    for portal in _portals(window):
        if find(portal, _is_form, 5) is not None:
            continue
        out += find_all(portal, lambda n: n.ControlTypeName == "TextControl" and visible(n)
                        and pred(name_of(n)))
    return out


def _popup_option(window, pred):
    """A visible option in an open dropdown list (never inside a form)."""
    for portal in _portals(window):
        if find(portal, _is_form, 5) is not None:
            continue
        hit = find(portal, lambda n: n.ControlTypeName == "TextControl" and visible(n)
                   and pred(name_of(n)))
        if hit is not None:
            return hit
    return None


def _choose_creator(options, want):
    """Which creator a code means. An exact code wins ("TRI" -> "TRI -
    trippie bri"). Otherwise the code names a family like "DSTY Main" /
    "DSTY Free", and it means the one that is NOT Free - a Free page is
    only used when its code says so ("DSTY FREE"). If that still leaves
    more than one, "Main" wins; else None (ambiguous)."""
    exact = [o for o in options if _label_code(name_of(o)) == want]
    if exact:
        return exact[0]
    paid = [o for o in options if "free" not in _label_code(name_of(o)).split()]
    codes = {_label_code(name_of(o)) for o in paid}
    if len(codes) == 1:
        return paid[0]
    main = [o for o in paid if _label_code(name_of(o)) == want + " main"]
    return main[0] if main else None


def select_creator(window, code):
    """Filter the calendar to one creator; returns its full label, e.g.
    "ANT - 🍉 Antje"."""
    _awake(window)
    want = code.strip().casefold()

    def family(s):
        c = _label_code(s)
        return " - " in s and (c == want or c.startswith(want + " "))

    combo = _filter_combo(window, "Creator:")
    click(combo, 0.3)
    type_text(code.strip(), 0.2)
    if wait_for(lambda: _popup_options(window, family), 6, poll=0.1) is None:
        auto.SendKeys("{Esc}", waitTime=0.3)
        raise InflowwError(f'no creator starting with "{code} - " in Infloww')
    time.sleep(0.3)            # let the whole list arrive
    options = _popup_options(window, family)
    option = _choose_creator(options, want)
    if option is None:
        auto.SendKeys("{Esc}", waitTime=0.3)
        raise InflowwError(f'no creator "{code} - " in Infloww, and more than one to choose '
                           f'from: {", ".join(sorted({name_of(o) for o in options}))} - '
                           f'put the full code (e.g. "{_label_code(name_of(options[0])).upper()}") '
                           f'in the code box')
    label = name_of(option)
    click(option, 0.6)
    refresh(window)
    return label


# --- reading the week -----------------------------------------------------------

def _header(window):
    try:
        return _header_once(window)
    except InflowwError:
        if not MAC:
            raise
    # On a Mac an open form hides the calendar from accessibility, and a
    # form caught mid-zoom can be left open where the code cannot see it:
    # Esc closes it.
    auto.SendKeys("{Esc}", waitTime=0.8)
    _close_boxes(window, 0.6)
    return _header_once(window)


def _header_once(window):
    """[(left, day_number, day_name)] for the 7 columns left to right, plus
    the header's (top, bottom).

    The header's LABELS can be a day off from the shifts under them (seen
    2026-11-28 on a PC set to UTC-06:00 with Infloww on UTC+01:00: labels
    "Sat 28 .. Fri 4" over the shifts of Sun 29 .. Sat 5). The shift grid
    itself is Sunday-first; the labels are what clicking a day box puts in
    the Create form. So columns are taken in screen order with their own
    names, and see _VIEW for the two dates kept per page."""
    cols = []
    for day in DAY_NAMES:
        node = find(window, lambda n: n.ControlTypeName == "TextControl" and name_of(n) == day
                    and visible(n) and rect(n)[1] - _y0(window) > 300)
        if node is None:
            boxes = [name_of(n)[:40] for p in _portals(window) for n in [find(p, _is_form, 8)] if n is not None]
            raise InflowwError("could not read the week header on the Shift schedule page"
                               + (f" (a box is open: {', '.join(boxes)})" if boxes else ""))
        l, t, r, b = rect(node)
        # The day number is usually bare ("29", "01"); take the last 1-2
        # digit number in the text in case a month shows ("Dec 1").
        num = find(window, lambda n: n.ControlTypeName == "TextControl" and visible(n)
                   and _DAY_NUM.search(name_of(n)) is not None and name_of(n) != day
                   and abs(rect(n)[0] - l) <= 40 and t < rect(n)[1] < b + 30)
        cols.append((l, int(_DAY_NUM.findall(name_of(num))[-1]) if num else None, day,
                     t, rect(num)[3] if num else b))
    cols.sort(key=lambda c: c[0])
    top = min(c[3] for c in cols)
    bottom = max(c[4] for c in cols)
    return [c[:3] for c in cols], (top, bottom)


def _week_arrows(window, header_rows):
    top, bottom = header_rows
    imgs = [n for n in find_all(window, lambda n: n.ControlTypeName == "ImageControl" and visible(n))
            if top - 15 <= (rect(n)[1] + rect(n)[3]) // 2 <= bottom + 15]
    if len(imgs) < 2:
        raise InflowwError("could not find the week arrows on the Shift schedule page")
    imgs.sort(key=lambda n: rect(n)[0])
    return imgs[0], imgs[-1]


def _shown_start(cols, near):
    """The date of the calendar's first column: the date within 10 weeks
    of `near` with that column's weekday whose 7 dates agree with every
    day number that was read."""
    first = DAY_NAMES.index(cols[0][2])
    known = [(i, c[1]) for i, c in enumerate(cols) if c[1] is not None]
    if len(known) < 3:
        return None
    for k in sorted(range(-70, 71), key=abs):
        d = near + datetime.timedelta(days=k)
        if (d.weekday() + 1) % 7 == first and all(
                (d + datetime.timedelta(days=i)).day == n for i, n in known):
            return d
    return None


# window handle -> {"sunday": the week being worked on,
#   "start": the first column's LABEL date - what clicking that column's
#            day box fills into the Create form,
#   "grid":  the first column's real date - the Sunday the shift cards under
#            it are on (the label's nearest Sunday, see _header)}
# start/grid None = not known, read the header again.
_VIEW = {}


def _grid_start(label_start):
    """The shift grid is Sunday-first; its labels may be a day off."""
    back = (label_start.weekday() + 1) % 7          # days since Sunday
    return label_start - datetime.timedelta(days=back if back <= 3 else back - 7)


def _go_to_date(window, target, cards=False):
    """Page the calendar until `target` is one of its 7 columns - by the
    shift cards' real dates if `cards`, else by the labels (what a click
    on a day box creates on). Returns the first column's label date."""
    _awake(window)
    shown = None
    for _ in range(12):
        cols, rows = _header(window)
        shown = [f"{c[2]} {c[1]}" for c in cols]
        start = _shown_start(cols, target)
        if start is None:
            raise InflowwError(f"could not tell which dates the calendar shows "
                               f"(header read as {shown}) - wanted {target.isoformat()}")
        first = _grid_start(start) if cards else start
        if first <= target <= first + datetime.timedelta(days=6):
            v = _VIEW.setdefault(window.NativeWindowHandle, {})
            v["start"], v["grid"] = start, _grid_start(start)
            return start
        # A shift's details popup, left open by the mouse resting on a
        # card, covers the -> arrow and swallows the click (seen
        # 2026-11-15): move the mouse off the calendar first.
        wl, wt, wr, wb = rect(window)
        auto.MoveTo(wl + 190, wt + 101, moveSpeed=1, waitTime=0.15 if MAC else 0.4)
        prev_arrow, next_arrow = _week_arrows(window, rows)
        if not MAC:
            click(next_arrow if first < target else prev_arrow, 1.5)
            continue
        # On a Mac: on as soon as the header shows other dates, then give
        # the cards a moment to follow.
        click(next_arrow if first < target else prev_arrow, 0.05)
        def moved():
            try:
                return [f"{c[2]} {c[1]}" for c in _header_once(window)[0]] != shown
            except InflowwError:
                return False
        wait_for(moved, 3, poll=0.08)
        time.sleep(0.5)
    raise InflowwError(f"could not page the calendar to {target.isoformat()} "
                       f"(header read as {shown})")


def go_to_week(window, sunday):
    """Work on the week starting `sunday`: page the calendar to the page
    holding that Sunday. Days of the week that are on the next page are
    paged to when needed (show_day)."""
    _VIEW[window.NativeWindowHandle] = {"sunday": sunday, "start": None, "grid": None}
    _go_to_date(window, sunday, cards=True)


def _offset(window, cards=False):
    """Week day (0 = the week's Sunday) of the calendar's first column: of
    its shift cards if `cards`, else of its label (what a click creates on)."""
    v = _VIEW.get(window.NativeWindowHandle)
    key = "grid" if cards else "start"
    if not v or v.get(key) is None or v.get("sunday") is None:
        return 0
    return (v[key] - v["sunday"]).days


def show_day(window, day, cards=False):
    """Make the week's `day` (0 = Sunday .. 6, 7 = the Sunday after) visible
    - its shift cards if `cards`, else its day box to click - paging if it
    is on the other page. Returns True if it paged."""
    v = _VIEW.get(window.NativeWindowHandle)
    if not v or v.get("sunday") is None:
        return False
    target = v["sunday"] + datetime.timedelta(days=day)
    start = v.get("grid" if cards else "start")
    if start is not None and start <= target <= start + datetime.timedelta(days=6):
        return False
    before = v.get("start")
    _go_to_date(window, target, cards)
    if v.get("start") != before:
        forget_cells(window)
        return True
    return False


def _column(cols, x):
    for i in range(6, -1, -1):
        if x >= cols[i][0] - 25:
            return i
    return None


def _overnight(start, end):
    return end <= start


def _day_at(window, cols, x, overnight=False):
    """The week day (0 = Sunday) of a shift card in the column at x.
    Overnight cards (18:00-02:00) sit under their own date's LABEL, the
    others on the Sunday-first grid: where the two differ (a Mac on CST,
    Infloww on UTC+01:00, hover-checked 2026-12-05) a night shift is in the
    column one to the right of a day shift of the same date."""
    c = _column(cols, x)
    return None if c is None else c + _offset(window, cards=not overnight)


def _texts(node):
    return [name_of(n) for n in dfs(node, 6) if n.ControlTypeName == "TextControl"]


def _clock_pair(texts):
    times = [parse_clock(t) for t in texts if parse_clock(t)]
    return (times[0], times[-1]) if len(times) >= 2 else None


def _creator_rows(window, header_bottom, first_left):
    return [name_of(n) for n in find_all(window, lambda n: n.ControlTypeName == "TextControl"
                                         and visible(n) and rect(n)[1] > header_bottom
                                         and rect(n)[2] <= first_left and " - " in name_of(n))]


def read_shifts(window, creator_label, days=range(7)):
    """Every shift on the week's `days` (0 = Sunday) for the filtered
    creator: [{day, employee, start, end, where}] - where is "card" for the
    ones shown in the day cell, "more" for ones behind "+N more". The
    calendar's 7 columns need not start on Sunday, so this may read two
    pages."""
    want = set(days)
    if _VIEW.get(window.NativeWindowHandle, {}).get("sunday") is None:
        return [x for x in _read_page(window, creator_label) if x["day"] in want]
    # Day and night shifts of a date can be on different pages (_day_at):
    # each kind is read from the page showing it.
    shifts, todo = [], {False: set(want), True: set(want)}
    while todo[False] or todo[True]:
        night = not todo[False] or (todo[True] and min(todo[True]) < min(todo[False]))
        show_day(window, min(todo[night]), cards=not night)
        here = {}
        for kind in (False, True):
            off = _offset(window, cards=not kind)
            here[kind] = {d for d in todo[kind] if off <= d <= off + 6}
        if not here[False] and not here[True]:
            break
        shifts += [x for x in _read_page(window, creator_label)
                   if x["day"] in here[_overnight(x["start"], x["end"])]]
        for kind in (False, True):
            todo[kind] -= here[kind]
    shifts.sort(key=lambda s: (s["day"], s["start"]))
    return shifts


def _read_page(window, creator_label):
    """The shifts on the 7 columns on screen, by week day."""
    cols, (htop, hbottom) = _header(window)
    rows = _creator_rows(window, hbottom, cols[0][0])
    # Compare by code only: the dropdown and the calendar can show the same
    # creator with different names ("ATH Free - Jakara Free" in the filter,
    # "ATH Free - jakara 🖤" on the calendar).
    code = _label_code(creator_label)
    if rows and any(_label_code(r) != code for r in rows):
        raise InflowwError(f"the calendar is showing {rows}, not just {creator_label}")
    shifts, mores = [], []
    for g in find_all(window, lambda n: n.ControlTypeName == "GroupControl" and visible(n)
                      and rect(n)[1] > hbottom):
        kids = g.GetChildren()
        texts = [name_of(k) for k in kids if k.ControlTypeName == "TextControl"]
        if len(texts) == 3 and texts[0] == "+" and texts[1].isdigit() and texts[2] == "more":
            mores.append((g, int(texts[1])))
            continue
        if len(kids) != 2 or any(k.ControlTypeName != "GroupControl" for k in kids):
            continue
        name_texts = [t for t in _texts(kids[0]) if t]
        pair = _clock_pair(_texts(kids[1]))
        if len(name_texts) != 1 or pair is None:
            continue
        day = _day_at(window, cols, rect(g)[0], _overnight(*pair))
        if day is None:
            continue
        shifts.append({"day": day, "employee": name_texts[0], "start": pair[0],
                       "end": pair[1], "where": "card"})
    for g, count in mores:
        if _column(cols, rect(g)[0]) is None:
            continue
        entries = _read_more(window, g)
        if len(entries) != count:
            raise InflowwError(f"column {_column(cols, rect(g)[0])}: '+{count} more' listed {len(entries)} shifts")
        for e in entries:
            day = _day_at(window, cols, rect(g)[0], _overnight(e["start"], e["end"]))
            shifts.append({"day": day, "employee": e["employee"], "start": e["start"],
                           "end": e["end"], "where": "more"})
    shifts.sort(key=lambda s: (s["day"], s["start"]))
    return shifts


def _more_popup(window):
    return _in_portals(window, lambda n: n.ControlTypeName == "ToolTipControl" and visible(n)
                and re.match(r"^\d+ Shifts", name_of(n)))


def _open_more(window, group):
    more = find(group, lambda n: name_of(n) == "more", max_depth=2) or group
    l, t, r, b = rect(more)
    click((l + 8, (t + b) // 2), 0.05 if MAC else 0.3)
    popup = wait_for(lambda: _more_popup(window), 4, poll=0.05 if MAC else 0.1)
    if popup is None:
        raise InflowwError("'+N more' did not open its list of shifts")
    return popup


def _more_entries(popup):
    """[(employee, start, end, name_node, end_node)] in a '+N more' list."""
    nodes = [n for n in dfs(popup, 10) if n.ControlTypeName == "TextControl"]
    out = []
    i = 0
    while i < len(nodes):
        name = name_of(nodes[i])
        if name and not parse_clock(name) and i + 1 < len(nodes) and parse_clock(name_of(nodes[i + 1])):
            j = i + 2
            while j < len(nodes) and not parse_clock(name_of(nodes[j])):
                j += 1
            if j < len(nodes):
                out.append((name, parse_clock(name_of(nodes[i + 1])), parse_clock(name_of(nodes[j])),
                            nodes[i], nodes[j]))
                i = j + 1
                continue
        i += 1
    return out


def _close_more(window, popup):
    gone = lambda: _more_popup(window) is None
    if not MAC:              # on a Mac Esc rarely closes it: the x does
        auto.SendKeys("{Esc}", waitTime=0.25)
        if gone():
            return
    pl, pt, pr, pb = rect(popup)
    icons = [n for n in find_all(popup, lambda n: n.ControlTypeName == "ImageControl" and visible(n), 8)
             if rect(n)[1] < pt + 40]
    if icons:
        click(max(icons, key=lambda n: rect(n)[0]), 0.05 if MAC else 0.6)
    if MAC and wait_for(gone, 0.6, poll=0.05):
        return
    if _more_popup(window) is not None:
        auto.SendKeys("{Esc}", waitTime=0.5)


def _read_more(window, group):
    popup = _open_more(window, group)
    try:
        return [{"employee": e[0], "start": e[1], "end": e[2]} for e in _more_entries(popup)]
    finally:
        _close_more(window, popup)


# --- deleting -------------------------------------------------------------------

def _dialog(window, title_prefix):
    # On a Mac a small 140x120 "Create shift(s)" popup by a day box passed
    # for the form (seen 2026-12-05); the form itself is ~700 wide.
    small = 250 if MAC and title_prefix.startswith("Create shift") else 0
    return _in_portals(window, lambda n: n.ControlTypeName == "CustomControl" and visible(n)
                and name_of(n).startswith(title_prefix) and rect(n)[2] - rect(n)[0] > small)


_FORM_RECT = []      # Mac: where the Create form ends up once open


def _near_form(r):
    """Mac: whether rect r is the open form. Its reported size can stay a
    few points off the real one for seconds after the zoom (Chromium does
    not update it; seen 2026-12-05), so near the known final one counts."""
    return bool(_FORM_RECT) and all(abs(a - b) <= 25 for a, b in zip(r, _FORM_RECT[0]))


def _form_key(dlg):
    """Mac: the open form's rect for remembering positions in it - the
    known final one when the reported one is just lagging."""
    r = rect(dlg)
    return _FORM_RECT[0] if _near_form(r) else r


def _settled(node, timeout=1.5):
    """On a Mac, wait for a box that just opened to finish its zoom-in:
    until then its parts report shrunken positions and clicks miss. The
    title text is the first text found, so its size is watched."""
    if not MAC or node is None:
        return node
    # Positions are updated in bursts, so two equal readings close together
    # prove nothing: wait out most of the animation, then compare readings
    # further apart.
    # The box itself is watched too: a title read mid-zoom once passed as
    # settled and the form was used at 140x120 (seen 2026-12-05) - presets
    # missed, Cancel missed, the form left open over the calendar.
    form = name_of(node).startswith("Create shift")
    if form and _FORM_RECT:
        # The form always ends at the same place: done once it is there
        # (two equal readings also passed mid-zoom, 1 point off - and the
        # remembered button positions then missed, 2026-12-05).
        seen = []

        def there():
            r = rect(node)
            if not seen or seen[-1][1] != r:
                seen.append((round(time.time() - t0, 2), r))
            # Infloww's small "Create shift(s)" popup (~280 wide) does not
            # grow: give up on it soon (_open_form_on_day closes it).
            if r[2] - r[0] < 400 and time.time() - t0 - seen[-1][0] > 0.25:
                return "small"
            return _near_form(r)
        t0 = time.time()
        got = wait_for(there, 3.0, poll=0.03)
        if got == "small":
            _trace("   small popup, not the form", seen)
            return node
        if got:
            if time.time() - t0 > 1.0:
                _trace("   slow form", seen)
            return node
        _trace("   form did not end at", _FORM_RECT[0], "but", seen)
    time.sleep(0.06)
    deadline, last, same = time.time() + max(timeout, 2.5), None, 0
    while time.time() < deadline:
        probe = find(node, lambda n: n.ControlTypeName == "TextControl" and name_of(n), 6) or node
        now = (rect(node), rect(probe))
        same = same + 1 if now == last else 0
        # The Create form is ~700 wide; mid-zoom it passed for settled at
        # 277 (2026-12-05).
        wide = 500 if name_of(node).startswith("Create shift") else 250
        if same >= 2 and now[0][2] - now[0][0] > wide and now[1][2] - now[1][0] > 20:
            if form:
                time.sleep(0.15)           # first form: make sure the zoom is over
                if rect(node) == now[0] and (not _FORM_RECT or now[0][2] - now[0][0]
                                             >= _FORM_RECT[0][2] - _FORM_RECT[0][0]):
                    _FORM_RECT[:] = [now[0]]      # never a smaller one seen mid-zoom
            break
        last = now
        time.sleep(0.06)
    return node


class _NoConfirm(InflowwError):
    pass


def _confirm_delete(window, only_this=False):
    """Answer the delete confirmation for a repeating shift - 'Only this
    shift' or 'This and all future shifts' - then Delete."""
    dlg = _settled(wait_for(lambda: _dialog(window, "Delete"), 5, poll=0.1))
    if dlg is None:
        edit = _dialog(window, "Edit shift")
        if edit is not None:
            _invoke(_button(edit, "Cancel"))
        raise _NoConfirm("the delete confirmation did not appear")
    if not only_this:
        # Default is "This shift only". A plain click on the radio did not
        # register (every "all future" deleted one day - seen 2026-11-15),
        # so select it through UI Automation, fall back to its label, and
        # make sure it took before pressing Delete.
        choice = find(dlg, lambda n: n.ControlTypeName == "RadioButtonControl"
                      and name_of(n) == "This and all future shifts")
        if choice is not None:
            def chosen():
                try:
                    return choice.GetSelectionItemPattern().IsSelected
                except Exception:
                    return False
            try:
                choice.GetSelectionItemPattern().Select()
            except Exception:
                pass
            if not wait_for(chosen, 0.6, poll=0.1):
                label = find(dlg, lambda n: n.ControlTypeName == "TextControl"
                             and name_of(n) == "This and all future shifts" and visible(n))
                click(label or choice, 0.2)
            if not wait_for(chosen, 1.0, poll=0.1):
                _invoke(_button(dlg, "Cancel"), 0.3)
                raise InflowwError('could not select "This and all future shifts"')
    button = _button(dlg, "Delete") or _button(dlg, "OK") or _button(dlg, "Confirm")
    if button is None:
        raise InflowwError("no Delete button in the confirmation")
    _invoke(button, 0.1)
    if wait_for(lambda: _dialog(window, "Delete") is None, 6, poll=0.1) is None:
        raise InflowwError("the delete confirmation did not close")


def _find_card(window, shift):
    night = _overnight(shift["start"], shift["end"])
    show_day(window, shift["day"], cards=not night)
    # The day boxes found for creating are reused when known: reading the
    # week header again costs 14 searches per delete.
    cells = _CELLS.get(window.NativeWindowHandle)
    if cells:
        hbottom = min(c[1] for c in cells) - 1
        cols = [(c[0] + 25, None) for c in cells]
    else:
        cols, (htop, hbottom) = _header(window)
    for g in find_all(window, lambda n: n.ControlTypeName == "GroupControl" and visible(n)
                      and rect(n)[1] > hbottom):
        kids = g.GetChildren()
        if len(kids) != 2 or any(k.ControlTypeName != "GroupControl" for k in kids):
            continue
        names = [t for t in _texts(kids[0]) if t]
        pair = _clock_pair(_texts(kids[1]))
        if (len(names) == 1 and norm_name(names[0]) == norm_name(shift["employee"])
                and pair == (shift["start"], shift["end"])
                and _day_at(window, cols, rect(g)[0], night) == shift["day"]):
            return kids[0]
    return None


def find_card(window, shift):
    return _find_card(window, shift)


def _find_more_group(window, day, overnight=False):
    show_day(window, day, cards=not overnight)
    cols, (htop, hbottom) = _header(window)
    for g in find_all(window, lambda n: n.ControlTypeName == "GroupControl" and visible(n)
                      and rect(n)[1] > hbottom):
        texts = [name_of(k) for k in g.GetChildren() if k.ControlTypeName == "TextControl"]
        if len(texts) == 3 and texts[0] == "+" and texts[2] == "more" and _day_at(window, cols, rect(g)[0], overnight) == day:
            return g
    return None


def delete_shift(window, shift, only_this=False):
    """Delete one shift - and, for a repeating one, every later occurrence
    unless `only_this`."""
    _awake(window)
    # Look for a card first whatever `where` said: once other shifts are
    # deleted, one that was behind "+N more" moves out into a card.
    card = _find_card(window, shift)
    if card is None and MAC:
        # Right after a delete the column is redrawn: a card can be missing
        # for a moment ("already gone" while it was there, 2026-12-05).
        card = wait_for(lambda: _find_card(window, shift), 0.8, poll=0.15)
    for attempt in range(2):
        if card is None:
            break
        try:
            return _delete_from_card(window, shift, card, only_this)
        except _NoConfirm:
            # The delete icon click missed (the details popup moved or
            # closed on the way there): try once more from the card.
            if attempt:
                raise
            auto.MoveTo(*center(card), moveSpeed=1, waitTime=0.1)
            card = _find_card(window, shift)
            if card is None:
                return                     # it went after all
    _more_delete(window, shift, only_this)


def _delete_from_card(window, shift, card, only_this):
    l, t, r, b = rect(card)
    if True:
        who = norm_name(shift["employee"])
        tip = None
        for _ in range(2):
            hover(l + 25, (t + b) // 2, 0.45)
            # A popup on its way out can still be in the tree at 1x1 in the
            # screen's corner (seen 2026-12-05): only a full-size one counts.
            tip = wait_for(lambda: _in_portals(window, lambda n: n.ControlTypeName == "ToolTipControl"
                                        and visible(n) and "UTC" in name_of(n)
                                        and rect(n)[2] - rect(n)[0] > 100), 3, poll=0.1)
            if tip is None:
                continue
            # The popup shows whose shift it is - only delete if it is the
            # one meant (cards still moving after a delete can put the
            # mouse on a neighbour).
            if who in [norm_name(name_of(n)) for n in dfs(tip, 10) if n.ControlTypeName == "TextControl"]:
                break
            auto.MoveTo(l + 25, b + 120, moveSpeed=1, waitTime=0.4)
            card = _find_card(window, shift)
            if card is None:
                raise ShiftGone(f"{shift['employee']}'s shift on {DAY_NAMES[shift['day'] % 7]} is already gone")
            l, t, r, b = rect(card)
            tip = None
        if tip is None:
            raise InflowwError(f"hovering {shift['employee']}'s shift did not open its details")
        if MAC:
            # The details popup slides in: clicking its icons before it
            # stops moving missed ("the delete confirmation did not
            # appear", seen 2026-12-05).
            last = None
            for _ in range(10):
                now = rect(tip)
                if now == last:
                    break
                last = now
                time.sleep(0.08)
        tl, tt, tr, tb = rect(tip)
        icons = sorted([n for n in find_all(tip, lambda n: n.ControlTypeName == "ImageControl"
                                            and visible(n), 6) if rect(n)[1] < tt + 45
                        and rect(n)[2] - rect(n)[0] > 5],
                       key=lambda n: rect(n)[0])
        if len(icons) < 2:
            raise _NoConfirm("no delete icon in the shift's details")     # retried once
        # edit, delete, close. Rest on the icon first: a click straight in
        # missed on a Mac (2026-12-05).
        covered = _days_covered(shift, [name_of(n) for n in dfs(tip, 10)
                                        if n.ControlTypeName == "TextControl"], only_this)
        auto.MoveTo(*center(icons[-2]), moveSpeed=1, waitTime=0.08)
        _trace("delete", shift["employee"], "tip", rect(tip), "icons", [rect(n) for n in icons])
        click(icons[-2], 0.2)
        _trace("   after click: tip", rect(tip) if visible(tip) else None, "boxes",
               [name_of(n)[:30] for n in _portal_texts(window)][:6])
        _confirm_delete(window, only_this)
        return covered


DAY_NAMES_LONG = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]


def _days_covered(shift, texts, only_this):
    """The week days (shift["day"] numbering) a delete of this shift takes,
    from its details popup ("Sunday, December 06, 2026" ... "Repeats:",
    "Weekly on", "Sunday, Tuesday,", "until Dec. 12, 2026"). None when the
    popup cannot be read."""
    try:
        when = next(datetime.datetime.strptime(t.strip(), "%A, %B %d, %Y").date()
                    for t in texts if re.match(r"^[A-Z][a-z]+day, [A-Z][a-z]+ \d{1,2}, \d{4}$", t.strip()))
    except StopIteration:
        return None
    if only_this or "Repeats:" not in texts:
        return {shift["day"]}
    i = texts.index("Repeats:")
    names, until = set(), None
    for t in texts[i + 1:]:
        if t.startswith("until"):
            try:
                until = datetime.datetime.strptime(t[5:].strip().replace(".", ""), "%b %d, %Y").date()
            except ValueError:
                return None
            break
        names |= {n.strip() for n in t.replace("Weekly on", "").split(",") if n.strip()}
    if not names or not names <= set(DAY_NAMES_LONG):
        return None
    out = set()
    for k in range(8):
        d = when + datetime.timedelta(days=k)
        if until and d > until:
            break
        if DAY_NAMES_LONG[(d.weekday() + 1) % 7] in names:
            out.add(shift["day"] + k)
    return out or {shift["day"]}


def _more_delete(window, shift, only_this):
    group = _find_more_group(window, shift["day"], _overnight(shift["start"], shift["end"]))
    if group is None:
        raise ShiftGone(f"{shift['employee']}'s shift on {DAY_NAMES[shift['day'] % 7]} is already gone")
    popup = _open_more(window, group)
    entry = next((e for e in _more_entries(popup)
                  if norm_name(e[0]) == norm_name(shift["employee"])
                  and (e[1], e[2]) == (shift["start"], shift["end"])), None)
    if entry is None:
        _close_more(window, popup)
        raise ShiftGone(f"{shift['employee']} is not in {DAY_NAMES[shift['day'] % 7]}'s '+N more' list")
    top, bottom = rect(entry[3])[1] - 4, rect(entry[4])[3] + 4
    icons = sorted([n for n in find_all(popup, lambda n: n.ControlTypeName == "ImageControl"
                                        and visible(n), 8)
                    if top <= (rect(n)[1] + rect(n)[3]) // 2 <= bottom], key=lambda n: rect(n)[0])
    if len(icons) < 2:
        _close_more(window, popup)
        raise InflowwError("no delete icon in the '+N more' list")
    click(icons[1], 0.2)               # edit, delete
    _confirm_delete(window, only_this)


# --- creating -------------------------------------------------------------------

def _dialog_field_bottom(dlg, label):
    node = find(dlg, lambda n: n.ControlTypeName == "TextControl" and name_of(n) == label)
    if node is None:
        raise InflowwError(f'no "{label}" in the Create shift(s) form')
    return rect(node)[3]


_DATE_SHIFT = None    # how far Infloww moves a typed date, once seen


def _set_date(edit, iso):
    """Type a date into a date box.

    Infloww reads a typed date as midnight on this PC's clock and shows it
    in its own time zone, so with Infloww behind the PC (UTC-06:00 vs
    Norway) "2026-10-25" usually comes out as 2026-10-24 - and around a
    clock change the offset is not even consistent (26 -> 25 but 27 -> 27).
    Whatever the box shows is what gets saved, so nearby dates are typed
    until it shows the one wanted.

    The box only updates a moment after Enter, so it is read once it has
    settled - reading it straight away gave the OLD value, which made a
    right date look wrong and a wrong one look right (seen 2026-11-08:
    "2026-11-15->2026-11-13").
    """
    global _DATE_SHIFT
    if _edit_value(edit) == iso:
        return
    want = datetime.date.fromisoformat(iso)
    tried, typed_already = [], set()
    candidates = [want + datetime.timedelta(days=d) for d in (0, 1, -1, 2, -2)]
    if _DATE_SHIFT is not None:
        # Seen already on this run: type the date that lands right first.
        candidates.insert(0, want - _DATE_SHIFT)
    while candidates and len(tried) < 5:
        typed = candidates.pop(0)
        if typed in typed_already:
            continue
        typed_already.add(typed)
        t0 = time.time()
        before = _edit_value(edit)
        t1 = time.time()
        click(edit, 0.05)
        t2 = time.time()
        select_all_and_type(typed.isoformat(), 0.02)
        auto.SendKeys("{Enter}", waitTime=0.03)
        t3 = time.time()
        shown = _settled_date(edit, before, want=iso)
        _trace(f"      date: read {t1-t0:.2f} click {t2-t1:.2f} type {t3-t2:.2f} settle {time.time()-t3:.2f} {before}->{shown}")
        if shown:
            _DATE_SHIFT = datetime.date.fromisoformat(shown) - typed
        if shown == iso:
            return
        tried.append(f"{typed.isoformat()}->{shown}")
        if shown:
            # Infloww moved it by a fixed amount: type the date that lands
            # on the wanted one next.
            candidates.insert(0, want - (datetime.date.fromisoformat(shown) - typed))
    raise InflowwError(f"could not set a date to {iso} ({', '.join(tried)})")


def _settled_date(edit, before, timeout=2.5, want=None):
    """The date box's value once it stops changing: the same date read
    twice 0.3s apart, and either different from `before` or unchanged
    for over a second (the typed date may land back on the old value).
    A new value equal to `want` is taken at once."""
    start, last = time.time(), None
    while True:
        value = _edit_value(edit) or ""
        if want and value == want and value != before:
            return value
        good = bool(_ISO_DATE.match(value))
        if good and value == last and (value != before or time.time() - start >= 0.8):
            return value
        last = value if good else None
        if time.time() - start >= timeout:
            return value if good else None
        time.sleep(0.04 if want else 0.12)


def _edit_value(edit):
    try:
        return edit.GetValuePattern().Value
    except Exception:
        return name_of(edit)


def _combo_text(dlg, combo):
    cl, ct, cr, cb = rect(combo)
    texts = [n for n in find_all(dlg, lambda n: n.ControlTypeName == "TextControl" and visible(n))
             if abs(rect(n)[1] - ct) < 15 and cl - 5 <= rect(n)[0] <= cr]
    return name_of(texts[0]) if texts else ""


_HOUR_ITEM = re.compile(r"^\d{1,2} (AM|PM)$")


def _time_columns(window, combo):
    """The time picker's (hour column, minute column) once it is open: a
    panel with two scrolling lists, "12 AM".."11 PM" and "00".."59"."""
    cl, ct, cr, cb = rect(combo)
    nodes = []
    for portal in _portals(window):
        if find(portal, _is_form, 5) is None:
            nodes += find_all(portal, lambda n: n.ControlTypeName == "TextControl"
                              and _HOUR_ITEM.match(name_of(n)) and visible(n))
    for node in nodes:
        # Under or over the box, whichever has room - but lined up with it.
        if not cl - 20 <= rect(node)[0] <= cr:
            continue
        hours = node.GetParentControl().GetParentControl()
        panel = hours.GetParentControl()
        cols = panel.GetChildren()
        if len(cols) == 2:
            return cols[0], cols[1]
    return None


def _column_items(column):
    out = []
    for item in column.GetChildren():
        text = find(item, lambda n: n.ControlTypeName == "TextControl" and name_of(n), 3)
        if text is not None:
            out.append((name_of(text), text))
    return out


def _pick_in_column(window, combo, which, index):
    """Scroll picker column `which` (0 = hours, 1 = minutes) until item
    `index` is in view, then click it.

    By position, not by label: on the day the clocks change, Infloww
    lists "2 AM" twice but still sets the hour from the item's position,
    so the item labelled "10 AM" gives 11 AM. The list is re-read after
    every scroll because Infloww replaces its items as it scrolls.
    """
    for _ in range(30):
        cols = _time_columns(window, combo)
        if cols is None:
            raise InflowwError("the time picker closed while choosing a time")
        column = cols[which]
        items = _column_items(column)
        if not 0 <= index < len(items):
            raise InflowwError(f"the time picker has no item {index}")
        col = rect(column)
        l, t, r, b = rect(items[index][1])
        if r > l and t >= col[1] - 2 and b <= col[3] + 2:
            click(items[index][1], 0.4)
            return
        shown = [i for i, (_, n) in enumerate(items)
                 if rect(n)[2] > rect(n)[0] and col[1] - 2 <= rect(n)[1] <= col[3]]
        auto.MoveTo((col[0] + col[2]) // 2, (col[1] + col[3]) // 2, moveSpeed=1, waitTime=0.05)
        if not shown or index > max(shown):
            auto.WheelDown(2, waitTime=0.4)
        else:
            auto.WheelUp(2, waitTime=0.4)
    raise InflowwError(f"could not scroll the time picker to item {index}")


def _set_time(window, dlg, combo, hhmm):
    want = clock_12h(hhmm)
    hour, minute = int(hhmm[:2]), int(hhmm[3:])
    title = find(dlg, lambda n: name_of(n) == "Create shift(s)" and n.ControlTypeName == "TextControl")
    hour_index, minute_index = hour, minute
    for _ in range(3):
        click(combo, 0.6)
        cols = wait_for(lambda: _time_columns(window, combo), 4)
        if cols is None:
            raise InflowwError("the time picker did not open")
        _pick_in_column(window, combo, 0, hour_index)
        _pick_in_column(window, combo, 1, minute_index)
        if _time_columns(window, combo) is not None:
            click(title, 0.4)
        got = parse_clock(_combo_text(dlg, combo))
        if got == hhmm:
            return
        if got is None:
            continue
        # Whatever the labels say, step by how far off the result was.
        hour_index += hour - int(got[:2])
        minute_index += minute - int(got[3:])
    raise InflowwError(f"could not set a time to {want} (shows {_combo_text(dlg, combo)!r})")


def _set_time_by_label(window, dlg, combo, hhmm):
    """For days the PC's clock changes: pick the hour item whose LABEL is
    the hour wanted (first match - "2 AM" is listed twice). That is what
    Infloww saves, although the box itself may then read an hour later."""
    hour, minute = int(hhmm[:2]), int(hhmm[3:])
    label = f"{(hour % 12) or 12} {'AM' if hour < 12 else 'PM'}"
    title = find(dlg, lambda n: name_of(n) == "Create shift(s)" and n.ControlTypeName == "TextControl")
    click(combo, 0.6)
    cols = wait_for(lambda: _time_columns(window, combo), 4)
    if cols is None:
        raise InflowwError("the time picker did not open")
    names = [n for n, _ in _column_items(cols[0])]
    if label not in names:
        raise InflowwError(f'"{label}" is not in the time picker on this day')
    _pick_in_column(window, combo, 0, names.index(label))
    _pick_in_column(window, combo, 1, minute)
    if _time_columns(window, combo) is not None:
        click(title, 0.4)


def _row_texts(dlg, top):
    return [name_of(n) for n in find_all(dlg, lambda n: n.ControlTypeName == "TextControl" and visible(n)
                                        and abs(rect(n)[1] - top) < 30)]


def _mac_popup(window, field_rect):
    """The (top, bottom) of the dropdown list just opened under or over
    `field_rect`, found by hit-testing (macOS only, see mac_auto)."""
    l, t, r, b = field_rect
    pid = auto.handle_pid(window.NativeWindowHandle)
    # A list opened ABOVE the field shrinks as typing filters it, so its
    # top (where the first row is clicked) moves: wait until two readings
    # agree (picks of active employees failed as "not an option").
    last = [None]

    def steady():
        now = auto.hidden_popup(pid, l + 25, t, b)
        same = now is not None and now == last[0]
        last[0] = now
        return now if same else None
    return wait_for(steady, 2.5, poll=0.12) or last[0]


def _selector_rect(node):
    """The whole box of the dropdown field `node` sits in."""
    p = node
    for _ in range(8):
        if p is None:
            break
        if any(c.startswith("ant-select-selector") for c in p.classes()):
            return rect(p)
        p = p.GetParentControl()
    return rect(node)


_FIRST_ROW = 34      # employee list: first row's centre below the list's top
_ROW = 32


_FIELD_BOX = {}    # (label, form's rect) -> the field's box, Mac


def _mac_pick(window, dlg, label, field, typed, tag_matches, tries=4, box=None):
    """macOS only. While a form is open, Chromium on a Mac hides everything
    outside it from accessibility - including the dropdown lists, which are
    drawn outside the form - and this list ignores the arrow keys. So the
    list is found by hit-testing and its rows clicked by position; each pick
    is checked by the tag it leaves in the field (inside the form), and a
    wrong one taken off again with the tag's x. Returns the tag's text."""
    box = box or _selector_rect(field)
    top = box[1]
    t0 = time.time()
    lap = lambda what: _trace(f"      pick {what}: {time.time() - t0:.2f}s")
    row = 0                                          # the next row to try
    for k in range(tries + 1):
        if k:                                        # _pick_option clicked it for the first try
            click((box[0] + 40, (box[1] + box[3]) // 2), 0.15)
            auto.SendKeys("{Ctrl}a{Delete}", waitTime=0.1)
        # A new form's field is empty: only its own labels are there.
        before = (["*", label, "Select employee(s)"] if k == 0 and label == "Employee(s)"
                  else _row_texts(dlg, top))
        lap("field ready")
        type_text(typed, 0.0 if k == 0 else 0.1)     # the list filters as it is typed
        t_typed = time.time()
        lap("typed")
        if k == 0 and _PICK_Y.get(box, box[1] - _PICK_ABOVE):
            # The list opens in the same place every time: click where the
            # first row was last time and check the tag; measure the list
            # only when that missed.
            # Click only once the list is there: without it that spot is
            # on the form itself (a time button, a date).
            y = _PICK_Y.get(box, box[1] - _PICK_ABOVE)
            pid = auto.handle_pid(window.NativeWindowHandle)
            if not wait_for(lambda: auto.over_hidden_list(pid, box[0] + 40, y), 1.5, poll=0.03):
                _trace("   list not open at", y)
                continue
            # Done filtering 0.3s after typing (0.1 missed 1 pick in 12, 0.2
            # 1 in 6, counted from when the list showed).
            time.sleep(max(0.0, t_typed + 0.3 - time.time()))
            for again in range(2):
                click((box[0] + 40, y), 0.1)
                after = wait_for(lambda: [t for t in _row_texts(dlg, top) if tag_matches(t) and t not in before]
                                 and _row_texts(dlg, top), 0.4, poll=0.05) or _row_texts(dlg, top)
                lap("row clicked (remembered)")
                hit = next((t for t in after if tag_matches(t) and t not in before), None)
                if hit is not None:
                    return hit
                added = [t for t in after if t not in before]
                _trace("   remembered pick missed; field shows", added)
                # Nothing picked (the list was still changing): once more,
                # if the list is still open there.
                if added or again or not auto.over_hidden_list(pid, box[0] + 40, y):
                    break
                time.sleep(0.15)
            _PICK_Y.pop(box, None)
            for wrong in [t for t in after if t not in before]:
                _remove_tag(dlg, top, wrong)
            continue
        popup = _mac_popup(window, box)
        lap("list found")
        _trace("pick", typed, "try", k, "box", box, "popup", popup, "before", before)
        if popup is None:
            # The first click can just close a date picker left open by
            # _set_date (seen 2026-12-05): click the field again.
            continue
        y = popup[0] + _FIRST_ROW + _ROW * row
        row += 1
        if row > tries:
            break
        if y > popup[1] - 8:
            break
        click((box[0] + 40, y), 0.1)
        after = wait_for(lambda: [t for t in _row_texts(dlg, top) if tag_matches(t) and t not in before]
                         and _row_texts(dlg, top), 0.4, poll=0.05) or _row_texts(dlg, top)
        lap("row clicked")
        hit = next((t for t in after if tag_matches(t) and t not in before), None)
        if hit is not None:
            if row == 1:
                _PICK_Y[box] = y
            return hit
        for wrong in [t for t in after if t not in before]:
            _remove_tag(dlg, top, wrong)
    raise InflowwError(f'"{typed}" is not an option under {label}')


_PICK_Y = {}     # employee field box -> y of the list's first row that worked
# Before one has worked: the list opens above the field, its first row 279
# above the field's top (63 of 64 picks on 2026-12-05; a miss is checked
# and measured).
_PICK_ABOVE = 279


def _remove_tag(dlg, top, text):
    node = find(dlg, lambda n: n.ControlTypeName == "TextControl" and visible(n)
                and abs(rect(n)[1] - top) < 30 and name_of(n) == text)
    if node is None:
        return
    l, t, r, b = rect(node)
    xs = [n for n in find_all(dlg, lambda n: n.ControlTypeName == "ImageControl" and visible(n))
          if abs((rect(n)[1] + rect(n)[3]) // 2 - (t + b) // 2) < 8 and 0 <= rect(n)[0] - r < 30]
    if xs:
        click(min(xs, key=lambda n: rect(n)[0]), 0.3)


def _mac_choose(window, dlg, node, want):
    """macOS only: choose `want` in a plain dropdown (like Repeat Options),
    clicking its rows by position (antd rows: 32 high, 4 of padding) and
    checking the box's text after each."""
    box = _selector_rect(node)
    for row in (1, 0, 2, 3):
        click((box[0] + 40, (box[1] + box[3]) // 2), 0.15)
        popup = _mac_popup(window, box)
        if popup is None:
            raise InflowwError(f'the list for "{want}" did not open')
        click((box[0] + 40, popup[0] + 4 + 16 + 32 * row), 0.15)
        if wait_for(lambda: find(dlg, lambda n: n.ControlTypeName == "TextControl" and visible(n)
                                 and name_of(n) == want), 1.0, poll=0.1):
            return
    raise InflowwError(f'could not choose "{want}"')


def _pick_option(window, dlg, label, typed, matches, tag_matches, check=True):
    """Type into a multi-select under `label` and click the matching
    option; then confirm a tag for it is in the field."""
    if MAC and (label, _form_key(dlg)) in _FIELD_BOX:
        # Same form in the same place: its field is where it was (finding
        # it again cost 0.25s a shift).
        box = _FIELD_BOX[(label, _form_key(dlg))]
        click((rect(dlg)[0] + 40, (box[1] + box[3]) // 2), 0.05)
        return _mac_pick(window, dlg, label, None, typed, tag_matches, box=box)
    bottom = _dialog_field_bottom(dlg, label)
    field = min((n for n in find_all(dlg, lambda n: n.ControlTypeName == "ComboBoxControl"
                                     and visible(n)) if rect(n)[1] > bottom),
                key=lambda n: rect(n)[1], default=None)
    if field is None:
        raise InflowwError(f'no input under "{label}"')
    fl, ft, fr, fb = rect(field)
    click((rect(dlg)[0] + 40, (ft + fb) // 2), 0.1)
    if MAC:
        hit = _mac_pick(window, dlg, label, field, typed, tag_matches)
        _FIELD_BOX[(label, _form_key(dlg))] = _selector_rect(field)
        return hit
    type_text(typed, 0.1)
    option = wait_for(lambda: _popup_option(window, matches), 6, poll=0.05)
    if option is None:
        auto.SendKeys("{Ctrl}a{Delete}", waitTime=0.2)
        raise InflowwError(f'"{typed}" is not an option under {label}')
    time.sleep(0.12)           # the list slides into place as it opens
    option = _popup_option(window, matches) or option
    picked = name_of(option)
    opened_above = rect(option)[1] < ft
    click(option, 0.12)
    # Close the dropdown without Esc (Esc would close the whole form), by
    # clicking empty form space on the side away from the list: a list
    # that opened upwards covers the title, and a click there lands on the
    # option just picked - which un-picks it.
    dl, dt, dr, db = rect(dlg)
    click((dl + 25, db - 30) if opened_above else (dl + 25, dt + 30), 0.1)
    if not check:
        return picked
    tag = find(dlg, lambda n: n.ControlTypeName == "TextControl" and visible(n)
               and abs(rect(n)[1] - ft) < 30 and tag_matches(name_of(n)))
    if tag is None:
        raise InflowwError(f'picked "{picked}" under {label} but it did not stick')
    return picked


def _day_button_ticked(text_node):
    if MAC:
        # The Mac tree carries the button's CSS classes; a ticked one has
        # "..._active_..." (no screen reading, so no Screen Recording needed).
        parent = text_node.GetParentControl()
        return parent is not None and any("_active_" in c for c in parent.classes())
    l, t, r, b = rect(text_node)
    red, green, blue = pixel(l - 6, (t + b) // 2)
    return blue > 170 and blue > red + 70


def _set_repeat_days(dlg, days):
    want = set(days)
    for _ in range(3):
        nodes = {d: find(dlg, lambda n, d=d: n.ControlTypeName == "TextControl"
                         and name_of(n) == DAY_NAMES[d] and visible(n)) for d in range(7)}
        if any(v is None for v in nodes.values()):
            raise InflowwError("could not find the Repeat on weekday buttons")
        wrong = [d for d in range(7) if _day_button_ticked(nodes[d]) != (d in want)]
        if not wrong:
            return
        for d in wrong:
            click(nodes[d], 0.3)
        time.sleep(0.3)
    raise InflowwError("could not tick the right Repeat on weekdays")


def _presets(dlg):
    """[(start, end, group)] for the blue preset chips, hidden ones too."""
    out = []
    for g in find_all(dlg, lambda n: n.ControlTypeName == "GroupControl", 12):
        texts = [name_of(k) for k in g.GetChildren() if k.ControlTypeName == "TextControl"]
        if len(texts) == 3 and texts[1] == "-" and parse_clock(texts[0]) and parse_clock(texts[2]):
            out.append((parse_clock(texts[0]), parse_clock(texts[2]), g))
    return out


_PRESET_AT = {}    # Mac: (form rect, start, end) -> where its chip was clicked


def _times_shown(dlg):
    """The start and end times in the form's time boxes (the row of the
    dates, under the blue buttons), left to right."""
    edits = [n for n in find_all(dlg, lambda n: n.ControlTypeName == "EditControl" and visible(n)
                                 and _ISO_DATE.match(_edit_value(n) or ""))]
    if not edits:
        return []
    row = rect(edits[0])
    mid = (row[1] + row[3]) // 2
    texts = [n for n in find_all(dlg, lambda n: n.ControlTypeName == "TextControl" and visible(n)
                                 and abs((rect(n)[1] + rect(n)[3]) // 2 - mid) < 8 and parse_clock(name_of(n)))]
    return [parse_clock(name_of(n)) for n in sorted(texts, key=lambda n: rect(n)[0])]


def _click_preset(dlg, start, end):
    """Click the preset for start-end, paging the chip row with its < >
    arrows when it is off to one side. False when there is no such preset.

    Chips scrolled out of the row still report a normal on-screen
    position (just under the arrows or past the form's edge), so a chip
    only counts as clickable when it sits fully between the arrows.
    """
    dl, dt, dr, db = rect(dlg)
    key = (*_form_key(dlg), start, end)
    if MAC and key in _PRESET_AT:
        # Same form in the same place: the chip is where it was (finding it
        # again cost 0.3s a shift). Checked in the time boxes: a click on a
        # form not ready yet left 09:00-17:00 (2026-12-05).
        time.sleep(0.1)          # a click right as the form lands is not taken
        for _ in range(5):
            click(_PRESET_AT[key], 0.05)
            if wait_for(lambda: _times_shown(dlg) == [start, end], 0.15, poll=0.05):
                return True
            _trace("   preset click not taken; times show", _times_shown(dlg))
        _PRESET_AT.pop(key, None)
    if MAC:
        # The chips can arrive a moment after the form (seen on the first
        # form of a run) - without them the time picker is needed, which a
        # Mac cannot read while the form is open.
        wait_for(lambda: _presets(dlg), 2.0, poll=0.1)
    for _ in range(10):
        presets = _presets(dlg)
        match = next((g for s, e, g in presets if (s, e) == (start, end)), None)
        if match is None:
            return False
        row = [g for s, e, g in presets if visible(g)]
        if not row:
            return False
        top, bottom = rect(row[0])[1], rect(row[0])[3]
        arrows = sorted([n for n in find_all(dlg, lambda n: n.ControlTypeName == "ImageControl"
                                             and visible(n), 12)
                         if top - 10 <= (rect(n)[1] + rect(n)[3]) // 2 <= bottom + 10],
                        key=lambda n: rect(n)[0])
        mid = (dl + dr) // 2
        left = [a for a in arrows if rect(a)[0] < mid]
        right = [a for a in arrows if rect(a)[0] >= mid]
        lo = rect(left[-1])[2] if left else dl
        hi = rect(right[0])[0] if right else dr - 15
        ml, mt, mr, mb = rect(match)
        if mr > ml and ml >= lo - 2 and mr <= hi + 2:
            if not MAC:
                click(match, 0.12)
                return True
            # Checked like the remembered click: a first click that came
            # too early left Infloww's default 09:00-17:00 (saved that way
            # on Maddie 2026-12-05).
            for _ in range(5):
                click(match, 0.05)
                if wait_for(lambda: _times_shown(dlg) == [start, end], 0.3, poll=0.05):
                    _PRESET_AT[key] = center(match)
                    return True
                _trace("   first preset click not taken; times show", _times_shown(dlg))
            raise InflowwError(f"the {start}-{end} time button did not set the times "
                               f"(the form shows {_times_shown(dlg)})")
        if right and (mr <= ml or mr > hi + 2):
            # Partly under the right arrow ("6:00 PM-2:0..."), which
            # swallows clicks: one arrow click brings it in. Follow this
            # chip's own position rather than re-scanning the whole row
            # (the re-scans made this take 15s).
            for _ in range(4):
                click(right[0], 0.3)
                ml, mt, mr, mb = rect(match)
                arrow_left = rect(right[0])[0] if visible(right[0]) else 10 ** 6
                if mr > ml and mr <= arrow_left + 2:
                    click(match, 0.12)
                    return True
            continue
        if (mr <= ml or mr > hi) and right:
            click(right[0], 0.6)
        elif left:
            click(left[-1], 0.6)
        else:
            return False
    return False


def create_shift(window, code, creator_label, group, sunday, crosses, dry_fill=False, keep_open=False):
    """One weekly-repeating shift: `group` = {employee, start, end, days}.
    Runs from the first day it is worked to the end of the week (the Sunday
    after, for overnight shifts - see until_day)."""
    _awake(window)
    # A form or box left open by an earlier attempt blocks everything.
    leftover = _dialog(window, "Create shift")
    if leftover is not None and _button(leftover, "Cancel") is not None:
        _invoke(_button(leftover, "Cancel"), 1.0)
    _invoke(_button(window, "Create shift(s)"), 1.0, '"Create shift(s)"')
    dlg = _settled(wait_for(lambda: _dialog(window, "Create shift"), 6))
    if dlg is None:
        raise InflowwError("the Create shift(s) form did not open")
    try:
        first = sunday + datetime.timedelta(days=group["days"][0])
        end_day = first + datetime.timedelta(days=1 if crosses else 0)
        # Infloww keeps a repeat only if it ENDS by this date, so an
        # overnight Saturday shift needs the Sunday after. That Sunday's
        # own overnight shift would end on Monday, so it is not added.
        until_day = sunday + datetime.timedelta(days=7 if crosses else 6)

        dates = sorted([n for n in find_all(dlg, lambda n: n.ControlTypeName == "EditControl"
                                            and visible(n)) if _ISO_DATE.match(_edit_value(n) or "")],
                       key=lambda n: (rect(n)[1], rect(n)[0]))[:2]
        if len(dates) != 2:
            raise InflowwError("could not find the shift's start and end dates")
        combos = sorted([n for n in find_all(dlg, lambda n: n.ControlTypeName == "ComboBoxControl"
                                             and visible(n))
                         if abs(rect(n)[1] - rect(dates[0])[1]) < 20], key=lambda n: rect(n)[0])
        if len(combos) != 2:
            raise InflowwError("could not find the shift's start and end times")
        # A blue preset sets both times in one click; without one that
        # matches exactly, the time boxes are set by hand.
        odd_day = group.get("clock_change", False)
        preset = False if odd_day else _click_preset(dlg, group["start"], group["end"])
        _set_date(dates[0], first.isoformat())
        _set_date(dates[1], end_day.isoformat())
        for combo, hhmm in ((combos[0], group["start"]), (combos[1], group["end"])):
            if odd_day:
                _set_time_by_label(window, dlg, combo, hhmm)
            elif not preset or parse_clock(_combo_text(dlg, combo)) != hhmm:
                _set_time(window, dlg, combo, hhmm)

        until = None
        prefix = _code_prefix(code)
        _pick_option(window, dlg, "Creator(s)", code.strip() + " - ",
                     lambda s: s.casefold().startswith(prefix),
                     lambda s: s.casefold().startswith(prefix))
        who = norm_name(group["employee"])
        try:
            _pick_option(window, dlg, "Employee(s)", group["employee"],
                         lambda s: norm_name(s) == who, lambda s: norm_name(s) == who)
        except InflowwError as e:
            # A deactivated employee may be missing from the list.
            raise EmployeeNotPicked(group["employee"], str(e)) from None

        # A one-off shift (group["repeat"] False) keeps "No repeat".
        if group.get("repeat", True):
            repeat = find(dlg, lambda n: n.ControlTypeName == "TextControl" and visible(n)
                          and name_of(n) in ("No repeat", "Repeat weekly"))
            if repeat is None:
                raise InflowwError("could not find Repeat Options")
            if name_of(repeat) != "Repeat weekly" and MAC:
                _mac_choose(window, dlg, repeat, "Repeat weekly")
            elif name_of(repeat) != "Repeat weekly":
                click(repeat, 0.6)
                weekly = wait_for(lambda: _popup_option(window, lambda s: s == "Repeat weekly"), 4)
                if weekly is None:
                    raise InflowwError('no "Repeat weekly" option')
                click(weekly, 0.8)
            _set_repeat_days(dlg, group["days"])

            on = find(dlg, lambda n: n.ControlTypeName == "RadioButtonControl" and name_of(n) == "On")
            if on is None:
                raise InflowwError('no "Repeat ends: On" option')
            click(on, 0.4)
            until = find(dlg, lambda n: n.ControlTypeName == "EditControl" and visible(n)
                         and rect(n)[1] > rect(on)[1] - 15 and rect(n)[0] > rect(on)[2])
            if until is None:
                raise InflowwError("no end date box for the repeat")
            _set_date(until, until_day.isoformat())

        # Last look before saving: fields can reset each other, so every
        # date box is checked (and set again once if it moved), not just
        # the start date. (On a clock-change day the time boxes may read an
        # hour off by design; the calendar is read back after saving.)
        boxes = [("start date", dates[0], first), ("end date", dates[1], end_day)]
        if until is not None:
            boxes.append(("repeat end date", until, until_day))
        for label, box, day in boxes:
            if _edit_value(box) != day.isoformat():
                _set_date(box, day.isoformat())
        wrong = [f"{label} shows {_edit_value(box)}, not {day.isoformat()}"
                 for label, box, day in boxes if _edit_value(box) != day.isoformat()]
        if not odd_day:
            for label, combo, hhmm in (("start time", combos[0], group["start"]),
                                       ("end time", combos[1], group["end"])):
                if parse_clock(_combo_text(dlg, combo)) != hhmm:
                    wrong.append(f"{label} shows {_combo_text(dlg, combo)!r}, not {clock_12h(hhmm)}")
        if wrong:
            raise InflowwError("the form changed while it was being filled: " + "; ".join(wrong))

        if dry_fill:
            return creator_label
        before = set(_portal_texts(window))
        _invoke(_button(dlg, "OK"), 1.5, 'the form\'s "OK" button')

        state = _after_ok(window, poll=0.25, confirm_wait=1.5)
        if state != "closed":
            said = [t for t in _portal_texts(window) if t not in before]
            raise ShiftRejected(group["employee"], said)
        return creator_label
    finally:
        if MAC and not keep_open:
            _close_boxes(window, 0.8)
        still = None if keep_open else _dialog(window, "Create shift")
        if still is not None:
            cancel = _button(still, "Cancel")
            if cancel is not None:
                _invoke(cancel, 0.8)


def _after_ok(window, poll, confirm_wait):
    """After the form's OK: "closed" once the form is gone - answering
    Infloww's "Shift assignment details" box with Confirm on the way ("X
    isn't currently assigned to JBR. Scheduling them for this shift will
    grant them access to the Creator." - Confirm is what we want) - else
    None (the form stayed open).

    The box is looked for first: on a Mac it hides the form under it from
    accessibility, so "form gone" alone would also be true while the box
    waits for an answer (seen 2026-12-05: shifts logged as created that
    were never saved, the box left open and the calendar unreadable)."""
    def look():
        if _confirm_button(window) is not None:
            return "confirm"
        if _dialog(window, "Create shift") is None:
            return "closed"
        return None

    def gone_for_good(watch):
        # The box may still be on its way in: on a Mac the form leaves the
        # tree at once on OK and the box comes ~0.7 s later (seen
        # 2026-12-05), so watch a while before believing "closed".
        if not MAC:
            return True
        end = time.time() + watch
        while time.time() < end:
            time.sleep(0.05)
            if _confirm_button(window) is not None or _dialog(window, "Create shift") is not None:
                return False
            # "Shift(s) successfully created" = saved, no Confirm coming.
            # Infloww's messages last a few seconds, so one only counts
            # when the last save was longer ago than that.
            # Infloww stacks its messages top down, a new one below the
            # rest: a message lower than every one showing at the last save
            # is this save's. (The last one can still be showing when saves
            # come quickly; older ones only move up. While the form is open
            # no message can be read, and the nodes are new after it
            # closes, so neither counting before OK nor node identity works.)
            # Messages go within ~4.7s (seen), so also: more showing than
            # saves in the last 5s means one is new.
            now = _toasts(window)
            recent = len([t for t in _SAVE_TIMES if time.time() - t < 5.0])
            if now and (not _SEEN_TOASTS or max(now) > max(_SEEN_TOASTS) + 2 or len(now) > recent):
                _SEEN_TOASTS.clear()
                _SEEN_TOASTS.update(now)
                _trace(f"      toast after {watch - (end - time.time()):.2f}s")
                return True
        return True

    state = _after_ok_state(window, look, gone_for_good, poll, confirm_wait)
    if state == "closed":
        _LAST_SAVED[0] = time.time()
        _SAVE_TIMES.append(time.time())
        del _SAVE_TIMES[:-10]
    return state


def _toasts(window):
    """The heights of the "Shift(s) successfully created" messages showing."""
    return {rect(n)[1] // 4 for p in _portals(window) for n in find_all(
        p, lambda n: n.ControlTypeName == "TextControl" and "successfully created" in name_of(n), 8)}


_SEEN_TOASTS = set()
_SAVE_TIMES = []


_LAST_SAVED = [0.0]


def _after_ok_state(window, look, gone_for_good, poll, confirm_wait):
    t0 = time.time()
    state = wait_for(look, 8, poll=poll)
    _trace(f"      after OK: {state} at {time.time() - t0:.2f}s")
    if os.environ.get("ILTC_TRACE_TOAST"):
        t0 = time.time()
        while time.time() - t0 < 1.6:
            _trace("  after OK", f"{time.time()-t0:.2f}", state, [t for t in _portal_texts(window)][:8])
            time.sleep(0.1)
    # The Confirm box comes ~0.35-0.45s after the form leaves (2026-12-05);
    # one later still is answered by the next create (_late_confirm).
    if state == "closed" and not gone_for_good(0.55 if MAC else 1.0):
        state = "confirm" if _confirm_button(window) is not None else None
    if state == "confirm":
        _invoke(_confirm_button(window), confirm_wait, '"Confirm"')
        state = wait_for(lambda: _confirm_button(window) is None
                         and _dialog(window, "Create shift") is None and "closed", 8, poll=poll)
        if state == "closed" and not gone_for_good(0.4):
            state = None
    return state


def _portal_texts(window):
    """Every visible text in Infloww's popups and forms - used to catch
    what Infloww says when it refuses a form."""
    out = []
    for portal in _portals(window):
        out += [name_of(n) for n in find_all(portal, lambda n: n.ControlTypeName == "TextControl"
                                             and visible(n) and name_of(n))]
    return out


# --- Manage employees: reactivating a chatter -------------------------------------

def _employee_search_box(window):
    return find(window, lambda n: n.ControlTypeName == "EditControl"
                and n.AutomationId == "employee" and visible(n))


def open_manage_employees(window):
    _wait_page_loaded(window)
    if _employee_search_box(window) is None:
        _open_employees_item(window, "Manage employees", _employee_search_box)


_STATUSES = ("Activated", "Deactivated")


def _employee_row(window, employee):
    """(status, row) for the employee's row in the Manage employees table,
    or None. A row's cells: tick box, Employee, Assigned Creators, Role,
    Status, Actions."""
    who = norm_name(employee)
    for row in find_all(window, lambda n: n.ControlTypeName == "CustomControl" and visible(n)):
        cells = [c for c in row.GetChildren() if c.ControlTypeName == "DataItemControl"]
        if len(cells) < 5 or not any(norm_name(name_of(c)) == who for c in cells[:3]):
            continue
        status = next((name_of(c) for c in cells if name_of(c) in _STATUSES), None)
        if status:
            return status, row
    return None


def _search_employee(window, employee):
    box = _employee_search_box(window)
    if box is None:
        raise InflowwError('no "By employee" search box on Manage employees')
    click(box, 0.4)
    select_all_and_type(employee, 0.4)
    search = _button(window, "Search")
    if search is None:
        auto.SendKeys("{Enter}", waitTime=1.5)
    else:
        _invoke(search, 1.5)
    return wait_for(lambda: _employee_row(window, employee), 6)


def ensure_employee_active(window, employee):
    """Manage employees > search the employee > if Deactivated: hover
    More > Activate > Activate. Returns "activated", "already active" or
    "not found". Leaves Infloww on Manage employees."""
    open_manage_employees(window)
    found = _search_employee(window, employee)
    if found is None:
        return "not found"
    status, row = found
    if status == "Activated":
        return "already active"
    more = find(row, lambda n: name_of(n) == "More" and visible(n), 6)
    if more is None:
        raise InflowwError(f'no "More" next to {employee} on Manage employees')
    hover(*center(more), settle=1.0)
    item = wait_for(lambda: _in_portals(window, lambda n: n.ControlTypeName in
                                        ("TextControl", "MenuItemControl")
                                        and name_of(n) == "Activate" and visible(n)), 4)
    if item is None:
        raise InflowwError(f'hovering "More" for {employee} did not show "Activate"')
    click(item, 1.0)
    dlg = _settled(wait_for(lambda: _dialog(window, "Activate employee"), 5))
    if dlg is None:
        raise InflowwError(f'the "Activate employee?" box did not appear for {employee}')
    button = _button(dlg, "Activate")
    if button is None:
        raise InflowwError('no "Activate" button in the "Activate employee?" box')
    _invoke(button, 1.5)
    if wait_for(lambda: _dialog(window, "Activate employee") is None, 6) is None:
        raise InflowwError('the "Activate employee?" box did not close')
    # Read it back.
    for _ in range(3):
        found = _search_employee(window, employee)
        if found and found[0] == "Activated":
            return "activated"
        time.sleep(1.0)
    raise InflowwError(f"activated {employee}, but Manage employees still does not show them as Activated")



# --- fast create: from the creator's own row ----------------------------------------
#
# Clicking the empty grey space in a day's box on the creator's row opens
# "Create shift(s)" with that creator and that date already filled in
# (0.4s). The blue time button sets both times - and, for an overnight
# shift, the next-day end date. So per shift only the employee, the
# repeat and the repeat's end date are left to fill. The form is filled
# straight from the site's data, without reading it back; the week is read
# once after the account instead.

_NOTICE = re.compile(r"please|required|error|fail|invalid|conflict|overlap|already|not |can't|cannot|"
                     r"isn't|exceed|limit", re.I)

_CELLS = {}      # window handle -> [(l, t, r, b)] of the 7 columns on the creator's row


def _day_cells(window, fresh=False):
    key = window.NativeWindowHandle
    if not fresh and key in _CELLS:
        return _CELLS[key]
    cols, (htop, hbottom) = _header(window)
    width = cols[1][0] - cols[0][0]
    cells = [None] * 7
    for g in find_all(window, lambda n: n.ControlTypeName == "GroupControl" and visible(n)
                      and hbottom - 5 <= rect(n)[1] <= hbottom + 60, 40):
        l, t, r, b = rect(g)
        if r - l < width * 0.9 or b - t < 60:
            continue
        day = _column(cols, l + 10)
        if day is not None and (cells[day] is None or b > cells[day][3]):
            cells[day] = (l, t, r, b)
    if any(c is None for c in cells):
        raise InflowwError("could not find the day boxes on the creator's row")
    _CELLS[key] = cells
    return cells


def forget_cells(window):
    _CELLS.pop(window.NativeWindowHandle, None)
    _TOUCHED.pop(window.NativeWindowHandle, None)


# Columns that got a card since the day boxes were read: their empty strip
# moved down, so they are read again before clicking (a stale click lands
# on the new card and cost 1.9s, 2026-12-05).
_TOUCHED = {}


# Mac: open the Create form from the gap above a day box's first card (this
# many points below the box's top) - the top never moves, unlike the strip
# under the cards, so the row need not be read again after each save.
_TOP_STRIP = int(os.environ.get("ILTC_TOP_STRIP", "5"))


def _late_confirm(window):
    """Mac: a "Shift assignment details" Confirm box that came after the
    last save was taken as done - Confirm is the answer wanted, and until
    it is given that shift is not saved and the page cannot be read."""
    button = _confirm_button(window)
    if button is None:
        return
    _trace("   late Confirm box: confirming")
    _invoke(button, 0.05, '"Confirm"')
    wait_for(lambda: _confirm_button(window) is None, 5, poll=0.08)
    _TOUCHED.setdefault(window.NativeWindowHandle, set()).update(range(7))


def _open_form_on_day(window, day):
    if MAC:
        _late_confirm(window)
    show_day(window, day)
    col = day - _offset(window)
    if not 0 <= col <= 6:
        raise InflowwError(f"{DAY_NAMES[day % 7]} is not on the calendar page shown")
    # A box that got cards since the row was read has its bottom strip
    # lower now: read the row again first. A Mac clicks the gap above the
    # first card (_TOP_STRIP), which never moves, so it need not (on a Mac
    # the cards also sit a column off from the labels, and a click on a
    # stale spot between cards opened a small popup, not the form).
    touched = _TOUCHED.get(window.NativeWindowHandle, ())
    first = (bool(touched) and not _TOP_STRIP) if MAC else col in touched
    for fresh in ((True,) if first else (False, True)):
        if fresh:
            _TOUCHED.pop(window.NativeWindowHandle, None)
        try:
            cells = _day_cells(window, fresh)
        except InflowwError:
            if not fresh:
                raise
            # Right after a save the row is redrawn for a moment (seen
            # 2026-12-05): read it again shortly.
            def again():
                try:
                    return _day_cells(window, True)
                except InflowwError:
                    return None
            cells = wait_for(again, 3, poll=0.15)
            if cells is None:
                raise
        l, t, r, b = cells[col]
        x, y = l + (r - l) * 2 // 3, b - 9
        if MAC and _TOP_STRIP:
            y = t + _TOP_STRIP
        _trace(f"   open col {col} fresh={fresh} at y {y}")
        if MAC and not fresh:
            # Just after a save the calendar ignores clicks for a moment
            # (the first click was lost, costing 1.1s - 2026-12-05).
            rest = _LAST_SAVED[0] + float(os.environ.get("ILTC_AFTER_SAVE", "0.15")) - time.time()
            if rest > 0:
                time.sleep(rest)
        # The strip under the cards and "+N more" (Mac: the gap above the
        # cards), away from both edges. On a Mac the cursor jumps there: moving across the cards opened their
        # details popups and the click was lost (2026-12-05).
        if MAC:
            auto.Click(x, y, waitTime=0.05, jump=True)
        else:
            auto.Click(x, y, waitTime=0.05)
        # The form shows within ~0.15s. Just after a save the first click
        # can be lost: click the same spot again, then read the boxes again.
        if MAC and _TOP_STRIP and not fresh:
            # The spot does not move, so a lost click is just repeated -
            # but only when nothing at all opened (a second click while the
            # form zooms in lands beside it and closes it).
            opening = lambda: _in_portals(window, lambda n: n.ControlTypeName == "CustomControl"
                                          and visible(n) and name_of(n).startswith("Create shift"))
            for _ in range(5):
                if wait_for(opening, 0.3, poll=0.04) is not None:
                    break
                _trace("   click again")
                auto.Click(x, y, waitTime=0.05, jump=True)
        dlg = wait_for(lambda: _dialog(window, "Create shift"), 0.7 if not fresh else 4, poll=0.05)
        if dlg is not None:
            dlg = _settled(dlg)
            if MAC and rect(dlg)[2] - rect(dlg)[0] < 400:
                # The small popup, not the form (seen 2026-12-05): close it
                # and try again.
                auto.SendKeys("{Esc}", waitTime=0.25)
                _close_boxes(window, 0.3)
                continue
            return dlg
    raise InflowwError(f"clicking {DAY_NAMES[day % 7]}'s empty space did not open Create shift(s)")


def _check_form_dates(dlg, first, crosses):
    """The form opened from a day box takes that box's LABEL date, and the
    labels can move a day while a run goes on (seen 2026-12-05 on a Mac: a
    Mon-Fri shift saved from Sunday - Infloww always makes the start date's
    shift, whatever days are ticked). So check the dates and set them if
    they are off."""
    dates = sorted([n for n in find_all(dlg, lambda n: n.ControlTypeName == "EditControl"
                                        and visible(n) and _ISO_DATE.match(_edit_value(n) or ""))],
                   key=lambda n: (rect(n)[1], rect(n)[0]))[:2]
    if len(dates) != 2:
        raise InflowwError("could not find the shift's start and end dates")
    end = first + datetime.timedelta(days=1 if crosses else 0)
    changed = False
    if _edit_value(dates[0]) != first.isoformat():
        _set_date(dates[0], first.isoformat())
        changed = True
    if _edit_value(dates[1]) != end.isoformat():
        _set_date(dates[1], end.isoformat())
        changed = True
    wrong = [f"{what} shows {_edit_value(box)}, not {day.isoformat()}"
             for what, box, day in (("start date", dates[0], first), ("end date", dates[1], end))
             if _edit_value(box) != day.isoformat()]
    if wrong:
        raise InflowwError("; ".join(wrong))
    return changed


def _trace(*a):
    import os
    if os.environ.get("ILTC_TRACE"):
        with open(os.environ["ILTC_TRACE"], "a") as f:
            f.write(time.strftime("%H:%M:%S") + f".{int(time.time() * 1000) % 1000:03d} "
                    + " ".join(str(x) for x in a) + "\n")


_CLEAN = [False]     # the last create_shift_fast saved and its form closed
_ENDS_AT = {}        # Mac: form rect -> ("Repeat ends: On" point, its top, its right)
_REPEAT_AT = {}      # Mac: form rect -> the "No repeat" dropdown's point


def create_shift_fast(window, group, sunday, crosses):
    """One weekly-repeating shift, from the creator's row: `group` =
    {employee, start, end, days}. Repeats on its days and ends on the
    Saturday (the Sunday after, for overnight shifts)."""
    try:
        return _create_shift_fast(window, group, sunday, crosses)
    except ShiftRejected as e:
        if not MAC or e.said:
            raise
        # Refused with no message from Infloww - seen twice on a Mac after
        # the form opened a day off and its dates were set (2026-12-05;
        # cause unknown): the form is cancelled, so make it once more.
        _trace("   refused without a message: once more")
        _close_boxes(window, 0.3)
        _CLEAN[0] = False
        return _create_shift_fast(window, group, sunday, crosses)


def _create_shift_fast(window, group, sunday, crosses):
    _trace("create", group["employee"], group["days"])
    bring_to_front(window.NativeWindowHandle)
    if not (MAC and _CLEAN[0]):          # the last create closed its form: nothing left over
        leftover = _dialog(window, "Create shift")
        if leftover is not None and _button(leftover, "Cancel") is not None:
            _invoke(_button(leftover, "Cancel"), 0.8)
    _CLEAN[0] = False
    t0 = time.time()
    lap = lambda what: _trace(f"   {what}: {time.time() - t0:.2f}s")
    dlg = _open_form_on_day(window, group["days"][0])
    lap(f"form open {rect(dlg)}")
    try:
        if MAC and not _click_preset(dlg, group["start"], group["end"]):
            # The time picker cannot be read on a Mac while the form is
            # open, so open the form again instead (seen once 2026-12-05:
            # no presets found on a form that had them when reopened).
            seen = [f"{s}-{e}" for s, e, _ in _presets(dlg)]
            _trace("no preset", group, "seen", seen, "dlg", rect(dlg), name_of(dlg)[:30])
            _close_boxes(window, 0.6)
            _trace("after close: form still there =", _dialog(window, "Create shift") is not None)
            dlg = _open_form_on_day(window, group["days"][0])
            if not _click_preset(dlg, group["start"], group["end"]):
                seen += [f"{s}-{e}" for s, e, _ in _presets(dlg)]
                raise InflowwError(f"no blue {group['start']}-{group['end']} time button on the form"
                                   f" (found: {', '.join(seen) or 'none'})")
        elif not MAC and not _click_preset(dlg, group["start"], group["end"]):
            # No blue button for these times: set them by hand.
            combos = sorted([n for n in find_all(dlg, lambda n: n.ControlTypeName == "ComboBoxControl"
                                                 and visible(n))], key=lambda n: (rect(n)[1], rect(n)[0]))[:2]
            for combo, hhmm in zip(combos, (group["start"], group["end"])):
                _set_time(window, dlg, combo, hhmm)
            if crosses:
                dates = sorted([n for n in find_all(dlg, lambda n: n.ControlTypeName == "EditControl"
                                                    and visible(n) and _ISO_DATE.match(_edit_value(n) or ""))],
                               key=lambda n: (rect(n)[1], rect(n)[0]))
                _set_date(dates[1], (sunday + datetime.timedelta(days=group["days"][0] + 1)).isoformat())
        lap("time preset")

        if MAC:
            if _check_form_dates(dlg, sunday + datetime.timedelta(days=group["days"][0]), crosses):
                # New dates can clear the times (the form then refused OK,
                # 2026-12-05): pick them again.
                if _times_shown(dlg) != [group["start"], group["end"]]:
                    _trace("   times after date change:", _times_shown(dlg))
                    if not _click_preset(dlg, group["start"], group["end"]):
                        raise InflowwError(f"no blue {group['start']}-{group['end']} time button on the form")
            lap("dates checked")
        who = norm_name(group["employee"])
        try:
            _pick_option(window, dlg, "Employee(s)", group["employee"],
                         lambda s: norm_name(s) == who, lambda s: norm_name(s) == who, check=False)
        except InflowwError as e:
            raise EmployeeNotPicked(group["employee"], str(e)) from None
        lap("employee")
        # One day only: leave "No repeat" - OK makes just the day clicked.
        if group.get("repeat", True) and len(group["days"]) > 1:
            rkey = _form_key(dlg) if MAC else None
            if MAC and rkey in _REPEAT_AT:
                repeat = _REPEAT_AT[rkey]            # a point: same form, same place
            else:
                repeat = find(dlg, lambda n: n.ControlTypeName == "TextControl" and visible(n)
                              and name_of(n) == "No repeat")
                if MAC and repeat is not None:
                    _REPEAT_AT[rkey] = center(repeat)
                    repeat = _REPEAT_AT[rkey]
            if repeat is not None and MAC:
                click(repeat, 0.08)
                auto.SendKeys("{Down}{Enter}", waitTime=0.03)
                if not wait_for(lambda: find(dlg, lambda n: n.ControlTypeName == "TextControl" and visible(n)
                                             and name_of(n) == "Repeat weekly"), 0.6, poll=0.05):
                    _trace("repeat by keys failed")
                    _REPEAT_AT.pop(rkey, None)
                    node = find(dlg, lambda n: n.ControlTypeName == "TextControl" and visible(n)
                                and name_of(n) in ("No repeat", "Repeat daily", "Repeat monthly"))
                    if node is None:
                        raise InflowwError('no "Repeat" dropdown on the form')
                    _mac_choose(window, dlg, node, "Repeat weekly")
                lap("repeat weekly")
            elif repeat is not None:
                click(repeat, 0.1)
                weekly = wait_for(lambda: _popup_option(window, lambda s: s == "Repeat weekly"), 3, poll=0.05)
                if weekly is None:
                    raise InflowwError('no "Repeat weekly" option')
                click(weekly, 0.15)
            want = {d % 7 for d in group["days"]}     # 7 = next Sunday, see below
            nodes = {}
            for n in find_all(dlg, lambda n: n.ControlTypeName == "TextControl"
                              and name_of(n) in DAY_NAMES and visible(n)):
                nodes.setdefault(DAY_NAMES.index(name_of(n)), n)
            if len(nodes) != 7:
                raise InflowwError("could not find the Repeat on weekday buttons")
            lap("days found")
            for d in range(7):
                if _day_button_ticked(nodes[d]) != (d in want):
                    # A mouse click: an accessibility press is applied
                    # late, so reading it back and fixing it unticked days
                    # again (shifts saved on the wrong days, 2026-12-05).
                    if MAC:
                        auto.Click(*center(nodes[d]), waitTime=0.02, press=0.012)
                    else:
                        click(nodes[d], 0.02)
            lap("days ticked")
            key = _form_key(dlg)
            until = None
            if MAC and key in _ENDS_AT:
                # Same form in the same place: "On" and the date box are
                # where they were (finding them again cost 0.15s).
                on_at, on_top, on_right = _ENDS_AT[key]
                click(on_at, 0.03)
                until = find(dlg, lambda n: n.ControlTypeName == "EditControl" and visible(n)
                             and rect(n)[1] > on_top - 15 and rect(n)[0] > on_right)
            if until is None:
                on = find(dlg, lambda n: n.ControlTypeName == "RadioButtonControl" and name_of(n) == "On")
                if on is None:
                    raise InflowwError('no "Repeat ends: On" option')
                click(on, 0.03)
                until = find(dlg, lambda n: n.ControlTypeName == "EditControl" and visible(n)
                             and rect(n)[1] > rect(on)[1] - 15 and rect(n)[0] > rect(on)[2])
                if until is None:
                    raise InflowwError("no end date box for the repeat")
                if MAC:
                    _ENDS_AT[key] = (center(on), rect(on)[1], rect(on)[2])
            lap("on clicked")
            # Past Saturday only to keep a Saturday night: a Sun+Tue
            # overnight repeat ending on Sunday also made next Sunday's
            # shift (seen 2026-12-05, Hopinhos on Sun 13).
            # Day 7 (next Sunday, e.g. the site's Saturday Main) is made by
            # the same repeat: Sunday ticked, ending next Sunday.
            last = 7 if (7 in group["days"] or crosses and 6 in group["days"]
                         and not group.get("until_saturday")) else 6
            _set_date(until, (sunday + datetime.timedelta(days=last)).isoformat())
            lap("end date")
        if MAC and _times_shown(dlg) != [group["start"], group["end"]]:
            # Last look before saving: never save other times than the site's.
            _trace("   times changed before OK:", _times_shown(dlg))
            if not _click_preset(dlg, group["start"], group["end"]):
                raise InflowwError(f"the form shows {_times_shown(dlg)}, not "
                                   f"{group['start']}-{group['end']}")
        _invoke(_button(dlg, "OK"), 0.05, 'the form OK button')

        state = _after_ok(window, poll=0.04 if MAC else 0.08, confirm_wait=0.05)
        lap(f"saved ({state})")
        _CLEAN[0] = state == "closed"
        _trace("   return")
        cols = _TOUCHED.setdefault(window.NativeWindowHandle, set())
        for d in group["days"]:
            for c in ((d, d + 1) if crosses else (d,)):
                cols.add(c - _offset(window, cards=True))
        if state != "closed":
            _trace("   REFUSED; form says", [(name_of(n), rect(n)) for n in find_all(
                dlg, lambda n: n.ControlTypeName in ("TextControl", "EditControl") and visible(n))][:60])
            said = [t for t in _portal_texts(window) if _NOTICE.search(t)]
            raise ShiftRejected(group["employee"], said)
    finally:
        if MAC and not _CLEAN[0]:
            # A box left over the form (Confirm) hides the form on a Mac.
            _close_boxes(window, 0.6)
        else:
            still = _dialog(window, "Create shift")
            if still is not None and _button(still, "Cancel") is not None:
                _invoke(_button(still, "Cancel"), 0.6)
