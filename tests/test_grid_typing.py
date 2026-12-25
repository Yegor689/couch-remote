"""Typing on Fire TV's Search grid (no TV needed).

A small stand-in for the TV ("FakeTV") moves the highlight the way the real grid
does, including the moves between the wide bottom keys and the columns above them,
where the real TV may go either way depending on timing: the stand-in picks at
random there, so a route only passes if it works whichever way the TV goes.
OK on a key types into a pretend search box, so tests check the text that results.
"""
import asyncio
import itertools
import random
import types

from common import bare_device, check, fr, run

# ---- the TV's grid, as measured (positions in a 960-wide video, like the remote uses)

SPANS = {0: (0, 1), 1: (2, 3, 4), 2: (4, 5)}                         # wide key -> columns under it
DOWN_TO = {0: (0,), 1: (0,), 2: (1,), 3: (1,), 4: (1, 2), 5: (2,)}  # last-row column -> wide keys


def grid_nodes():
    """The Search page's focusable items, as the screen reader lists them."""
    nodes = [fr.Node((96, 18, 128, 50), "Search", "android.view.View", False),
             fr.Node((156, 18, 194, 50), "Home", "android.view.View", False)]
    for r, row in enumerate(fr.GRID_ROWS):
        for c, ch in enumerate(row):
            x, y = 53 + 31 * c, 90 + 33 * r
            nodes.append(fr.Node((x, y, x + 30, y + 30), ch, "android.view.View", False))
    for i, name in enumerate(fr.GRID_BOTTOM):
        x = 52 + 63 * i
        nodes.append(fr.Node((x, 288, x + 63, 312), name, "android.view.View", False))
    return nodes


class FakeTV:
    def __init__(self, seed=1):
        self.rand = random.Random(seed)
        self.pos = None          # (row, col) of the highlight on the grid, None = elsewhere
        self.text = ""
        self.left_grid = False   # an arrow took the highlight off the grid
        self.on_tab = False      # the highlight is on the Search tab: Down enters the grid at "a"
        self.keys_sent = []
        self.nodes = grid_nodes()

    def press(self, code):
        self.keys_sent.append(code)
        if self.pos is None:
            if self.on_tab and code == fr.KC_DOWN:
                self.pos, self.on_tab = fr.GRID_POS["a"], False
            return
        r, c = self.pos
        bottom = len(fr.GRID_ROWS)
        if code == fr.KC_CENTER:
            name = (fr.GRID_ROWS[r][c] if r < bottom else fr.GRID_BOTTOM[c])
            if name == "space":
                self.text += " "
            elif name == "backspace":
                self.text = self.text[:-1]
            elif name == "clear":
                self.text = ""
            else:
                self.text += name
        elif r == bottom:
            if code == fr.KC_UP:
                self.pos = (bottom - 1, self.rand.choice(SPANS[c]))
            elif code == fr.KC_LEFT:
                self.pos = (r, max(0, c - 1))
            elif code == fr.KC_RIGHT:
                self.pos = (r, min(2, c + 1))
            else:
                self.left_grid = True
        elif code == fr.KC_DOWN:
            self.pos = (r + 1, c) if r < bottom - 1 else (bottom, self.rand.choice(DOWN_TO[c]))
        elif code == fr.KC_UP:
            if r == 0:
                self.left_grid = True
            self.pos = (max(0, r - 1), c)
        elif code == fr.KC_LEFT:
            self.pos = (r, max(0, c - 1))     # Left on the first column does nothing
        elif code == fr.KC_RIGHT:
            if c == 5:
                self.left_grid = True
            self.pos = (r, min(5, c + 1))

    def lit_name(self):
        if self.pos is None:
            return None
        r, c = self.pos
        return fr.GRID_ROWS[r][c] if r < len(fr.GRID_ROWS) else fr.GRID_BOTTOM[c]

    def brightness_at(self, x, y):
        for n in self.nodes:
            if n.contains(x, y) and n.label.lower() in fr.GRID_POS:
                if n.label.lower() == self.lit_name():
                    return 241
                return 58 if n.label.lower() == "clear" else 10
        return 10


class FakeReader:
    """Answers the remote's questions about the screen from a FakeTV."""

    def __init__(self, tv):
        self.tv, self.available, self.calls = tv, True, []

    async def ask(self, command, expect, background=False):
        self.calls.append(command.split()[0])
        if command.startswith("lit "):
            parts = command.split()
            vw = int(parts[1])
            pts = list(map(int, parts[2:]))
            scale = 960 / vw
            return {"lit": [self.tv.brightness_at(pts[i] * scale, pts[i + 1] * scale)
                            for i in range(0, len(pts), 2)]}
        raise AssertionError(f"unexpected helper command {command!r}")

    async def click(self, x, y, video_w, press=True):
        """Accessibility focus: moves the highlight onto the key (a moment later on the
        real TV; immediately here)."""
        self.calls.append("click")
        for n in self.tv.nodes:
            if n.contains(x, y):
                name = n.label.lower()
                if name in fr.GRID_POS:
                    self.tv.pos = fr.GRID_POS[name]
                return {"found": 1, "label": n.label, "focus": 1, "click": 0}
        return {}


def make_device(tv):
    d = bare_device(fr.LAUNCHER_PKG)
    d.reader = FakeReader(tv)
    d.key = lambda code, repeat=0: tv.press(code)
    d.injected = []
    d.inject_text = d.injected.append
    d.dumps = 0

    async def dump_ui():
        d.dumps += 1
        return fr.LAUNCHER_PKG, tv.nodes
    d.dump_ui = dump_ui
    return d


def says(d):
    return [m["m"] for m in d.hub.sent if m.get("t") == "nav"]


async def type_and_wait(d, text):
    d.grid_type(text)
    await d.grid_task


# ---- tests

def test_every_route_whatever_the_tv_picks():
    def moves(pos, k):
        tv = FakeTV()
        out = set()
        for seed in range(12):     # enough tries to see every choice the TV can make
            tv.rand.seed(seed)
            tv.pos, tv.left_grid = pos, False
            tv.press(k)
            out.add(None if tv.left_grid else tv.pos)
        return out

    bad = []
    for a, b in itertools.product(fr.GRID_POS, fr.GRID_POS):
        states = {fr.GRID_POS[a]}
        for k in fr.grid_route(a, b):
            states = set().union(*(moves(p, k) for p in states if p is not None)) | (
                {None} if None in states else set())
        if states != {fr.GRID_POS[b]}:
            bad.append((a, b))
    check(f"all {len(fr.GRID_POS) ** 2} routes land on the right key", not bad, f"{len(bad)} wrong, e.g. {bad[:3]}")


async def test_fast_typing_from_a_known_key():
    for seed in range(5):
        tv = FakeTV(seed)
        tv.pos = fr.GRID_POS["e"]
        d = make_device(tv)
        d.grid_at, d.grid_at_time = "e", fr.time.monotonic()
        await type_and_wait(d, "The Lord of the Rings 2 1990")
        ok = tv.text == "the lord of the rings 2 1990" and not tv.left_grid
        if not ok:
            break
    check("fast typing types the right text", ok, repr(tv.text))
    check("fast typing never reads the screen", d.dumps == 0 and not d.reader.calls, d.reader.calls)


async def test_backspace_in_order():
    tv = FakeTV()
    tv.pos = fr.GRID_POS["a"]
    d = make_device(tv)
    d.grid_at, d.grid_at_time = "a", fr.time.monotonic()
    await type_and_wait(d, "dunxx\b\be")
    check("backspace removes letters in order", tv.text == "dune", repr(tv.text))


async def test_after_a_pause_one_look_at_the_picture():
    tv = FakeTV()
    tv.pos = fr.GRID_POS["k"]
    d = make_device(tv)
    d.grid_keys, d.grid_keys_w = {n.label.lower(): n for n in tv.nodes}, 960
    d.grid_at, d.grid_at_time = "a", -1e9   # long ago: not trusted any more
    await type_and_wait(d, "dune")
    check("after a pause the highlight is found in the picture", tv.text == "dune", repr(tv.text))
    check("...without reading the whole screen", d.dumps == 0 and d.reader.calls == ["lit"], d.reader.calls)


async def test_first_time_reads_screen_and_remembers_keys():
    tv = FakeTV()
    tv.pos = fr.GRID_POS["7"]
    d = make_device(tv)
    await type_and_wait(d, "hi")
    check("first typing reads the screen once and types", tv.text == "hi" and d.dumps == 1, (tv.text, d.dumps))
    check("the grid's keys are remembered", d.cached_grid_keys() is not None)
    d.w = 1920
    check("...but not for a different video size", d.cached_grid_keys() is None)


async def test_highlight_off_the_grid():
    tv = FakeTV()
    tv.pos = None   # e.g. on the Search tab
    d = make_device(tv)
    await type_and_wait(d, "ok")
    check("highlight elsewhere: moved onto the first key, then typed", tv.text == "ok" and not tv.left_grid, repr(tv.text))


async def test_unknown_character_is_skipped():
    tv = FakeTV()
    tv.pos = fr.GRID_POS["a"]
    d = make_device(tv)
    d.grid_at, d.grid_at_time = "a", fr.time.monotonic()
    await type_and_wait(d, "up!")
    check("a character the grid lacks is skipped, the rest typed", tv.text == "up", repr(tv.text))
    check("...with a message", any("isn't on the TV's search keyboard" in m for m in says(d)), says(d))


async def test_not_on_search_page():
    tv = FakeTV()
    tv.nodes = [fr.Node((0, 0, 100, 100), "Movies", "android.view.View", True)]
    d = make_device(tv)
    opened = []

    async def open_search(nodes=None):
        opened.append(1)
        return None
    d.open_search = open_search
    await type_and_wait(d, "\b")
    check("backspace off the Search page is a plain Delete key", tv.keys_sent == [fr.KC_DEL], tv.keys_sent)
    await type_and_wait(d, "x")
    check("typing elsewhere opens Search (once)", opened == [1], opened)
    check("...and says so if the keyboard never shows", any("Couldn't find" in m for m in says(d)), says(d))


async def test_real_text_box_gets_text():
    tv = FakeTV()
    tv.nodes = grid_nodes() + [fr.Node((300, 60, 600, 90), "query", "android.widget.EditText", True)]
    d = make_device(tv)
    await type_and_wait(d, "abc")
    check("a focused text box gets the text directly", d.injected == ["abc"] and tv.text == "", d.injected)


async def test_lit_key_is_strict():
    tv = FakeTV()
    d = make_device(tv)
    keys = {n.label.lower(): n for n in tv.nodes}
    tv.pos = fr.GRID_POS["q"]
    check("one white key, others dark: that key", await d.lit_key(keys) == "q")
    tv.brightness_at = lambda x, y: 241
    check("everything bright (not the Search page): nothing", await d.lit_key(keys) is None)
    tv.brightness_at = lambda x, y: 140
    check("grey everywhere (some other screen): nothing", await d.lit_key(keys) is None)


async def test_typing_waits_for_search_button():
    tv = FakeTV()
    tv.pos = None
    d = make_device(tv)

    async def opening():   # the Search button: takes a moment, leaves the highlight on "a"
        await asyncio.sleep(0.2)
        tv.pos = fr.GRID_POS["a"]
        d.grid_at, d.grid_at_time = "a", fr.time.monotonic()
    d.nav_task = asyncio.ensure_future(opening())
    await type_and_wait(d, "up")
    check("typing during the Search button waits for it, then types fast",
          tv.text == "up" and d.dumps == 0, (tv.text, d.dumps))


async def test_other_input_forgets_the_highlight():
    tv = FakeTV()
    d = make_device(tv)
    web = types.SimpleNamespace(hub=types.SimpleNamespace(device=d))
    d.note_input = lambda: None
    d.grid_at = "a"
    fr.Web.on_message(web, {"t": "key", "c": fr.KC_DEL})
    check("Backspace keeps the known highlight", d.grid_at == "a")
    fr.Web.on_message(web, {"t": "key", "c": fr.KC_DOWN})
    check("an arrow key from the page forgets it", d.grid_at is None)
    d.grid_at = "a"
    fr.Web.on_message(web, {"t": "click", "x": 10, "y": 10})
    check("a click forgets it", d.grid_at is None)


async def test_open_search_from_home_quick():
    tv = FakeTV()
    tv.pos, tv.on_tab = None, True
    d = make_device(tv)
    d.fg_act = "com.amazon.tv.launcher.ui.HomeActivity_vNext"
    d.grid_keys, d.grid_keys_w = {n.label.lower(): n for n in tv.nodes}, 960
    lit = await d.open_search(nodes=tv.nodes)
    check("Search from Home: no Home press, no screen reads, letters highlighted",
          lit == "a" and 3 not in tv.keys_sent and d.dumps == 0, (lit, tv.keys_sent, d.dumps))
    check("...a single Down onto the letters", tv.keys_sent.count(fr.KC_DOWN) == 1, tv.keys_sent)


async def test_open_search_elsewhere_presses_home():
    tv = FakeTV()
    tv.pos, tv.on_tab = None, True
    d = make_device(tv)
    d.fg_act = "com.amazon.tv.launcher.ui.MainSettingsActivity"
    d.grid_keys, d.grid_keys_w = {n.label.lower(): n for n in tv.nodes}, 960
    lit = await d.open_search()
    check("Search from Settings presses Home first", lit == "a" and tv.keys_sent[0] == 3, tv.keys_sent)


async def test_open_search_home_without_search_in_view():
    tv = FakeTV()
    tv.pos, tv.on_tab = None, True
    d = make_device(tv)
    d.fg_act = "com.amazon.tv.launcher.ui.HomeActivity_vNext"
    d.grid_keys, d.grid_keys_w = {n.label.lower(): n for n in tv.nodes}, 960
    lit = await d.open_search(nodes=[fr.Node((0, 300, 100, 400), "A movie", "android.view.View", True)])
    check("on Home but no Search in view: Home, then Search", lit == "a" and tv.keys_sent[0] == 3, tv.keys_sent)


async def test_open_search_first_time_reads_screen():
    tv = FakeTV()
    tv.pos, tv.on_tab = None, True
    d = make_device(tv)
    d.fg_act = "com.amazon.tv.launcher.ui.HomeActivity_vNext"
    lit = await d.open_search(nodes=tv.nodes)
    check("no key positions yet: reads the screen, then Down", lit == "a" and d.dumps >= 2, (lit, d.dumps))
    check("...and remembers the positions for next time", d.cached_grid_keys() is not None)


def test_grid_dark_is_strict():
    names = list(fr.GRID_POS)
    even = [10] * 36 + [10, 10, 58]
    check("letters up, none lit: dark", fr.grid_dark(names, even))
    check("grey all over (another screen): not dark", not fr.grid_dark(names, [140] * 39))
    pic = [(i * 37) % 90 for i in range(39)]
    check("a dark picture with any detail: not dark", not fr.grid_dark(names, pic))
    check("a lit key: not dark (that is grid_lit)", not fr.grid_dark(names, [241] + even[1:]))
    check("missing values: not dark", not fr.grid_dark(names, even[:10]))


def test_no_highlight_needs_every_key():
    """grid_dark: an answer that is empty or cut short says nothing about the letters."""
    names = list(fr.GRID_POS)
    check("no values, or too few: not known to be dark", not fr.grid_dark(names, []) and not fr.grid_dark(names, [10] * (len(names) - 1))
          and fr.grid_dark(names, [10] * len(names)))


async def test_helper_types_the_key_itself():
    """Some TVs take the helper's request as a press: that letter must not be typed twice."""
    tv = FakeTV()
    tv.pos = None
    d = make_device(tv)
    ask = d.reader.click

    async def click(x, y, video_w, press=True):
        res = await ask(x, y, video_w, press)
        tv.press(fr.KC_CENTER)
        return dict(res, click=1)
    d.reader.click = click
    await type_and_wait(d, "ok")
    check("the helper's own press isn't repeated", tv.text == "ok", repr(tv.text))

    tv = FakeTV()
    tv.pos = None
    d = make_device(tv)

    async def other(x, y, video_w, press=True):
        return {"found": 1, "label": "Movies", "focus": 1, "click": 0}
    d.reader.click = other
    await type_and_wait(d, "ok")
    check("another item took the highlight: nothing is typed there, and it says so", tv.text == "" and not tv.keys_sent
          and "Couldn't reach" in says(d)[-1], (tv.keys_sent, says(d)))


run(test_every_route_whatever_the_tv_picks, test_fast_typing_from_a_known_key, test_backspace_in_order,
    test_after_a_pause_one_look_at_the_picture, test_first_time_reads_screen_and_remembers_keys, test_highlight_off_the_grid,
    test_unknown_character_is_skipped, test_not_on_search_page, test_real_text_box_gets_text,
    test_lit_key_is_strict, test_typing_waits_for_search_button, test_other_input_forgets_the_highlight,
    test_open_search_from_home_quick, test_open_search_elsewhere_presses_home, test_open_search_home_without_search_in_view,
    test_open_search_first_time_reads_screen, test_grid_dark_is_strict, test_helper_types_the_key_itself,
    test_no_highlight_needs_every_key)
