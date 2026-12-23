# Script language parser: every command parses, and each mistake gets a clear message.
import sys, importlib.util
spec = importlib.util.spec_from_file_location("fr", __import__("os").path.join(__import__("os").path.dirname(__import__("os").path.abspath(__file__)), "..", "firetv_remote.py"))
fr = importlib.util.module_from_spec(spec); spec.loader.exec_module(fr)
P, E = fr.parse_script, fr.ScriptError
ok = '''# test
home; down 3; right x2; ok
hold ok 1.5s
type "hello; world"
open youtube
click "Sign in"
click 960 540; tap 100 200
swipe 960 800 960 300 0.5
wait 2; wait 300ms
wait for "Search" 20s
wait gone "Loading"
if "Skip intro"
  click "Skip intro"
else
  say "no intro"
end
if not "Home"; home; end
if focused "About"; ok; end
if not highlighted "Sleep"; ok; end
enter; press enter 2
click "Sign in" 15s; click "Sign in" 15; click Sign in; highlight "About"; highlight "About" 2s
wait until "Search"; wait until not "Loading" 20s; wait for focused "About"; wait until keyboard 5s
wait until screen "Settings"; if keyboard; enter; end; if not screen "Home"; home; end
repeat until focused "About"
  down
end
if "keyboard"; stop "found the word"; end
stop
repeat 3
  right
end
look; screenshot test shot; sound mac; input hdmi 2; input; close; search; help
press vol+ 2
'''
t = P(ok); print(len(t), 'top-level nodes')
for n in t: print('  ', n if n[0] == 'do' else (n[0], n[1], '...'))
fails = 0
for bad in ['dance', 'down 0', 'repeat 3; right', 'end', 'wait for', 'click', 'type "abc', 'sound loud',
            'wait 2 3', 'input hdmi x', 'tap 5', 'if "a" "b"; end', 'wait banana',
            'if focused; end', 'if focused "a" "b"; end', 'hold ok 11s', 'see', 'if see "a"; end',
            'repeat until; end', 'repeat until "a"', 'wait until', 'wait until "a" 2 3', 'wait gone keyboard',
            'click ""', 'if screen; end', 'center', 'playpause', 'highlight']:
    try:
        P(bad); print('NO ERROR for', bad); fails += 1
    except E as e:
        print(f'{bad!r:22} -> {e}')
# conditions: (negate, kind, text, focused)
tree = P('if focused "About"; ok; end; if not "Home"; home; end; if keyboard; end; if not screen "Settings"; end')
want = [(False, "text", "About", True), (True, "text", "Home", False), (False, "keyboard", "", False),
        (True, "screen", "Settings", False)]
for node, w in zip(tree, want):
    if node[0] != "if" or node[2] != w:
        print("FAIL condition", node[:3], "wanted", w); fails += 1
# quoted words are text, not keywords
if P('if "keyboard"; end')[0][2] != (False, "text", "keyboard", False):
    print("FAIL quoted keyword"); fails += 1
if P('if "not"; end')[0][2] != (False, "text", "not", False):
    print("FAIL quoted not"); fails += 1
# click waits: default 5s; a time needs a unit unless the text was quoted
for src, w in [('click "Sign in"', ("Sign in", 5.0)), ('click "Sign in" 15', ("Sign in", 15.0)),
               ('click Option 2', ("Option 2", 5.0)), ('click Sign in 2s', ("Sign in", 2.0)),
               ('click "12" "5"', ("12 5", 5.0))]:
    if P(src)[0][3] != w:
        print("FAIL", src, P(src)[0][3]); fails += 1
if P('click 12 5')[0][2] != "clickxy":
    print("FAIL click X Y"); fails += 1
# wait gone = wait until not; wait for = wait until
if P('wait gone "Loading"')[0][3] != ((True, "text", "Loading", False), 10.0):
    print("FAIL wait gone", P('wait gone "Loading"')[0]); fails += 1
if P('wait for "X" 3')[0][3] != P('wait until "X" 3')[0][3]:
    print("FAIL wait for = wait until"); fails += 1
n = P('repeat until focused "About"; down; end')[0]
if n[0] != "until" or n[2] != (False, "text", "About", True) or len(n[3]) != 1:
    print("FAIL repeat until", n); fails += 1
# matching: whole text, then starts with, then a later word that starts with it
R = fr.script_rank
for q, txt, w in [("on", "on", 0), ("on", "online", 1), ("on", "turn on", 2), ("on", "controllers", None),
                  ("sound", "display & sounds", 2), ("+", "vol+", None), ("about", "(about)", 2)]:
    if R(q, txt) != w:
        print("FAIL rank", q, txt, R(q, txt), "wanted", w); fails += 1
print("ALL PASS" if not fails else f"{fails} FAILED")
sys.exit(1 if fails else 0)
