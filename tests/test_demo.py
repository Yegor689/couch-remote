"""The demo page (docs/demo.html) is made from the page as it is now, and can't connect to anything.

Run:  python3 tests/test_demo.py
"""
import os
import re
import subprocess
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
r = subprocess.run([sys.executable, os.path.join(ROOT, "dev", "demo"), "--check"], capture_output=True, text=True)
print(("PASS " if r.returncode == 0 else "FAIL ") + (r.stdout.strip() or r.stderr.strip()[-300:]))
with open(os.path.join(ROOT, "docs", "demo.html"), encoding="utf-8") as f:
    html = f.read()
closed = ("default-src 'none'" in html and "connect-src 'none'" in html
          and not re.search(r"""(src|srcset)=["'](?!data:)[^"'$]""", html) and "<link" not in html)
print(("PASS " if closed else "FAIL ") + "the demo loads nothing and may connect to nothing")
sys.exit(0 if r.returncode == 0 and closed else 1)
