# mdview

Render Markdown in the terminal: headings, emphasis, lists, tables, code
blocks, quotes and GitHub callouts, with colour and word wrapping.

It is a single Python 3 file that uses only the standard library: no `pip`,
no virtualenv, no dependencies.

## Requirements

- Python 3.7 or newer (Ubuntu 24.04 ships 3.12, which is installed by default
  on Ubuntu Server)
- `less`, optional, for paging long output (also installed by default)
- A UTF-8 terminal, for the box-drawing characters and bullets

Tested on a stock Ubuntu 24.04 image with Python 3.12.3.

## Install

```sh
git clone <this-repo> mdview
cd mdview
chmod +x mdview.py

# for your user only
mkdir -p ~/.local/bin
cp mdview.py ~/.local/bin/mdview

# or system-wide
sudo install -m 755 mdview.py /usr/local/bin/mdview
```

On Ubuntu, `~/.local/bin` is added to `PATH` at login once it exists. If
`mdview` is not found, log out and back in, or run `exec $SHELL -l`.

You can also run it without installing: `python3 mdview.py FILE.md`.

## Usage

```sh
mdview README.md                    # render a file (paged through less if long)
mdview docs/*.md                    # several files, each with a header
cat CHANGELOG.md | mdview           # read from stdin
mdview - < notes.md                 # '-' also means stdin
mdview -w 80 -P --color=always FILE.md > out.ansi   # save the coloured output
```

| Option | Meaning |
|---|---|
| `-w N`, `--width N` | Wrap width (minimum 20). Default: terminal width, capped at 120 |
| `--color auto\|always\|never` | `auto` (default) colours only when writing to a terminal |
| `-P`, `--no-pager` | Never pipe output through `less` |
| `-u`, `--no-urls` | Hide link and image targets |
| `-h`, `--help` | Show help |

Setting the `NO_COLOR` environment variable disables colour in `auto` mode.

Output goes through `less -R` only when stdout is a terminal, the output is
taller than the screen, `less` is installed and `-P` is not given.

The exit status is `0` on success, `1` if any input file could not be read
(the others are still rendered) and `2` for invalid options.

## Supported Markdown

- ATX (`#`) and setext (`===` / `---`) headings
- Paragraphs with word wrapping and hard line breaks (two trailing spaces or `\`)
- `**bold**`, `*italic*`, `***both***`, `~~strike~~`, `` `inline code` ``
- Links, images, autolinks (`<https://…>`), backslash escapes
- Fenced (```` ``` ```` / `~~~`) and indented code blocks
- Block quotes, nested, plus GitHub callouts (`> [!NOTE]`, `[!TIP]`,
  `[!IMPORTANT]`, `[!WARNING]`, `[!CAUTION]`)
- Bullet, ordered and task lists (`- [x]`), nested
- Tables with column alignment and cell wrapping
- Horizontal rules, YAML front matter, HTML comments
- Basic inline HTML: `<br>` and `<img alt>` are rendered, and common tags
  like `<b>` and `<span>` are removed. Other text in angle brackets, such as
  `Vec<String>`, is kept as written.

Input is read as UTF-8. Invalid bytes are replaced, not treated as errors, and
CRLF line endings and a UTF-8 BOM are handled. Wide characters such as CJK
are measured correctly for wrapping and table layout.

## Limitations

This is a pragmatic renderer, not a full CommonMark implementation. Reference
links (`[text][ref]`), footnotes, definition lists, syntax highlighting and
HTML block elements are not supported. A `|` inside a table cell must be
escaped as `\|`, including inside code spans, as in GitHub Flavored Markdown.
