# How it works inside

For people who want to change the library, or who are curious. How to set it up and test it is in [development.md](development.md).

- [The way of a picture](#the-way-of-a-picture)
- [What the code promises](#what-the-code-promises)
- [The folders](#the-folders)
- [Starting](#starting)
- [Bringing files in](#bringing-files-in)
- [Processing](#processing)
- [Books](#books)
- [Searching](#searching)
- [The server and the page](#the-server-and-the-page)
- [Copies on drives](#copies-on-drives)
- [The database](#the-database)
- [Where to begin](#where-to-begin): [a new kind of source](#a-new-kind-of-source), [a new file format](#a-new-file-format), [a new step](#a-new-step), [a new screen](#a-new-screen), [other tags](#other-tags)

Every module begins with a description of what it does and why it does it that way. This page shows how they fit together; the modules have the details.

## The way of a picture

```mermaid
flowchart LR
    A["dropped, chosen<br>or pasted files"] --> B["inbox"]
    B --> C["importer"]
    W["watched folders"] --> C
    C --> O[("originals<br>sources/")]
    C --> D[("database<br>data/library.db")]
    D --> Q["queue and steps"]
    O --> Q
    Q --> D
    Q --> T[("small previews<br>data/thumbs/")]
    D --> S["server on 127.0.0.1"]
    T --> S
    O --> S
    S --> P["page in the app's window"]
```

1. A file comes in through the **inbox** (files somebody adds by hand) or is found in a **watched folder**.
2. The **importer** copies it to `sources/`, reads the copy back and compares it, and writes what it knows about it into the database.
3. The **queue** runs the steps that are missing: preview, colours, the pages of a book, the vector for the search by meaning, and so on.
4. The **server** answers the page's questions out of the database, and sends previews and originals.

## What the code promises

Everything below is built around these rules. Please keep them.

- **Originals are never changed.** Files under `sources/` are only read after they arrived. They get the read-only mark, and nothing overwrites them. When a damaged original is replaced by a good one, the old file goes to `data/quarantine/`.
- **Every path is relative.** The database holds `sources` + `films/Harbour Lights (2019)/pier.jpg`, never `C:\...`. `vislib.paths` finds the library's folder from the place of its own code. That is why the folder can be moved, and why a copy runs on another PC. What belongs to this PC only (the watched folders, for example) is in `machine.toml`, which Git ignores.
- **Offline at run time.** Only `vislib.models` and `vislib.web` can download something in the running code, and only when somebody asks for it. The installer and the repair do it in `app/scripts` and `vislib.repair`. The model libraries are told to stay offline.
- **127.0.0.1 only.** The server refuses every other address.
- **What the user made comes first.** Tags, lists, favourites and review decisions are never written by the steps that run by themselves. If such a step no longer finds a picture, it hides it and does not delete it, so that nothing attached to it is lost.
- **One writer at a time, for a short moment.** SQLite allows one writer. Every write goes through `db.transaction` and is short, so the page never waits long.
- **Everything can be cut off at any time.** The PC goes off, the drive is pulled out, the window is closed: the next start goes on from there. Files are written under a temporary name and then renamed; steps can run twice.

## The folders

```text
Install Library.bat     the installer (app/scripts/install.ps1)
Start Library.bat       opens the library
Update Library.bat      looks for new files in the watched folders, without opening the app
Repair Library.bat      puts Python and the packages right, then runs the health checks
vl.cmd, vl.sh           the command line, for PowerShell and for Git Bash
library.toml            settings that belong to the library
machine.toml            settings of this PC: made by the app, not in Git
app/
  vislib/               the backend (Python)
    importers/          one module for each kind of source
    stages/             the processing steps
    migrations/         the database's tables, change by change
  web/src/              the page (React, TypeScript)
  web/dist/             the built page: in Git, because users have no Node.js
  scripts/              installer, repair, and the script that draws the sample pictures
  samples/              the sample pictures
  tests/                the tests
docs/                   these guides
```

These folders are made by the library, and Git ignores them:

```text
sources/                the originals: books/, films/, games/, folders/
data/
  library.db            the database
  thumbs/               small previews
  cache/                can be made again at any time
  inbox/                files that are being added
  quarantine/           damaged originals that were replaced
  userdata/             what the user made, as a readable file, and its backups
  logs/
models/                 the downloaded models
runtime/                Python, the packages, uv, llama.cpp; Node.js if you build the page
```

## Starting

`Start Library.bat` calls `vl.cmd serve --open`. Each part does one thing:

1. **`Start Library.bat`** starts the installer first when nothing is installed yet.
2. **`vl.cmd`** (or `vl.sh`) sets the environment, finds the library's own Python, and starts `vislib.cli`. If Python or the packages are missing, it calls **`app/scripts/repair-runtime.ps1`**, which gets Python and hands over to **`vislib/repair.py`** for the packages. New packages are put together beside the old ones and change places with them only when they work.
3. **`vislib/opening.py`** looks whether the library can be opened in this place: can the drive be written to, is there room, which port is free. What stands in the way is said in plain words.
4. **`vislib/server.py`** brings the database up to date, starts the server and notes its address in `data/server.json`.
5. **`vislib/launcher.py`** opens the window: Microsoft Edge without its bars, else the default browser.

Because all of this has to work on PCs where something is broken, these parts use as little as possible: `repair.py` needs only Python's standard library, and the scripts run in the old Windows PowerShell 5.1.

## Bringing files in

**`inbox.py`** receives what the user adds in the app. Every add is a folder in `data/inbox` until its files are in the library, so it goes on after a crash.

**`importer.py`** does the work for all kinds of files: is the file complete, is it here already, copy it, check the copy, write it down. It never overwrites, and it takes nothing away from the user's folders unless `machine.toml` says `mode = "move"`.

**An importer** (`importers/<kind>.py`) knows what one kind of source looks like. It finds the files in a folder, checks one of them, reads the names and data files, and says which items, tags and texts come out of it. `importers/base.py` describes this interface.

| Importer | For |
|---|---|
| `books.py` | PDF, EPUB, CBZ, CBR; Kindle books are kept, but their pages cannot be shown |
| `titles.py` | films, series and games: a folder for each title (`films.py` and `games.py` only name it) |
| `folders.py` | any other folder of pictures and videos |
| `mixed.py` | a watched folder that holds all of these |

How folder names and data files are read is described for users in [file-format.md](file-format.md).

## Processing

`jobs.py` holds the queue. A **step** (called *stage* in the code) does one thing for one item and has a version. The queue looks which items lack a step, or have it in an older version. So a better step runs again for everything as soon as its version goes up, while the old results stay in use until then.

Each step has two halves. `compute` runs in another process (or in the thread for the graphics card) and never touches the database. `save` writes the result, in one short transaction. A step that fails is tried again, then marked as failed; `vl errors` lists those, and `vl errors --retry` queues them again.

| Step | Module in `stages/` | What it makes |
|---|---|---|
| `pages` | `books.py` | the pages of a book, and the pictures that lie on a PDF page as pictures |
| `segment` | `segment.py` | the pictures on pages that are one large picture themselves, such as scans |
| `spreads` | `spreads.py` | two facing pages that show one picture |
| `captions`, `credits` | `captions.py` | the text beside the pictures, the artists' names in it, the sections of a book |
| `evolution` | `evolution.py` | groups of pictures that show one design as a sketch, a value study and a finished picture |
| `thumb`, `color`, `phash` | `media.py` | the preview, the main colours, a fingerprint for finding doubles |
| `dpi` | `quality.py` | how fine a printed picture is |
| `embed` | `embed.py` | the vector for the search by meaning; needs the search model |
| `autotag` | `autotag.py` | suggested tags, worked out of that vector |
| `describe` | `describe.py` | a written description. It takes hours, so it runs only when the user wants it, in the background |

*Sweeps* are small jobs in the database alone, such as the quality tiers. They run each time the queue is empty.

The app does not process anything in the server itself. It starts `vl import` and `vl ingest` as programs of their own (`child.py`). They keep the page quick, they can be stopped at any time, and Windows ends them when the app ends. Only one of them works on the queue at a time (`data/ingest.lock`).

## Books

A book is one file and many items: the book, its pages, its two-page spreads, and the pictures cut from them. Pages and cut pictures are never saved as originals. `pages.py` makes a page's image out of the book whenever it is needed, and a cut picture is stored as a frame on its page (left, top, width and height, from 0 to 1).

- `layout.py` looks at what a PDF page is made of. If the pictures lie on it one by one, their frames are known.
- `segment.py` finds the frames in the pixels, when the page is one large picture.
- `spreads.py` compares the edges of facing pages.
- `review.py` keeps the user's corrections. They belong to the contents of the book's file, so they survive a new run and a new import.

## Searching

- **Words**: all texts of an item (title, names, tags, captions, text on the page, descriptions) are in an FTS5 index of SQLite. Accents and capitals do not matter (`db.fold`).
- **Meaning**: the search model turns a picture or a sentence into a list of numbers, a vector. Pictures whose vector is close to that of the words fit them. `vectors.py` holds all vectors in memory and compares them one by one: no index, no approximation, and still fast enough (its description has the numbers).
- **Both together**: the two lists of results are merged by rank (`server.py`).
- **Colour**: the main colours of every picture are stored in Lab, a colour space in which distances fit what the eye sees.
- **Filters**: ticks inside one group mean "any of these", ticks in different groups mean "all of these together".

Without the search model everything else works, and the search goes by words.

## The server and the page

**`server.py`** is a FastAPI application. Its first lines list all routes. Some topics have a module of their own: `server_add.py` (adding files, watched folders), `server_library.py` (the library as a whole), `server_copy.py` (copies on drives) and `server_guide.py` (Getting started). All answers are JSON, and an error is always `{"ok": false, "error": "<a sentence for the user>"}`.

Requests from other websites are refused, and everything that changes something needs the header `X-Visual-Library: 1`.

**The page** is one React application without a router or a state library:

- `route.ts`: the address bar holds the state (page, search, filters, open picture), so Back, Forward and bookmarks work.
- `api.ts`: every question to the server, with its types.
- `App.tsx`: puts the page together, and has the keyboard.
- `components/`: one file for each part of the window.
- `labels.ts`: the names that the page shows for tags and groups.
- Files such as `uploads.ts`, `lists.ts` and `prefs.ts` hold what several parts share.

Functions without a window (`view.ts`, `facets.ts`, `adding.ts` ...) have no imports from React, so the tests can run them.

## Copies on drives

A copy is a complete library that runs from its drive on any Windows PC.

- `drives.py` knows the drives, `copyparts.py` what can go along, `drivecopy.py` makes the copy or brings it up to date, and `copytarget.py` writes to the drive. Everything is read back and compared.
- `thumbpack.py` packs the previews into a few files, because small files are slow on flash drives.
- `copyinfo.py` answers the question "is this a copy?" everywhere else (`data/copy.json`).
- `bringback.py` and `merge3.py` bring changes on the copy back. They compare three states, that of the last copy, the copy now and the library now, so that changes on both sides survive.
- `handcopy.py` recognises a folder that somebody copied by hand.

## The database

SQLite, in `data/library.db`. The tables are explained where they are made, in `app/vislib/migrations`. The main ones:

| Table | Holds |
|---|---|
| `source_files` | every original: its path below `sources/`, size, checksum, whether it is healthy |
| `works` | a film, a series, a game or a book |
| `credits` | who did what, for a work or for one picture |
| `items` | everything that can be shown: `image`, `video`, `book`, `book_page`, `spread`, `page_region` (a picture cut from a page) |
| `tags`, `item_tags` | tags in groups ("Genre: Drama"), and which item has them from where: `source` (files and folders), `auto` (a step) or `manual` (the user) |
| `tag_index` | the tags that count in the end; triggers keep it up to date. A tag that the user took away stays away |
| `texts`, `texts_fts` | all texts, and the index for the word search |
| `colors`, `embeddings` | the main colours, the vectors |
| `collections`, `collection_items`, `favorites` | lists and favourites |
| `review_overrides` | corrections on the review page |
| `jobs`, `stage_versions` | the queue, and which item has which step in which version |

What the user made is also written to `data/userdata/userdata.json` after every change, and packed into a backup once a day. Together with the originals, that file is enough to build a library again.

How to change a table: [Changing the database](development.md#changing-the-database).

## Where to begin

### A new kind of source

Ask first whether it is a new kind at all. Most of the time it is a **habit**: folders or file names that mean something the library does not understand yet. Those rules are in `importers/titles.py` and `importers/folders.py`, and the words that turn into tags are in `taxonomy.yaml`. Such a change is small, and `app/tests/test_titles.py` and `test_folders.py` show how to test it.

A kind of its own needs:

1. `importers/<kind>.py` with an object `IMPORTER`. Read `importers/base.py` first, then `importers/folders.py` as an example.
2. The name of the kind in `config.py` (`SOURCE_KINDS`) and in `taxonomy.yaml` (`sources`).
3. The places that name every kind: `server.py` (`SOURCE_NAMES`, `SHELVES`), `inbox.py`, `watchedit.py`, `copyparts.py`, `autotag.py`, and in the page `route.ts`, `App.tsx`, `AddPanel.tsx` and `WatchDialog.tsx`.
4. Tests with invented files, like those of `app/tests/samples.py`.

An importer reads files that are on the PC already. It never goes online.

### A new file format

- **Pictures**: `IMAGE_EXT` in `importers/base.py`. If Pillow can open it but a browser cannot show it, `viewable.py` turns it into something a browser knows.
- **Books**: `BOOK_EXT` in `importers/base.py`, the check in `importers/books.py`, and how a page becomes an image in `pages.py`.

### A new step

A module in `stages/` that registers itself, and its name in `stages/__init__.py`. A small one looks like this:

```python
STEP = jobs.register(jobs.Stage(
    name="example", version="v1", device="cpu",
    where="i.kind = 'image'",   # which items need it (SQL)
    compute=compute,            # a function at the top of the module: no database in here
    save=save,                  # writes the result, in one transaction
    after=("thumb",)))          # steps that have to be done before
```

- Raise the version when the results change. The step then runs again for every item.
- It must be possible to run it twice, and to cut it off.
- It writes its own results only, with the origin `auto`, and never touches what the user made.

`stages/media.py` is a good example. `vl ingest --stage example` runs one step alone.

### A new screen

1. Its address in `app/web/src/route.ts`, and its place in `App.tsx`.
2. The component in `app/web/src/components/`.
3. If it needs something new from the server: a route in the `server_*.py` module that fits, or a new one that `server.py` takes in with `app.include_router`, and the matching function in `api.ts`.
4. Tests for the route (`app/tests/test_server*.py` show how), and for the functions without a window in `test_web.py`.

### Other tags

- `app/vislib/taxonomy.yaml`: the groups of the filter list and their order, and how words in folder names and data files become tags.
- `app/vislib/autotag.yaml`: the suggested tags, with the phrases that describe each one to the search model. After a change, `vl autotag preview` shows what would be given.
