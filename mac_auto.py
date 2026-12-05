"""
macOS stand-in for the parts of the Windows `uiautomation` package this app
uses, built on the macOS Accessibility API (AX) and Quartz events.

infloww_core.py and site_core.py were written against Windows UI
Automation: they walk the accessibility tree by control type ("TextControl",
"ButtonControl", ...), names, AutomationIds and screen rectangles, and drive
the real mouse and keyboard. Chrome and Infloww (Electron) are both Chromium,
which builds the same tree on both systems and only labels it differently -
so this module translates the Mac labels (AXStaticText, AXButton, ...) to
the Windows ones and the rest of the code runs unchanged.

Needs System Settings > Privacy & Security > Accessibility for the app that
starts this (and Screen Recording for pixel()).
"""
import os
import time
import ctypes
import tempfile
import subprocess

import objc
import Quartz
from AppKit import NSRunningApplication, NSWorkspace, NSBitmapImageRep, NSData
from ApplicationServices import (
    AXUIElementCreateApplication, AXUIElementCopyAttributeValue,
    AXUIElementCopyMultipleAttributeValues, AXUIElementPerformAction,
    AXUIElementSetAttributeValue, AXUIElementSetMessagingTimeout,
    AXValueGetType, AXValueGetValue, AXIsProcessTrusted,
    kAXValueCGPointType, kAXValueCGSizeType, kAXValueAXErrorType,
)
from CoreFoundation import CFEqual, CFHash

NOT_TRUSTED = ("macOS has not allowed this app to control the computer. Open System Settings > "
               "Privacy & Security > Accessibility, switch on the app that started ILTC WEEKLY "
               "SCHEDULE (e.g. \"ILTC WEEKLY SCHEDULE\" or Terminal), then start it again.")


def check_trusted(prompt=True):
    if AXIsProcessTrusted():
        return
    if prompt:
        try:
            from ApplicationServices import AXIsProcessTrustedWithOptions
            AXIsProcessTrustedWithOptions({"AXTrustedCheckOptionPrompt": True})
        except Exception:
            pass
    raise RuntimeError(NOT_TRUSTED)


# --- AX helpers -------------------------------------------------------------------

def _ax(el, attr):
    try:
        err, value = AXUIElementCopyAttributeValue(el, attr, None)
    except Exception:
        return None
    return value if err == 0 else None


def _is_error(v):
    try:
        return AXValueGetType(v) == kAXValueAXErrorType
    except Exception:
        return False


_BASIC = ["AXRole", "AXSubrole", "AXTitle", "AXDescription", "AXValue", "AXPosition",
          "AXSize", "AXDOMIdentifier", "AXPlaceholderValue"]


def _point(v):
    try:
        ok, p = AXValueGetValue(v, kAXValueCGPointType, None)
        return (p.x, p.y) if ok else None
    except Exception:
        return None


def _size(v):
    try:
        ok, s = AXValueGetValue(v, kAXValueCGSizeType, None)
        return (s.width, s.height) if ok else None
    except Exception:
        return None


def _text(v):
    if v is None or _is_error(v):
        return ""
    if isinstance(v, str):
        return v
    try:
        # NSString / NSAttributedString
        return str(v.string()) if hasattr(v, "string") else (v if isinstance(v, str) else "")
    except Exception:
        return ""


# AX role (+ subrole) -> Windows UI Automation control type name
_ROLES = {
    "AXStaticText": "TextControl",
    "AXHeading": "TextControl",
    "AXButton": "ButtonControl",
    "AXMenuButton": "ButtonControl",
    "AXDisclosureTriangle": "ButtonControl",
    "AXImage": "ImageControl",
    "AXTextField": "EditControl",
    "AXTextArea": "EditControl",
    "AXSearchField": "EditControl",
    "AXDateField": "EditControl",
    "AXComboBox": "ComboBoxControl",
    "AXPopUpButton": "ComboBoxControl",
    "AXRadioButton": "RadioButtonControl",
    "AXCheckBox": "CheckBoxControl",
    "AXMenuItem": "MenuItemControl",
    "AXMenu": "MenuControl",
    "AXMenuBar": "MenuBarControl",
    "AXTable": "TableControl",
    "AXGrid": "TableControl",
    "AXRow": "CustomControl",
    "AXCell": "DataItemControl",
    "AXWebArea": "DocumentControl",
    "AXWindow": "WindowControl",
    "AXLink": "HyperlinkControl",
    "AXList": "ListControl",
    "AXTabGroup": "TabControl",
    "AXScrollArea": "PaneControl",
    "AXSplitGroup": "PaneControl",
    "AXToolbar": "ToolBarControl",
    "AXProgressIndicator": "ProgressBarControl",
    "AXSlider": "SliderControl",
    "AXApplication": "PaneControl",
}
_SUBROLES = {
    "AXTabButton": "TabItemControl",
    "AXApplicationDialog": "CustomControl",
    "AXApplicationAlertDialog": "CustomControl",
    "AXDialog": "CustomControl",
    "AXUserInterfaceTooltip": "ToolTipControl",
    "AXSearchField": "EditControl",
}
# Roles whose Windows name is computed from their contents when they have
# no label of their own.
_NAME_FROM_CONTENTS = {"ButtonControl", "MenuItemControl", "RadioButtonControl", "TabItemControl",
                       "DataItemControl", "CustomControl", "ToolTipControl", "HyperlinkControl",
                       "CheckBoxControl", "TextControl"}


class _Rect:
    __slots__ = ("left", "top", "right", "bottom")

    def __init__(self, l, t, r, b):
        self.left, self.top, self.right, self.bottom = int(l), int(t), int(r), int(b)

    def width(self):
        return self.right - self.left

    def height(self):
        return self.bottom - self.top


def _screens():
    try:
        err, ids, n = Quartz.CGGetActiveDisplayList(16, None, None)
        out = []
        for d in ids[:n]:
            b = Quartz.CGDisplayBounds(d)
            out.append((b.origin.x, b.origin.y, b.origin.x + b.size.width, b.origin.y + b.size.height))
        return out or [(0, 0, 10 ** 5, 10 ** 5)]
    except Exception:
        return [(0, 0, 10 ** 5, 10 ** 5)]


class _Invoke:
    def __init__(self, c):
        self._c = c

    def Invoke(self):
        err = AXUIElementPerformAction(self._c.el, "AXPress")
        if err != 0:
            raise RuntimeError(f"AXPress failed ({err})")


class _Selection:
    def __init__(self, c):
        self._c = c

    @property
    def IsSelected(self):
        v = _ax(self._c.el, "AXValue")
        if v is None:
            v = _ax(self._c.el, "AXSelected")
        try:
            return bool(int(v))
        except Exception:
            return bool(v)

    def Select(self):
        if AXUIElementPerformAction(self._c.el, "AXPress") != 0:
            self._c.Click()


class _Value:
    def __init__(self, c):
        self._c = c

    @property
    def Value(self):
        return _text(_ax(self._c.el, "AXValue"))

    def SetValue(self, text):
        AXUIElementSetAttributeValue(self._c.el, "AXValue", text)


class Control:
    """One accessibility node, with the attribute names of uiautomation.Control."""

    def __init__(self, el, handle=None):
        self.el = el
        self._handle = handle
        self._a = None
        self._name = None

    # identity
    def __eq__(self, other):
        return isinstance(other, Control) and CFEqual(self.el, other.el)

    def __hash__(self):
        return CFHash(self.el)

    def _attrs(self):
        if self._a is None:
            try:
                err, vals = AXUIElementCopyMultipleAttributeValues(self.el, _BASIC, 0, None)
            except Exception:
                err, vals = -1, None
            if err != 0 or vals is None:
                vals = [_ax(self.el, a) for a in _BASIC]
            self._a = {k: (None if v is None or _is_error(v) else v) for k, v in zip(_BASIC, vals)}
        return self._a

    @property
    def Role(self):
        return _text(self._attrs()["AXRole"])

    @property
    def ControlTypeName(self):
        a = self._attrs()
        sub = _text(a["AXSubrole"])
        if sub in _SUBROLES:
            return _SUBROLES[sub]
        return _ROLES.get(_text(a["AXRole"]), "GroupControl")

    @property
    def Name(self):
        if self._name is None:
            a = self._attrs()
            role = _text(a["AXRole"])
            if role == "AXStaticText":
                name = _text(a["AXValue"]) or _text(a["AXTitle"]) or _text(a["AXDescription"])
            else:
                name = _text(a["AXTitle"]) or _text(a["AXDescription"])
                if not name and role in ("AXTextField", "AXTextArea", "AXComboBox", "AXSearchField"):
                    name = _text(a["AXPlaceholderValue"])
                if not name and self.ControlTypeName in _NAME_FROM_CONTENTS and role != "AXWindow":
                    name = " ".join(_contents(self, 8).split())
            self._name = name
        return self._name

    @property
    def AutomationId(self):
        a = self._attrs()
        if _text(a["AXRole"]) == "AXWebArea":
            return "RootWebArea"
        return _text(a["AXDOMIdentifier"])

    @property
    def ClassName(self):
        return _text(self._attrs()["AXRole"])

    @property
    def BoundingRectangle(self):
        a = self._attrs()
        p, s = _point(a["AXPosition"]) if a["AXPosition"] is not None else None, \
            _size(a["AXSize"]) if a["AXSize"] is not None else None
        if not p or not s:
            return _Rect(0, 0, 0, 0)
        return _Rect(p[0], p[1], p[0] + s[0], p[1] + s[1])

    @property
    def IsOffscreen(self):
        r = self.BoundingRectangle
        if r.right <= r.left or r.bottom <= r.top:
            return True
        return not any(r.right > s[0] and r.left < s[2] and r.bottom > s[1] and r.top < s[3]
                       for s in _screens())

    @property
    def NativeWindowHandle(self):
        return self._handle

    def classes(self):
        v = _ax(self.el, "AXDOMClassList")
        try:
            return [str(x) for x in v] if v is not None else []
        except Exception:
            return []

    # tree
    def GetChildren(self):
        kids = _ax(self.el, "AXChildren")
        if not kids:
            return []
        out = []
        for k in kids:
            c = Control(k, self._handle)
            # Tables also list their columns as children; Windows does not.
            if self.Role in ("AXTable", "AXGrid") and c.Role == "AXColumn":
                continue
            out.append(c)
        return out

    def GetParentControl(self):
        p = _ax(self.el, "AXParent")
        return Control(p, self._handle) if p is not None else None

    def GetRuntimeId(self):
        return [CFHash(self.el)]

    # patterns
    def GetInvokePattern(self):
        return _Invoke(self)

    def GetSelectionItemPattern(self):
        return _Selection(self)

    def GetValuePattern(self):
        return _Value(self)

    # actions
    def SetActive(self):
        pid = _pid_of(self.el)
        if pid:
            _activate_pid(pid)
        AXUIElementPerformAction(self.el, "AXRaise")
        return True

    def Click(self, x=None, y=None, simulateMove=True, waitTime=0.5):
        r = self.BoundingRectangle
        Click((r.left + r.right) // 2, (r.top + r.bottom) // 2, waitTime=waitTime)


def _contents(node, depth):
    """A node's text, the way Chromium computes a name from contents: its
    descendants' texts, or a child's own label in place of its subtree."""
    if depth <= 0:
        return ""
    parts = []
    for k in node.GetChildren():
        a = k._attrs()
        role = _text(a["AXRole"])
        if role == "AXStaticText":
            parts.append(_text(a["AXValue"]))
            continue
        own = _text(a["AXTitle"]) or _text(a["AXDescription"])
        if own and role not in ("AXGroup", "AXRow", "AXCell"):
            parts.append(own)
            continue
        parts.append(_contents(k, depth - 1))
    return " ".join(p for p in parts if p)


def _pid_of(el):
    try:
        from ApplicationServices import AXUIElementGetPid
        err, pid = AXUIElementGetPid(el, None)
        return pid if err == 0 else None
    except Exception:
        return None


# --- windows ----------------------------------------------------------------------

_HANDLES = {}       # handle -> (AX window element, pid)

try:
    _AX_LIB = ctypes.cdll.LoadLibrary(
        "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
    _GET_WINDOW = _AX_LIB._AXUIElementGetWindow
    _GET_WINDOW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    _GET_WINDOW.restype = ctypes.c_int32
except Exception:
    _GET_WINDOW = None


def _window_id(win):
    if _GET_WINDOW is not None:
        wid = ctypes.c_uint32(0)
        try:
            if _GET_WINDOW(objc.pyobjc_id(win), ctypes.byref(wid)) == 0 and wid.value:
                return int(wid.value)
        except Exception:
            pass
    return int(CFHash(win))


def app_pids(bundle_id):
    return [a.processIdentifier() for a in
            NSRunningApplication.runningApplicationsWithBundleIdentifier_(bundle_id)]


def wake_app(pid):
    """Chromium builds its accessibility tree only for clients that ask:
    Electron apps listen for AXManualAccessibility, Chrome for
    AXEnhancedUserInterface."""
    app = AXUIElementCreateApplication(pid)
    AXUIElementSetMessagingTimeout(app, 5.0)
    for attr in ("AXManualAccessibility", "AXEnhancedUserInterface"):
        try:
            AXUIElementSetAttributeValue(app, attr, True)
        except Exception:
            pass
    return app


def app_windows(bundle_id):
    """[(handle, title, "AXWindow")] for the app's normal windows."""
    out = []
    for pid in app_pids(bundle_id):
        app = wake_app(pid)
        for w in _ax(app, "AXWindows") or []:
            sub = _text(_ax(w, "AXSubrole"))
            if sub and sub not in ("AXStandardWindow",):
                continue
            h = _window_id(w)
            _HANDLES[h] = (w, pid)
            out.append((h, _text(_ax(w, "AXTitle")), "AXWindow"))
    return out


def ControlFromHandle(handle):
    w, pid = _HANDLES[handle]
    return Control(w, handle)


def handle_pid(handle):
    item = _HANDLES.get(handle)
    return item[1] if item else None


def _activate_pid(pid):
    app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    if app is not None:
        app.activateWithOptions_(1 << 1)      # NSApplicationActivateIgnoringOtherApps
        if hasattr(app, "unhide"):
            app.unhide()


def frontmost_pid():
    # NSWorkspace's answer only updates while a run loop turns, which the
    # worker has none of: it went stale and cost 0.45s per check (2026-12-05).
    # The accessibility system-wide element answers live.
    from ApplicationServices import AXUIElementCreateSystemWide, AXUIElementGetPid
    app = _ax(AXUIElementCreateSystemWide(), "AXFocusedApplication")
    if app is not None:
        try:
            err, pid = AXUIElementGetPid(app, None)
            if err == 0:
                return pid
        except Exception:
            pass
    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    return app.processIdentifier() if app is not None else None


def bring_to_front(handle):
    item = _HANDLES.get(handle)
    if not item:
        return False
    w, pid = item
    if frontmost_pid() == pid and not _ax(w, "AXMinimized"):
        return True                     # already in front: no 0.15s wait
    for _ in range(3):
        if _ax(w, "AXMinimized"):
            AXUIElementSetAttributeValue(w, "AXMinimized", False)
        _activate_pid(pid)
        AXUIElementPerformAction(w, "AXRaise")
        AXUIElementSetAttributeValue(w, "AXMain", True)
        time.sleep(0.15)
        if frontmost_pid() == pid:
            return True
    return frontmost_pid() == pid


# --- mouse and keyboard ---------------------------------------------------------------

def _post(ev):
    Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)


def _cursor():
    ev = Quartz.CGEventCreate(None)
    p = Quartz.CGEventGetLocation(ev)
    return p.x, p.y


def MoveTo(x, y, moveSpeed=1, waitTime=0.5):
    """Move with real intermediate mouse-move events (hover menus and
    Infloww's shift popups need them)."""
    sx, sy = _cursor()
    steps = max(2, min(12, int(max(abs(x - sx), abs(y - sy)) / 40)))
    for i in range(1, steps + 1):
        px, py = sx + (x - sx) * i / steps, sy + (y - sy) * i / steps
        _post(Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventMouseMoved, (px, py),
                                             Quartz.kCGMouseButtonLeft))
        time.sleep(0.003)
    time.sleep(waitTime)


def Click(x, y, waitTime=0.5, jump=False, press=0.03):
    """jump: put the cursor there without moving across what lies between
    (no hover popups on the way)."""
    if jump:
        Quartz.CGWarpMouseCursorPosition((x, y))
        Quartz.CGAssociateMouseAndMouseCursorPosition(True)
        time.sleep(0.015)
    else:
        MoveTo(x, y, waitTime=0.015)
    for kind in (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp):
        ev = Quartz.CGEventCreateMouseEvent(None, kind, (x, y), Quartz.kCGMouseButtonLeft)
        Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventClickState, 1)
        _post(ev)
        time.sleep(press)           # 0.015 made the shift popup's delete icon miss
    time.sleep(waitTime)


def _wheel(lines, waitTime):
    _post(Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitLine, 1, int(lines)))
    time.sleep(waitTime)


def WheelDown(wheelTimes=1, interval=0.05, waitTime=0.5):
    for _ in range(wheelTimes):
        _wheel(-3, interval)
    time.sleep(waitTime)


def WheelUp(wheelTimes=1, interval=0.05, waitTime=0.5):
    for _ in range(wheelTimes):
        _wheel(3, interval)
    time.sleep(waitTime)


_KEYS = {"esc": 53, "escape": 53, "enter": 36, "return": 36, "delete": 51, "del": 51,
         "back": 51, "backspace": 51, "tab": 48, "space": 49, "left": 123, "right": 124,
         "down": 125, "up": 126, "home": 115, "end": 119, "pageup": 116, "pagedown": 121}
# Windows Ctrl shortcuts are Cmd on a Mac (select all, copy, paste).
_MODS = {"ctrl": Quartz.kCGEventFlagMaskCommand, "control": Quartz.kCGEventFlagMaskCommand,
         "cmd": Quartz.kCGEventFlagMaskCommand, "win": Quartz.kCGEventFlagMaskCommand,
         "shift": Quartz.kCGEventFlagMaskShift, "alt": Quartz.kCGEventFlagMaskAlternate}
_LETTER_CODES = {"a": 0, "c": 8, "v": 9, "x": 7, "z": 6}


def _key(code, flags=0):
    for down in (True, False):
        ev = Quartz.CGEventCreateKeyboardEvent(None, code, down)
        Quartz.CGEventSetFlags(ev, flags)
        _post(ev)
        time.sleep(0.01)


def _char(ch, flags=0):
    if flags and ch.lower() in _LETTER_CODES:
        _key(_LETTER_CODES[ch.lower()], flags)
        return
    for down in (True, False):
        ev = Quartz.CGEventCreateKeyboardEvent(None, 0, down)
        Quartz.CGEventKeyboardSetUnicodeString(ev, len(ch.encode("utf-16-le")) // 2, ch)
        Quartz.CGEventSetFlags(ev, 0)
        _post(ev)
        time.sleep(0.004)


def TypeString(text, waitTime=0.0):
    """Type plain text as few key events as possible: one event carries up
    to 20 characters (each key alone cost ~0.03s)."""
    for i in range(0, len(text), 20):
        part = text[i:i + 20]
        for down in (True, False):
            ev = Quartz.CGEventCreateKeyboardEvent(None, 0, down)
            Quartz.CGEventKeyboardSetUnicodeString(ev, len(part.encode("utf-16-le")) // 2, part)
            Quartz.CGEventSetFlags(ev, 0)
            _post(ev)
            time.sleep(0.004)
    time.sleep(waitTime)


def SendKeys(text, interval=0.01, waitTime=0.5, charMode=True):
    """uiautomation's key syntax: {Esc}, {Enter}, {Ctrl}a, {{} for "{"."""
    i, flags = 0, 0
    while i < len(text):
        ch = text[i]
        if ch == "{":
            j = text.find("}", i + 2) if text[i + 1:i + 2] == "}" else text.find("}", i + 1)
            token = text[i + 1:j]
            i = j + 1
            low = token.lower()
            if low in _MODS:
                flags |= _MODS[low]
                continue
            if low in _KEYS:
                _key(_KEYS[low], flags)
            else:
                for c in token:
                    _char(c, flags)
            flags = 0
        else:
            _char(ch, flags)
            flags = 0
            i += 1
        time.sleep(interval)
    time.sleep(waitTime)


# --- screen -----------------------------------------------------------------------------

def pixel(x, y):
    """(r, g, b) at screen point (x, y). Needs Screen Recording permission."""
    fd, path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        subprocess.run(["screencapture", "-x", "-R", f"{int(x)},{int(y)},1,1", "-t", "png", path],
                       check=True, timeout=5)
        rep = NSBitmapImageRep.imageRepWithData_(NSData.dataWithContentsOfFile_(path))
        c = rep.colorAtX_y_(rep.pixelsWide() // 2, rep.pixelsHigh() // 2)
        return (int(c.redComponent() * 255), int(c.greenComponent() * 255), int(c.blueComponent() * 255))
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


# --- popups hidden by an open form ------------------------------------------------------
#
# While a modal form is open, Chromium on a Mac leaves everything outside it
# out of the accessibility tree - dropdown lists included, as they are drawn
# outside the form. Hit-testing a point over such a list answers with the
# page itself (AXWebArea) instead of a part of the form, which is enough to
# find the list's edges and click its rows by position.

def _over_page(app, x, y):
    from ApplicationServices import AXUIElementCopyElementAtPosition
    try:
        err, el = AXUIElementCopyElementAtPosition(app, float(x), float(y), None)
    except Exception:
        return False
    return err == 0 and el is not None and _text(_ax(el, "AXRole")) == "AXWebArea"


def over_hidden_list(pid, x, y):
    """Whether (x, y) is over a list hidden from accessibility (see below)."""
    return _over_page(AXUIElementCreateApplication(pid), x, y)


def hidden_popup(pid, x, top, bottom, reach=450):
    """(top, bottom) of a list hidden from accessibility that opened right
    above `top` or right below `bottom` at screen x, or None."""
    app = AXUIElementCreateApplication(pid)
    best = None
    for start, step in ((bottom + 1, 2), (top - 1, -2)):
        # the list sits a few points off the field
        first = next((y for y in range(int(start), int(start) + 10 * step, step) if _over_page(app, x, y)), None)
        if first is None:
            continue
        # Big steps, then point by point at the edge: hit-tests cost a
        # few ms each and the list is ~300 points tall.
        y, big = first, step * 4
        while abs(y - first) < reach and _over_page(app, x, y + big):
            y += big
        while abs(y - first) < reach and _over_page(app, x, y + step // abs(step)):
            y += step // abs(step)
        lo, hi = sorted((first, y))
        if hi - lo > 20 and (best is None or hi - lo > best[1] - best[0]):
            best = (lo, hi)
    return best
