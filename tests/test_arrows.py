"""Clicking on Fire TV's own screens when the helper can't do it: with the arrows, reading the screen with Android's tool (no TV needed)."""
import asyncio
import types

from common import check, fr, make_device, run


class ArrowTV:
    """Fire TV with only arrows and OK: the highlight moves the way Android moves it, and lists scroll.

    rows: each a list of names. Three rows are on screen at a time; every item is 200 x 80."""
    def __init__(self, rows, at=(0, 0), hides=0, unseen=0, middle=False, stuck=False):
        self.rows, self.at, self.top, self.hides = rows, list(at), 0, hides   # hides: reads without a highlight after a move
        self.opened, self.pressed, self.unseen, self.stuck, self.middle = [], [], unseen, stuck, middle

    def place(self, r, c):
        return (40 + 220 * c, 60 + 120 * (r - self.top))

    def nodes(self):
        out = []
        for r in range(self.top, min(self.top + 3, len(self.rows))):
            for c, name in enumerate(self.rows[r]):
                x, y = self.place(r, c)
                out.append(fr.Node((x, y, x + 200, y + 80), name, "item", [r, c] == self.at and not self.unseen))
        self.unseen = max(0, self.unseen - 1)
        return out

    def press(self, code, repeat=0):
        self.pressed.append(code)
        r, c = self.at
        if code == fr.KC_CENTER:
            self.opened.append(self.rows[r][c])
            return
        if self.stuck:
            return
        dr, dc = {fr.KC_UP: (-1, 0), fr.KC_DOWN: (1, 0), fr.KC_LEFT: (0, -1), fr.KC_RIGHT: (0, 1)}[code]
        r = max(0, min(len(self.rows) - 1, r + dr))
        self.at = [r, max(0, min(len(self.rows[r]) - 1, c + dc))]
        self.top = max(0, r - 1) if self.middle else max(0, min(self.top, r), r - 2)   # (middle: the list moves under the highlight)
        self.unseen = self.hides


async def arrow_tests():
    """The way to an item is worked out and walked with the arrows, then OK."""
    def device(tv, helper=None):
        d = make_device(fr.LAUNCHER_PKG)
        d.key, d.said = tv.press, []
        d.say = d.said.append
        d.reader = helper or types.SimpleNamespace(available=False)

        async def dump_ui():
            return fr.LAUNCHER_PKG, tv.nodes()
        d.dump_ui = dump_ui
        if tv.stuck:
            settle = d.settle_focus
            d.settle_focus = lambda moved_from=None, timeout=0: settle(moved_from, 0.05)
        return d

    async def click(tv, name, press=True, helper=None):
        d = device(tv, helper)
        r, c = next((r, row.index(name)) for r, row in enumerate(tv.rows) if name in row)
        x, y = tv.place(r, c)
        await d.dpad_click(x + 50, y + 30, press)
        return tv, d.said

    def helper(**answer):
        async def ask(x, y, w, press=True):
            if not answer:
                raise RuntimeError("helper trouble")
            return answer
        return types.SimpleNamespace(available=True, click=ask)
    grid = [["A1", "A2", "A3", "A4"], ["B1", "B2", "B3"], ["C1", "C2", "C3", "C4"]]
    items = [[f"Row {i}"] for i in range(8)]
    far, back, here, only, blinks, unlit, scrolls, stuck, opens, moves, fails, finds, refused = await asyncio.gather(
        click(ArrowTV(grid), "C3"), click(ArrowTV(grid, (2, 3)), "A1"), click(ArrowTV(grid, (1, 1)), "B2"),
        click(ArrowTV(grid), "B2", press=False), click(ArrowTV(grid, hides=3), "B3"), click(ArrowTV(grid, unseen=99), "B2"),
        click(ArrowTV(items, middle=True), "Row 2"), click(ArrowTV(grid, stuck=True), "B2"),
        click(ArrowTV(grid), "B2", helper=helper(found=1, label="B2", click=1)),
        click(ArrowTV(grid), "B2", helper=helper(found=1, label="B2", focus=1, click=0)),
        click(ArrowTV(grid), "B2", helper=helper()), click(ArrowTV(grid), "B2", helper=helper(found=0)),
        click(ArrowTV(grid), "B2", helper=helper(found=1, focus=0, click=0)))
    check("the right item opens, once", [t.opened for t, _ in (far, back, here)] == [["C3"], ["A1"], ["B2"]], [t.opened for t, _ in (far, back, here)])
    check("...by a short way", [len(t.pressed) for t, _ in (far, back, here)] == [5, 6, 1], [t.pressed for t, _ in (far, back, here)])
    check("only moving the highlight: no OK", only[0].at == [1, 1] and not only[0].opened and only[1][-1] == "Highlighted B2", (only[0].pressed, only[1]))
    check("a highlight that disappears while it moves", blinks[0].opened == ["B3"], blinks[0].pressed)
    check("no highlight to be seen until a key is pressed", unlit[0].opened == ["B2"], (unlit[0].opened, unlit[0].pressed))
    check("a list that scrolls on the way: the item is followed, not the place it was in", scrolls[0].opened == ["Row 2"], (scrolls[0].opened, scrolls[0].pressed))
    check("a highlight that won't move: gives up, says so, never presses OK", not stuck[0].opened and "use the arrows" in stuck[1][-1]
          and len(stuck[0].pressed) < 30, (stuck[0].pressed, stuck[1]))
    # With the helper: it moves the highlight itself, and the arrows are only the way out
    check("the helper opened it: no key at all", not opens[0].pressed and opens[1] == ["Opening B2"], (opens[0].pressed, opens[1]))
    check("the helper moved the highlight: only OK", moves[0].pressed == [fr.KC_CENTER], moves[0].pressed)
    for what, (tv, _) in (("fails", fails), ("finds nothing", finds), ("is refused", refused)):
        check(f"the helper {what}: the arrows", tv.opened == ["B2"] and len(tv.pressed) == 3, tv.pressed)
    d = device(ArrowTV(grid))
    await d.dpad_click(900, 500)
    check("a click on nothing presses nothing", d.said == ["Nothing selectable there"], d.said)
    n = [fr.Node((0, 0, 100, 100), "a", "x", True), fr.Node((0, 0, 100, 100), "b", "x", False)]
    check("two items in one place: no way there, and no endless search", fr.plan_keys(n, n[0], n[1]) is None)


async def dump_tests():
    """Reading the screen with Android's own tool (uiautomator) when the helper can't."""
    xml = ("UI hierchary dumped to: /sdcard/x.xml\n<?xml version='1.0'?><hierarchy rotation=\"0\">"
           '<node package="com.amazon.tv.launcher" class="Frame" text="" focusable="false" focused="false" bounds="[0,0][1920,1080]">'
           '<node class="Btn" text="Network" content-desc="n" focusable="true" focused="true" bounds="[100,200][300,280]"/>'
           '<node class="Btn" text="" content-desc="Display &amp; Sounds" focusable="true" focused="false" bounds="[400,200][600,280]"/>'
           '<node class="Btn" text="" resource-id="id/x" focusable="true" focused="false" bounds="[-20,300][60,380]"/>'
           '<node class="Btn" text="Gone" focusable="true" focused="false" bounds="[5,5][5,5]"/>'
           '<node class="Btn" text="No place" focusable="true" focused="false"/></node></hierarchy>\n')
    pkg, nodes, width = fr.parse_ui(xml)
    check("its items: name or description, place, highlight; not those without a size",
          (pkg, width, [(n.label, n.r, n.focused) for n in nodes]) == ("com.amazon.tv.launcher", 1920, [
              ("Network", (100, 200, 300, 280), True), ("Display & Sounds", (400, 200, 600, 280), False), ("id/x", (-20, 300, 60, 380), False)]),
          [(n.label, n.r) for n in nodes])
    check("no dump: nothing", fr.parse_ui("ERROR: could not get idle state.") == (None, [], 0))
    d = make_device(fr.LAUNCHER_PKG)

    async def shell(cmd, timeout=0):
        return 0, xml
    d.adb.shell = shell
    d.reader = types.SimpleNamespace(available=False)
    _, nodes = await d.dump_ui()
    check("places are in the picture's size (960 here, 1920 on the TV)", nodes[0].r == (50, 100, 150, 140), nodes[0].r)


run(arrow_tests, dump_tests)
