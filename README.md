# onegrab

Download complete OneNote notebooks from SharePoint or OneDrive for Business and keep them as
browsable HTML, Markdown and a full-text search index. Local web UI and CLI.

![Library and notebook browser](docs/img/browse.png)

onegrab signs in with a real browser window (so school and work single sign-on, MFA and
conditional access work), then reads the notebook's `.one` section files straight from
SharePoint. It does not use the Microsoft Graph API, so it needs no app registration and no
admin consent. Only files that are new or changed are downloaded on later runs.

## What you get

By default notebooks are stored under `~/.local/share/onegrab/notebooks` (`$XDG_DATA_HOME/onegrab/notebooks` when set; override with `--out` or `$ONEGRAB_OUT`):

```
<out>/<notebook>/raw/        the original .one files (section groups become folders)
<out>/<notebook>/html/       every page as HTML, with its images and attachments
<out>/<notebook>/md/         every page as Markdown (text of .docx attachments included)
<out>/<notebook>/manifest.json   notebook, sections, pages
<out>/<notebook>/search.db   SQLite full-text index
```

## Install

You need Python 3.11+, [uv](https://docs.astral.sh/uv/) and a Rust toolchain
([rustup](https://rustup.rs)), because the `.one` parsing is done by the Rust tool
[one2html](https://github.com/msiemens/one2html), which onegrab builds for you:

```sh
uv tool install git+https://github.com/omeg4-dev/onegrab
onegrab install-browser     # once, downloads Chromium for the sign-in window
onegrab install-converter   # once, builds one2html (about a minute)
onegrab doctor              # checks all of the above
```

`install-converter` builds one2html 2.0.1 with one check relaxed: stock one2html stops a whole
section when a single ink stroke has no pen size ("Malformed OneNote file data: ink stroke
properties has no width"). Without that, real notebooks come out incomplete. The patch is a
two-line change, see `src/onegrab/converter_build.py`. A stock `one2html` on your `PATH` also
works, and `onegrab doctor` tells you when it is not the fixed build.

## Use it

Web UI:

```sh
onegrab serve            # opens http://127.0.0.1:8765
```

Add notebooks, paste a link, sign in when asked, tick the notebooks, watch them download, then
browse and search them.

CLI:

```sh
onegrab login    https://contoso.sharepoint.com/sites/Class-2026
onegrab discover https://contoso.sharepoint.com/sites/Class-2026
onegrab sync     https://contoso.sharepoint.com/sites/Class-2026
onegrab search   "quadratic"
```

The link can be a whole site (finds every notebook on it) or a notebook folder. `--recycle-bin`
includes deleted pages, `--check` shows what would be downloaded without writing files,
`--notebook NAME` picks one, and `--out DIR` chooses a different library folder.

Try the UI without an account: `./scripts/fetch_samples.sh && onegrab serve --demo tests/samples`.

## Write in your handwriting

onegrab can learn your handwriting from pen ink and write new text into a OneNote page as real
ink strokes, as if you had written it with the pen.

```sh
onegrab handwriting template                       # shows ten short sentences
# write them with the pen on a page called Handschrift-Vorlage, then:
onegrab sync https://contoso-my.sharepoint.com/personal/you/Documents/Notebook
onegrab handwriting learn Handschrift-Vorlage
onegrab handwriting write "Hallo Welt" --preview hallo.svg            # look first
onegrab handwriting write --file text.txt --url "<link to a OneNote page>"
```

The template is ten short sentences with every letter, capital, umlaut and digit. Write them in
your normal handwriting, joined-up writing included, one sentence per line. `learn` cuts them into
letters, syllables and words and saves them to `~/.local/share/onegrab/handwriting.json`. Write
the block two or three times to get variants; `learn Handschrift-Vorlage --notes FILE` adds notes
you already wrote (see below).
`write` opens the page in OneNote for the web with your saved sign-in, picks the pen on the Draw
tab and draws every stroke with pen events, starting under the page title. `--size` sets the
x-height in px, `--width` the line width, `--color black|blue|green|red` the pen, `--x`/`--y` the
start, `--show` shows the browser.

OneNote saves ink in the background, and closing the browser too early loses strokes without an
error. So `write` draws in chunks of `--chunk` strokes (500) and after each chunk loads the page
in a second, clean browser and counts the strokes it saved. A chunk that did not arrive is drawn
again from that count. If nothing more arrives, it stops and prints how to resume: the same text
with the printed `--seed` and `--start N`.

The page link is the browser address of the page in OneNote for the web (it contains
`wd=target(...)`). OneNote's REST API cannot create ink, which is why this drives the web editor.

### Learn from notes you already wrote

No template yet? onegrab can learn from ordinary handwritten notes, joined-up writing included,
if you tell it what each line says:

```sh
onegrab handwriting lines "Chapter notes" --sheet lines.html --color "0, 140, 58"
# open lines.html, then write transcript.txt:
#   # page: Chapter notes
#   # color: 0, 140, 58
#   L13: · first point (p. 13)
#   L14: · second point
onegrab handwriting learn --notes transcript.txt
```

`--color` keeps only ink of one colour, so a teacher's red corrections stay out. Copy each line
letter for letter, write `#` for a drawn arrow or a crossing-out, and leave out lines you cannot
read. A transcript can list several pages, each with its own `# page:` header (a title or the
page's HTML file).

onegrab cuts every line into letters where joined-up letters meet, checks each cut against how
wide and tall that letter usually is in your hand, and drops cuts that do not fit. Whole words and
syllables are kept too, so `write` uses as much of your real joined writing as it can and only
falls back to single letters for the rest. Two pages of notes give a usable result; every further
page makes it better.

Limits: characters that were never seen (for example `€`, or `x` if your notes have none) stop
the run before anything is written; `learn` lists them. Capitals that were never seen are written
as small letters. A missing `j` or `y` is built from your `i` or `u` plus the tail of your `g`,
and `[ ]` from the height of your `(`. Writing takes roughly 10 ms per pen event, so a full page needs a few
minutes.

## Type text into a page

```sh
onegrab text check --url "<page link>"                     # list the text blocks, read only
onegrab text paste --url "<page link>" --html answer.html  # new block under everything else
onegrab text replace --url "<page link>" --block "Task 1" --html answer.html
onegrab text delete --url "<page link>" --block "Task 1"
```

`--block` is the text the block begins with; it must match exactly one block. The HTML file
is pasted through the clipboard, so tables, bold and `<mark>` (yellow) survive; CSS classes do
not. Every change is confirmed in a second, clean browser before the editor closes. A delete
that removes more than the block (Ctrl+A can reach the whole page, ink included) is undone with
Ctrl+Z and reported. `check` opens the page in view mode, because merely opening a page in edit
mode already changes the file.

## Desktop app

Run onegrab in its own window without keeping a terminal open:

```sh
onegrab install-desktop   # adds a launcher entry and icon under ~/.local/share
onegrab app               # opens onegrab in a dedicated Chromium window
```

`onegrab app` starts the local server on a loopback port, opens the UI in a standalone Chromium
app window, and stops the server when the window closes. If a Chromium-family browser is not found
automatically, set `$ONEGRAB_BROWSER` to the browser binary name or path (or run
`onegrab install-browser` to use Playwright's Chromium). Use `onegrab install-desktop --uninstall`
to remove the launcher entry and icon.

## How it works

1. A persistent Chromium profile (`~/.local/share/onegrab/profile`) holds your sign-in. Nothing
   leaves your machine.
2. The SharePoint REST API lists document libraries and folders. A notebook is the outermost
   folder that contains a `.onetoc2` file.
3. Each `.one` file is downloaded when its size or modification time changed.
4. `one2html` converts each section. Sections it cannot parse are listed as failed and kept in
   `raw/`; the rest carry on. In my tests 60 of 60 real sections converted with the fixed build;
   stock 1.3.1 failed on 4 of them.

## Limits

- Tested on SharePoint-hosted class notebooks of one tenant. Personal OneDrive and other tenants use
  the same endpoints but are untested.
- Handwriting is exported as SVG strokes by the fixed one2html build, but there is no handwriting
  recognition: ink is not searchable.
- If a section still fails to convert, it is listed as failed (with the converter's error), the
  original `.one` stays in `raw/`, and the other sections carry on.
- The web UI has no login of its own and listens on `127.0.0.1` only. It rejects foreign `Host`
  headers. Do not expose it to a network.

## Theming

Create `~/.config/onegrab/user.css` (or `$XDG_CONFIG_HOME/onegrab/user.css`) to override any of the
`:root` CSS variables: `--bg`, `--sheet`, `--ink`, `--muted`, `--line`, `--primary`,
`--primary-hover`, `--on-primary`, `--mark`, `--ok`, `--error`.

## Development

```sh
uv sync
./scripts/fetch_samples.sh   # public sample notebook for the tests
uv run pytest
uv run ruff check src tests scripts
uv run python scripts/uicheck.py flow   # browser click-through of the whole UI
```

MIT licensed. Sample test data comes from [msiemens/onenote.rs](https://github.com/msiemens/onenote.rs) (MPL-2.0) and is downloaded, not committed.
