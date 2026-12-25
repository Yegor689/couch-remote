"""The journal (what dev/log reads): what goes in, what never does, and how it is put in words."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import stat
import tempfile
import types

from common import ROOT, check, fr, run

loader = importlib.machinery.SourceFileLoader("devlog", os.path.join(ROOT, "dev", "log"))
devlog = importlib.util.module_from_spec(importlib.util.spec_from_loader("devlog", loader))
loader.exec_module(devlog)


def journal_tests():
    """What goes in, and what never does."""
    fr.note("start", code="x")
    check("off until opened: tests write nothing", fr.journal.file is None)

    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "events.jsonl")
        fr.journal.open(path)
        read = lambda: [json.loads(x) for x in open(path, encoding="utf-8")]  # noqa: E731
        check("only this user can read it", stat.S_IMODE(os.stat(path).st_mode) == 0o600)

        dev = types.SimpleNamespace(note_input=lambda: None, text=lambda s: None, grid_at=None)
        web = types.SimpleNamespace(hub=types.SimpleNamespace(device=dev, start_script=lambda *a: None))
        for m in ({"t": "text", "s": "hunter2"}, {"t": "script", "src": 'type "hunter2"', "run": True}):
            try:
                fr.Web.on_message(web, m)
            except Exception:  # noqa: BLE001  (only the journal matters here)
                pass
        raw = open(path, encoding="utf-8").read()
        check("typed text and scripts: only the length", "hunter2" not in raw and '"chars": 7' in raw, raw)

        n = len(read())
        for t in ("xray", "blank", "health", "rv"):
            fr.note_message(t, {"t": t})
        for _ in range(5):
            fr.note_message("wheel", {"t": "wheel", "dy": 1})
        fr.note_message("note", {"k": "anything", "m": "x"})
        fr.note_message("note", {"k": "error", "m": "y" * 999})
        got = read()[n:]
        check("regular questions aren't noted, a scroll once, a page's error shortened",
              [d["e"] for d in got] == ["input", "page"] and len(got[1]["m"]) == 300, got)

        try:
            raise ValueError("boom")
        except ValueError as e:
            fr.log("thing failed:", repr(e), exc=e, quiet=True)
        last = read()[-1]
        check("an error says where it was raised", last["where"][0].startswith("journal_tests:"), last)

        fr.JOURNAL_MAX = 2000
        for i in range(40):
            fr.note("x", i=i, pad="." * 60)
        kept = [json.loads(x)["i"] for f in (path + ".1", path) for x in open(f) if '"e": "x"' in x]
        check("a full journal keeps one old file, the newest entries last", kept[-1] == 39 and os.path.getsize(path) < 2200, kept)
        fr.journal.file.close()
        fr.journal.file = None


def load_tests():
    """The TV's load, from its own lines."""
    stat1 = "cpu  100 0 100 800 0 0 0 0\nP 7 (media.codec) S 1 1 0 0 -1 0 0 0 0 0 50 10 0 0\nP 9 (a (b) c) S 1 1 0 0 -1 0 0 0 0 0 5 5 0 0\n"
    stat2 = "cpu  200 0 150 1050 0 0 0 0\nP 7 (media.codec) S 1 1 0 0 -1 0 0 0 0 0 140 20 0 0\nP 9 (a (b) c) S 1 1 0 0 -1 0 0 0 0 0 5 5 0 0\n"
    got = fr.parse_load(stat1 + stat2 + "L 21.5 20 19 4/3101 5\nMemAvailable:  2048000 kB\n")
    check("the TV's load", got == {"load": 21.5, "free": 2000, "busy": 38, "top": [["media.codec", 100]]}, got)
    check("...of an answer cut short", fr.parse_load(stat1) == {} and fr.parse_load("") == {})


def words_tests():
    """dev/log puts it in words."""
    for d, want, level in (
            ({"e": "input", "t": "key", "c": 4}, "> key Back", 1),
            ({"e": "input", "t": "text", "chars": 7}, "> text (7 characters)", 1),
            ({"e": "input", "t": "system", "a": "ambient"}, "> system ambient", 1),
            ({"e": "timeout", "cmd": "helper xray", "s": 6}, "no answer in 6 s: helper xray", 2),
            ({"e": "reset", "why": "page opened", "done": False}, "encoder restart (page opened): not needed, one is due", 0),
            ({"e": "picture", "frames": 150, "s": 30, "kb": 3840, "behind": 0.3}, "picture: 5.0 fps, 1.0 Mbit/s, at most 0.3 s behind", 1),
            ({"e": "picture", "q": "smooth", "frames": 410, "s": 30, "kb": 3840, "behind": 0.3, "late": 0.04, "moves": 400, "moving": 10,
              "tv": {"busy": 80, "ours": 30, "avail": 614400, "temp": 43.0, "hot": 0, "offered": 500, "taken": 400, "wait": 5, "copy": 3,
                     "encode": 15, "send": 1}},
             "picture (smooth): 40 fps while moving (10 of 30 s), 1.0 Mbit/s, usually 0.04 and at most 0.3 s behind; TV 80% busy "
             "(30% ours), 43 °C, 600 MB free; a frame waits 5, copy 3, encode 15, send 1 ms; 20% skipped", 1),
            ({"e": "nopicture", "s": 3.0, "x264": True, "asleep": False, "app": "a.b"}, "no picture after 3 s (x264, a.b)", 2),
            ({"e": "nopicture", "s": 3.0, "x264": True, "asleep": True, "app": "a.b"}, "no picture after 3 s (x264, a.b, TV asleep)", 1),
            ({"e": "log", "m": "session ended: ConnectionError('the picture stopped: the encoder stopped (signal 9)')"},
             "session ended: ConnectionError('the picture stopped: the encoder stopped (signal 9)')", 2),
            ({"e": "log", "m": "xray failed: TimeoutError()", "where": ["a:1", "b:2"]}, "xray failed: TimeoutError()   [a:1 > b:2]", 2)):
        check(f"dev/log words: {want}", devlog.words(d) == (want, level), devlog.words(d))


def picture_sum_tests():
    """The picture's sums, and dev/log --days."""
    p = fr.PicSum(100.0)
    for i in range(11):
        p.frame(100 + i * 0.1, 1024, 0.02)
    p.frame(120.0, 1024, 0.5)   # 19 s of a still screen
    got = p.sums(130.0)
    check("the picture's sum counts the time in motion, not the pauses", (got["moves"], got["moving"], got["frames"], got["s"], got["behind"])
          == (10, 1.0, 12, 30.0, 0.5) and round(devlog.fps(got)) == 10, got)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        pic = {"at": 1e9, "e": "picture", "q": "smooth", "x264": True, "behind": 0.3, "late": 0.04, "s": 30, "tv": {"busy": 80, "ours": 30}}
        devlog.days([{"at": 1e9, "e": "start", "code": "v1"}, {**pic, "moves": 400, "moving": 10}, {**pic, "moves": 400, "moving": 30},
                     {"at": 1e9, "e": "timeout", "cmd": "x", "s": 6}, {"at": 1e9, "e": "start", "code": "v2"}, {**pic, "moves": 100, "moving": 10}])
    rows = [x.split()[1:] for x in out.getvalue().splitlines()[1:]]
    check("dev/log --days: by version, weighted by time in motion", rows == [["v1", "540p", "20", "0.04s", "0.3s", "80%", "30%", "0.7", "min"],
          ["v1", "1", "went", "wrong"], ["v2", "540p", "10", "0.04s", "0.3s", "80%", "30%", "0.2", "min"]], out.getvalue())
    check("dev/log since: 15m", devlog.since("15m", 10000) == 10000 - 900)


def log_tests():
    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "log")
        with open(path, "ab") as f:
            f.write(b"".join(b"line %d\n" % i for i in range(1000)))
            f.flush()
            fr.trim_log(path, f.fileno(), 100_000)
            check("a short log is left alone", os.path.getsize(path) == 8890, os.path.getsize(path))
            fr.trim_log(path, f.fileno(), 4000)
            f.write(b"next\n")
        lines = open(path).read().splitlines()
        check("a long log keeps its newest half, whole lines, and goes on",
              lines[-2:] == ["line 999", "next"] and lines[0].startswith("line ") and 1900 < os.path.getsize(path) <= 2010, (lines[:1], lines[-2:]))
        path = os.path.join(folder, "d.json")
        open(path, "w").close()
        fr.save_json_file(path, {"a": 1})
        check("saved TV details are for this user only", os.stat(path).st_mode & 0o777 == 0o600 and fr.load_json_file(path) == {"a": 1})


run(journal_tests, load_tests, words_tests, picture_sum_tests, log_tests)
