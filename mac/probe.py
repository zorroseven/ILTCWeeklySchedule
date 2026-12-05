"""Dump what the app sees of Infloww and Chrome (for fixing the Mac port).
Run through the app so it has the app's permissions:
    open -a "ILTC WEEKLY SCHEDULE" --args --probe
Writes mac/probe-out/*.txt and quits. With mac/probe-cmd.json (a list of
worker arguments) it runs the worker instead, into probe-out/worker.txt."""
import os
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
OUT = os.path.join(HERE, "probe-out")
os.makedirs(OUT, exist_ok=True)


def dump(f, node, depth=0, max_depth=60, counter=[0]):
    counter[0] += 1
    if counter[0] > 20000:
        return
    try:
        r = node.BoundingRectangle
        f.write("  " * depth + f"{node.ControlTypeName} [{node.Role}/{node._attrs().get('AXSubrole') or ''}] "
                f"name={node.Name!r} id={node.AutomationId!r} rect=({r.left},{r.top},{r.right},{r.bottom})"
                f"{' OFF' if node.IsOffscreen else ''}\n")
    except Exception as e:
        f.write("  " * depth + f"<error {e}>\n")
    if depth >= max_depth:
        return
    for c in node.GetChildren():
        dump(f, c, depth + 1, max_depth, counter)


def main():
    import mac_auto
    from schedule_shared import infloww_windows, chrome_windows
    try:
        mac_auto.check_trusted()
    except RuntimeError:
        pass
    with open(os.path.join(OUT, "status.txt"), "w") as f:
        f.write(f"trusted={mac_auto.AXIsProcessTrusted()}\n")
        try:
            f.write(f"pixel(10,10)={mac_auto.pixel(10, 10)}\n")
        except Exception as e:
            f.write(f"pixel error {e}\n")
    for label, fn in (("infloww", infloww_windows), ("chrome", chrome_windows)):
        wins = fn()
        time.sleep(1.0)
        wins = fn()          # second call: the tree is built once woken
        for i, (h, title, cls) in enumerate(wins):
            t = time.time()
            with open(os.path.join(OUT, f"{label}-{i}.txt"), "w") as f:
                f.write(f"# {title!r}\n")
                dump(f, mac_auto.ControlFromHandle(h), counter=[0])
                f.write(f"# {time.time() - t:.1f}s\n")


def worker(args):
    """Run schedule_worker with `args`, its output to probe-out/worker.txt."""
    import io
    import contextlib
    import schedule_worker
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        result = schedule_worker.main(["schedule_worker.py"] + args)
    with open(os.path.join(OUT, "worker.txt"), "w") as f:
        f.write(buf.getvalue() + "\nRESULT " + __import__("json").dumps(result, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    try:
        cmd = os.path.join(HERE, "probe-cmd.json")
        if os.path.exists(cmd):
            args = __import__("json").load(open(cmd))
            os.remove(cmd)
            if args and args[0] == "py":
                import io, contextlib
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    exec(open(args[1]).read(), {"__name__": "probe_py"})
                open(os.path.join(OUT, "worker.txt"), "w").write(buf.getvalue())
            else:
                worker(args)
            sys.exit(0)
        main()
    except Exception:
        with open(os.path.join(OUT, "error.txt"), "w") as f:
            f.write(traceback.format_exc())
