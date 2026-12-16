#!/usr/bin/env python3
"""mdview - render Markdown in the terminal.

Python 3 standard library only (no rich, no pygments, no pip).

Usage:
  mdview FILE.md [FILE2.md ...]
  cat README.md | mdview
  mdview -w 80 -P --color=always FILE.md > out.ansi

Supports: ATX/setext headings, paragraphs (wrapping, hard breaks),
bold/italic/strike, inline code, links, images, autolinks, fenced and
indented code blocks, block quotes (incl. GitHub [!NOTE] callouts),
nested bullet/ordered/task lists, tables (alignment, cell wrapping),
horizontal rules, YAML front matter, HTML comments, basic inline HTML.
"""
import argparse
import os
import re
import shutil
import signal
import subprocess
import sys
import unicodedata

ANSI_RE = re.compile(r'\x1b\[[0-9;]*m')
RESET = '\x1b[0m'

# ---------------------------------------------------------------- theme ---
T = {
    'h1': '1;95', 'h1rule': '95',
    'h2': '1;96', 'h2rule': '2;96',
    'h3': '1;93', 'h4': '1;92', 'h5': '1;97', 'h6': '1;2',
    'strong': '1', 'em': '3', 'strongem': '1;3', 'strike': '9',
    'code': '38;5;215',            # inline code
    'codeblock': '38;5;252',
    'gutter': '2', 'lang': '2;3',
    'link': '4;94', 'url': '2', 'img': '3;2',
    'quote_bar': '90', 'rule': '2',
    'bullet': '96', 'num': '96', 'todo': '93', 'done': '92',
    'border': '2', 'th': '1',
    'note': '1;94', 'tip': '1;92', 'important': '1;95',
    'warning': '1;93', 'caution': '1;91',
    'meta': '2',
}
BULLETS = ['•', '◦', '▪']


class Painter:
    def __init__(self, enabled, urls=True):
        self.enabled = enabled
        self.urls = urls

    def __call__(self, code, text):
        if not self.enabled or not text:
            return text
        start = '\x1b[%sm' % code
        # re-apply this style after any inner reset so nesting survives
        return start + text.replace(RESET, RESET + start) + RESET


# -------------------------------------------------------------- helpers ---
def vlen(s):
    """Visible width: ignores ANSI codes, counts wide (CJK) chars as 2."""
    n = 0
    for ch in ANSI_RE.sub('', s):
        if unicodedata.combining(ch):
            continue
        n += 2 if unicodedata.east_asian_width(ch) in ('W', 'F') else 1
    return n


def chop(word, n):
    """Split a word into pieces of visible width <= n, keeping ANSI intact."""
    parts, cur, cl = [], '', 0
    for tok in re.split(r'(\x1b\[[0-9;]*m)', word):
        if not tok:
            continue
        if tok.startswith('\x1b'):
            cur += tok
            continue
        for ch in tok:
            w = vlen(ch)
            if cl + w > n and cl > 0:
                parts.append(cur)
                cur, cl = '', 0
            cur += ch
            cl += w
    parts.append(cur)
    return parts


def _track(active, s):
    for m in ANSI_RE.finditer(s):
        if m.group() in (RESET, '\x1b[m'):
            active.clear()
        else:
            active.append(m.group())


def wrap(text, width, first='', rest=None):
    """ANSI-aware word wrap. '\n' in text = hard break.
    Styles spanning a line break are closed and re-opened on the next line."""
    rest = first if rest is None else rest
    lines, active = [], []
    prefix = first

    def emit(pfx, words):
        content = ' '.join(words)
        body = ''.join(active) + content
        _track(active, content)
        if active:
            body += RESET
        lines.append(pfx + body)

    for para in text.split('\n'):
        avail = max(width - vlen(prefix), 1)
        words = []
        for w in para.split(' '):
            if not w:
                continue
            if vlen(w) > max(width - vlen(rest), 1):
                words.extend(chop(w, max(width - vlen(rest), 1)))
            else:
                words.append(w)
        cur, cur_len = [], 0
        for w in words:
            wl = vlen(w)
            if cur and cur_len + 1 + wl > avail:
                emit(prefix, cur)
                prefix = rest
                avail = max(width - vlen(prefix), 1)
                cur, cur_len = [w], wl
            else:
                cur_len += wl + (1 if cur else 0)
                cur.append(w)
        emit(prefix, cur)
        prefix = rest
    return lines


# --------------------------------------------------------------- inline ---
def emph(text, p):
    text = re.sub(r'\*\*\*(?=\S)(.+?)(?<=\S)\*\*\*',
                  lambda m: p(T['strongem'], m.group(1)), text)
    text = re.sub(r'\*\*(?=\S)(.+?)(?<=\S)\*\*',
                  lambda m: p(T['strong'], m.group(1)), text)
    text = re.sub(r'(?<!\w)__(?=\S)(.+?)(?<=\S)__(?!\w)',
                  lambda m: p(T['strong'], m.group(1)), text)
    text = re.sub(r'(?<![\w*])\*(?=[^\s*])(.+?)(?<=[^\s*])\*(?![\w*])',
                  lambda m: p(T['em'], m.group(1)), text)
    text = re.sub(r'(?<![\w_])_(?=[^\s_])(.+?)(?<=[^\s_])_(?![\w_])',
                  lambda m: p(T['em'], m.group(1)), text)
    text = re.sub(r'~~(?=\S)(.+?)(?<=\S)~~',
                  lambda m: p(T['strike'], m.group(1)), text)
    return text


HTML_TAGS = frozenset('''
    a abbr b bdi bdo big center cite code del details dfn div em font i ins
    kbd mark p picture q s samp small source span strike strong sub summary
    sup tt u var video audio figure figcaption section article header footer
    nav main aside table thead tbody tfoot tr td th caption colgroup col ul ol
    li dl dt dd blockquote pre hr h1 h2 h3 h4 h5 h6
'''.split())

LINK_TAIL = r'\(\s*<?([^)\s>]*)>?(?:\s+["\'][^"\']*["\'])?\s*\)'


def inline(text, p):
    slots = []

    def keep(s):
        slots.append(s)
        return '\x00%d\x00' % (len(slots) - 1)

    # code spans (protected from everything else)
    text = re.sub(r'(`+)(.+?)\1',
                  lambda m: keep(p(T['code'], m.group(2).strip() or m.group(2))),
                  text)
    # backslash escapes
    text = re.sub(r'\\([\\`*_{}\[\]()#+\-.!|~<>])',
                  lambda m: keep(m.group(1)), text)
    # inline HTML
    text = re.sub(r'<!--.*?-->', '', text)
    text = re.sub(r'<br\s*/?>', '\n', text, flags=re.I)
    text = re.sub(r'<img\b[^>]*?alt=["\']([^"\']*)["\'][^>]*>',
                  lambda m: keep(p(T['img'], '[image: %s]' % (m.group(1) or 'image'))),
                  text, flags=re.I)
    text = re.sub(r'<img\b[^>]*>', lambda m: keep(p(T['img'], '[image]')),
                  text, flags=re.I)
    # autolinks
    text = re.sub(r'<((?:https?|ftp|mailto):[^>\s]+)>',
                  lambda m: keep(p(T['link'], m.group(1))), text)
    text = re.sub(r'</?([A-Za-z][A-Za-z0-9-]*)(?:\s[^<>]*)?/?>',
                  lambda m: '' if m.group(1).lower() in HTML_TAGS else m.group(0),
                  text)
    # images
    text = re.sub(r'!\[([^\]]*)\]' + LINK_TAIL,
                  lambda m: keep(p(T['img'], '[image: %s]' % (m.group(1) or 'image'))
                                 + (p(T['url'], ' <%s>' % m.group(2))
                                    if p.urls and m.group(2) else '')),
                  text)

    # links
    def link(m):
        label, url = m.group(1), m.group(2)
        s = p(T['link'], emph(label, p))
        if p.urls and url and url != label and not url.startswith('#'):
            s += p(T['url'], ' <%s>' % url)
        return keep(s)
    text = re.sub(r'\[([^\]]+)\]' + LINK_TAIL, link, text)

    text = emph(text, p)

    while '\x00' in text:
        new = re.sub(r'\x00(\d+)\x00', lambda m: slots[int(m.group(1))], text)
        if new == text:
            break
        text = new
    return text


# --------------------------------------------------------------- blocks ---
FENCE_RE = re.compile(r'^( {0,3})(`{3,}|~{3,})\s*([^`\s]*)')
HEAD_RE = re.compile(r'^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$')
HR_RE = re.compile(r'^ {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$')
LIST_RE = re.compile(r'^(\s*)([-*+]|\d{1,9}[.)])(?:[ \t]+(.*))?$')
QUOTE_RE = re.compile(r'^ {0,3}> ?(.*)$')
TABLE_SEP_RE = re.compile(r'^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$')
SETEXT1_RE = re.compile(r'^ {0,3}=+\s*$')
SETEXT2_RE = re.compile(r'^ {0,3}-+\s*$')
CALLOUT_RE = re.compile(r'^\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*(.*)$', re.I)


def is_list(line):
    return bool(LIST_RE.match(line)) and not HR_RE.match(line)


def is_block_start(line):
    return bool(FENCE_RE.match(line) or HEAD_RE.match(line) or HR_RE.match(line)
                or QUOTE_RE.match(line) or is_list(line)
                or line.lstrip().startswith('<!--'))


def heading(text, level, width, p):
    t = inline(text, p)
    lines = wrap(p(T['h%d' % level], t), width)
    if level == 1:
        lines.append(p(T['h1rule'], '═' * width))
    elif level == 2:
        lines.append(p(T['h2rule'], '─' * min(width, max(vlen(l) for l in lines))))
    return lines


def code_block(code, lang, width, p):
    out = [p(T['gutter'], '┌─') + (' ' + p(T['lang'], lang) if lang else '')]
    bar = p(T['gutter'], '│ ')
    for l in code:
        out.append(bar + p(T['codeblock'], l))
    out.append(p(T['gutter'], '└─'))
    return out


def split_row(line):
    s = line.strip()
    if s.startswith('|'):
        s = s[1:]
    if s.endswith('|') and not s.endswith('\\|'):
        s = s[:-1]
    return [c.strip().replace('\\|', '|') for c in re.split(r'(?<!\\)\|', s)]


def parse_aligns(line):
    out = []
    for c in split_row(line):
        c = c.strip()
        if c.startswith(':') and c.endswith(':'):
            out.append('c')
        elif c.endswith(':'):
            out.append('r')
        else:
            out.append('l')
    return out


def table(rows, aligns, width, p):
    ncol = max(len(r) for r in rows)
    rows = [r + [''] * (ncol - len(r)) for r in rows]
    aligns = (aligns + ['l'] * ncol)[:ncol]
    cells = [[inline(c, p) for c in r] for r in rows]
    cells[0] = [p(T['th'], c) for c in cells[0]]
    widths = [max(1, max(vlen(r[k]) for r in cells)) for k in range(ncol)]
    avail = width - (3 * ncol + 1)
    while sum(widths) > avail and max(widths) > 4:
        k = widths.index(max(widths))
        widths[k] -= 1

    def border(l, m, r):
        return p(T['border'], l + m.join('─' * (w + 2) for w in widths) + r)

    v = p(T['border'], '│')
    out = [border('┌', '┬', '┐')]
    for ri, row in enumerate(cells):
        wrapped = [wrap(c, widths[k]) for k, c in enumerate(row)]
        for li in range(max(len(w) for w in wrapped)):
            parts = []
            for k in range(ncol):
                txt = wrapped[k][li] if li < len(wrapped[k]) else ''
                pad = max(widths[k] - vlen(txt), 0)
                a = aligns[k]
                if a == 'r':
                    txt = ' ' * pad + txt
                elif a == 'c':
                    txt = ' ' * (pad // 2) + txt + ' ' * (pad - pad // 2)
                else:
                    txt = txt + ' ' * pad
                parts.append(' ' + txt + ' ')
            out.append(v + v.join(parts) + v)
        if ri == 0 and len(cells) > 1:
            out.append(border('├', '┼', '┤'))
    out.append(border('└', '┴', '┘'))
    return out


def collect_fence(lines, i, n, m):
    """lines[i] is the opening fence (match m). Returns (code, lang, next_i)."""
    ind, fence, lang = len(m.group(1)), m.group(2), m.group(3)
    close = re.compile(r'^\s*' + re.escape(fence[0]) + '{%d,}\\s*$' % len(fence))
    base = len(lines[i]) - len(lines[i].lstrip())
    ind = max(ind, base)
    i += 1
    code = []
    while i < n and not close.match(lines[i]):
        code.append(re.sub(r'^ {0,%d}' % ind, '', lines[i]))
        i += 1
    return code, lang, i + 1


def render_list(lines, i, n, width, p):
    items = []
    while i < n:
        l = lines[i]
        if is_list(l):
            m = LIST_RE.match(l)
            items.append({'kind': 'item', 'indent': len(m.group(1)),
                          'marker': m.group(2), 'text': (m.group(3) or '').strip()})
            i += 1
        elif not l.strip():
            j = i + 1
            while j < n and not lines[j].strip():
                j += 1
            if j < n and (is_list(lines[j]) or lines[j].startswith('  ')):
                i = j
                continue
            break
        elif l.startswith((' ', '\t')) and FENCE_RE.match(l.lstrip()):
            m = FENCE_RE.match(l.lstrip())
            code, lang, i = collect_fence(lines, i, n, m)
            items.append({'kind': 'code', 'code': code, 'lang': lang,
                          'indent': len(l) - len(l.lstrip())})
        elif items and (l.startswith((' ', '\t')) or not is_block_start(l)):
            # continuation line (indented or lazy)
            if items[-1]['kind'] == 'item':
                items[-1]['text'] += ' ' + l.strip()
            i += 1
        else:
            break

    out, stack, counters = [], [], {}
    last_level = 0
    last_kind = None
    for it in items:
        if it['kind'] == 'code':
            pad = '  ' * (last_level + 1)
            out += [pad + l for l in code_block(it['code'], it['lang'], width - len(pad), p)]
            continue
        ind = it['indent']
        while stack and stack[-1] > ind:
            counters.pop(len(stack) - 1, None)
            stack.pop()
        new_level = not stack or stack[-1] < ind
        if new_level:
            stack.append(ind)
        level = len(stack) - 1
        kind = 'ol' if it['marker'][0].isdigit() else 'ul'
        if level == 0 and last_kind and kind != last_kind:
            out.append('')
            counters.pop(0, None)
            new_level = True
        if level == 0:
            last_kind = kind
        for k in list(counters):
            if k > level:
                del counters[k]
        last_level = level
        indent = '  ' * level
        marker = it['marker']
        if marker[0].isdigit():
            num = int(marker[:-1])
            if level in counters and not new_level:
                num = counters[level] + 1
            counters[level] = num
            bullet = p(T['num'], '%d%s' % (num, marker[-1]))
        else:
            counters.pop(level, None)
            bullet = p(T['bullet'], BULLETS[level % len(BULLETS)])
        text = it['text']
        task = re.match(r'^\[([ xX])\]\s+(.*)$', text)
        if task:
            done = task.group(1).lower() == 'x'
            bullet = p(T['done'], '☑') if done else p(T['todo'], '☐')
            text = task.group(2)
            if done:
                text = '\x02' + text
        first = indent + bullet + ' '
        rest = indent + ' ' * (vlen(bullet) + 1)
        rendered = inline(text.lstrip('\x02'), p)
        if text.startswith('\x02'):
            rendered = p('2', rendered)
        out += wrap(rendered, width, first, rest)
    return out, i


MAX_DEPTH = 32


def render(lines, width, p, depth=0):
    out = []
    i, n = 0, len(lines)

    def block(b):
        out.extend(b)
        out.append('')

    # YAML front matter
    if n and lines[0].strip() == '---':
        for j in range(1, n):
            if lines[j].strip() in ('---', '...'):
                block([p(T['meta'], l) for l in lines[:j + 1]])
                i = j + 1
                break

    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue

        # HTML comment block
        if line.lstrip().startswith('<!--'):
            while i < n and '-->' not in lines[i]:
                i += 1
            i += 1
            continue

        m = FENCE_RE.match(line)
        if m:
            code, lang, i = collect_fence(lines, i, n, m)
            block(code_block(code, lang, width, p))
            continue

        m = HEAD_RE.match(line)
        if m:
            block(heading(m.group(2) or '', len(m.group(1)), width, p))
            i += 1
            continue

        if HR_RE.match(line):
            block([p(T['rule'], '─' * width)])
            i += 1
            continue

        if QUOTE_RE.match(line) and depth < MAX_DEPTH:
            q = []
            while i < n and lines[i].strip():
                mm = QUOTE_RE.match(lines[i])
                q.append(mm.group(1) if mm else lines[i])
                i += 1
            bar_style = T['quote_bar']
            head = []
            cm = CALLOUT_RE.match(q[0].strip()) if q else None
            if cm:
                kind = cm.group(1).lower()
                bar_style = T[kind]
                head = [p(T[kind], kind.capitalize())]
                q = ([cm.group(2)] if cm.group(2) else []) + q[1:]
            inner = render(q, max(width - 2, 1), p, depth + 1)
            while inner and inner[-1] == '':
                inner.pop()
            bar = p(bar_style, '▌')
            block([bar + ' ' + l if l else bar for l in head + inner])
            continue

        if ('|' in line and i + 1 < n and '|' in lines[i + 1]
                and TABLE_SEP_RE.match(lines[i + 1])):
            rows = [split_row(line)]
            aligns = parse_aligns(lines[i + 1])
            i += 2
            while i < n and lines[i].strip() and '|' in lines[i]:
                rows.append(split_row(lines[i]))
                i += 1
            block(table(rows, aligns, width, p))
            continue

        if is_list(line):
            lst, i = render_list(lines, i, n, width, p)
            block(lst)
            continue

        if line.startswith('    '):
            code = []
            while i < n and (lines[i].startswith('    ') or not lines[i].strip()):
                code.append(lines[i][4:])
                i += 1
            while code and not code[-1].strip():
                code.pop()
            block(code_block(code, '', width, p))
            continue

        # paragraph (+ setext headings)
        para = [line]
        i += 1
        level = 0
        while i < n and lines[i].strip():
            if SETEXT1_RE.match(lines[i]):
                level = 1
            elif SETEXT2_RE.match(lines[i]):
                level = 2
            if level:
                i += 1
                break
            if is_block_start(lines[i]):
                break
            para.append(lines[i])
            i += 1
        if level:
            block(heading(' '.join(l.strip() for l in para), level, width, p))
            continue
        text = ''
        for k, l in enumerate(para):
            hard = l.endswith('  ') or (l.rstrip().endswith('\\')
                                        and not l.rstrip().endswith('\\\\'))
            s = l.strip()
            if hard and s.endswith('\\'):
                s = s[:-1].rstrip()
            text += s
            if k < len(para) - 1:
                text += '\n' if hard else ' '
        block(wrap(inline(text, p), width))

    return out


def finalize(lines):
    out = []
    for l in lines:
        if l == '' and (not out or out[-1] == ''):
            continue
        out.append(l)
    while out and out[-1] == '':
        out.pop()
    return out


# ----------------------------------------------------------------- main ---
def width_arg(v):
    try:
        n = int(v)
    except ValueError:
        raise argparse.ArgumentTypeError('invalid int value: %r' % v)
    if n < 20:
        raise argparse.ArgumentTypeError('width must be at least 20')
    return n


def main():
    ap = argparse.ArgumentParser(
        prog='mdview',
        description='Render Markdown in the terminal (Python stdlib only).')
    ap.add_argument('files', nargs='*', help="Markdown files ('-' or none = stdin)")
    ap.add_argument('-w', '--width', type=width_arg,
                    help='wrap width (default: terminal width, max 120)')
    ap.add_argument('--color', choices=['auto', 'always', 'never'], default='auto')
    ap.add_argument('-P', '--no-pager', action='store_true',
                    help='never page through less')
    ap.add_argument('-u', '--no-urls', action='store_true',
                    help='hide link targets')
    args = ap.parse_args()

    try:
        sys.stdout.reconfigure(errors='replace')
    except AttributeError:
        pass

    tty = sys.stdout.isatty()
    color = args.color == 'always' or (
        args.color == 'auto' and tty and 'NO_COLOR' not in os.environ)
    p = Painter(color, urls=not args.no_urls)
    size = shutil.get_terminal_size((100, 24))
    width = args.width or max(min(size.columns - 1, 120), 20)

    files = args.files or ['-']
    result = []
    status = 0
    for f in files:
        try:
            if f == '-':
                text = sys.stdin.buffer.read().decode('utf-8', 'replace')
            else:
                with open(f, encoding='utf-8', errors='replace') as fh:
                    text = fh.read()
        except OSError as e:
            print('mdview: %s: %s' % (f, e.strerror or e), file=sys.stderr)
            status = 1
            continue
        if len(files) > 1:
            result += [p('7;1', ' %s ' % f), '']
        if text.startswith('\ufeff'):
            text = text[1:]
        lines = text.replace('\r\n', '\n').replace('\r', '\n')
        lines = lines.expandtabs(4).split('\n')
        result += render(lines, width, p) + ['']

    body = finalize(result)
    if not body:
        return status
    output = '\n'.join(body) + '\n'

    if (tty and not args.no_pager and output.count('\n') >= size.lines
            and shutil.which('less')):
        env = dict(os.environ)
        env.setdefault('LESSCHARSET', 'utf-8')
        old = signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            proc = subprocess.Popen(['less', '-R'], stdin=subprocess.PIPE, env=env)
            try:
                proc.communicate(output.encode('utf-8', 'replace'))
            except BrokenPipeError:
                proc.wait()
        except OSError:
            pass  # less vanished between which() and exec: fall back to stdout
        else:
            return status
        finally:
            signal.signal(signal.SIGINT, old)

    try:
        sys.stdout.write(output)
        sys.stdout.flush()
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    return status


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)

