#!/usr/bin/env python
# merge_conf.py TEMPLATE [OLD]   (Python 2.7)
# Prints TEMPLATE (openipc.conf of this version, with its comments) with the values OLD
# has. Settings only OLD knows are added at the end. Values with spaces get quotes, also
# where OLD had lost them.
import re
import sys

LINE = re.compile(r'^([A-Z_][A-Z0-9_]*)=("[^"]*"|\'[^\']*\'|[^#]*?)(\s*(?:#.*)?)$')


def parse(path):
    out = []
    for line in open(path).read().replace("\r", "").split("\n"):
        m = LINE.match(line)
        if m:
            v = m.group(2).strip()
            if v[:1] in ("'", '"') and v[-1:] == v[0] and len(v) > 1:
                v = v[1:-1]
            out.append((m.group(1), v, m.group(3), line))
        else:
            out.append((None, None, None, line))
    return out


def quote(v):
    if re.search(r'["$`\\]', v):
        sys.exit("unsafe value in the settings: %r" % v)
    return v if re.match(r'^[A-Za-z0-9_./:,+=-]+$', v) else '"%s"' % v


def main():
    old = {}
    order = []
    if len(sys.argv) > 2:
        for k, v, c, line in parse(sys.argv[2]):
            if k:
                if k not in old:
                    order.append(k)
                old[k] = v
    have = set()
    lines = []
    for k, v, c, line in parse(sys.argv[1]):
        have.add(k)
        if k in old and old[k] != v:
            line = "%s=%s%s" % (k, quote(old[k]), c)
        lines.append(line)
    extra = [k for k in order if k not in have]
    text = "\n".join(lines).rstrip("\n") + "\n"
    if extra:
        text += "\n# Kept from the earlier settings\n" + "".join("%s=%s\n" % (k, quote(old[k])) for k in extra)
    sys.stdout.write(text)


if __name__ == "__main__":
    main()
