#!/usr/bin/env python3
# Run OpenSolo's artoo/tools/assetgen.py (Python 2) under Python 3 and a current Pillow.
# The tool is read and patched in memory, then run; nothing in the source tree changes:
#   - print statements, ConfigParser / cStringIO imports, map() -> list
#   - font.getsize() (removed in Pillow 10) -> the right / bottom of getbbox(), which is
#     what getsize returned
#   - the pkg_resources Pillow version check is skipped
# Usage (from the artoo dir): python3 assetgen3.py tools/assetgen.py resources/assets.cfg src
import re
import sys

tool = sys.argv[1]
src = open(tool).read()
src = src.replace("import sys, datetime, os, ConfigParser", "import sys, datetime, os, configparser as ConfigParser")
src = src.replace("from cStringIO import StringIO", "from io import StringIO")
src = src.replace("glyphs = map(chr, range(ord(start_ch), ord(end_ch)+1))",
                  "glyphs = list(map(chr, range(ord(start_ch), ord(end_ch)+1)))")
src = src.replace("w, h = font.getsize(g)", "_b = font.getbbox(g); w, h = _b[2], _b[3]")
src = src.replace("config = ConfigParser.ConfigParser()", "config = ConfigParser.RawConfigParser()")
src = re.sub(r"^checkPilVersion\(\)\s*$", "", src, flags=re.M)
src = re.sub(r'print "(.*)" % \((.*)\)$', r'print("\1" % (\2))', src, flags=re.M)
src = re.sub(r'print "(.*)"$', r'print("\1")', src, flags=re.M)
sys.argv = [tool] + sys.argv[2:]
exec(compile(src, tool, "exec"), {"__name__": "__main__"})
