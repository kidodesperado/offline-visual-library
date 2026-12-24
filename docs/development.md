# Development

How to set the project up on your PC, change it, test it, and how a release is made. How the parts work together is in [architecture.md](architecture.md); what is welcome, and the rules, are in [CONTRIBUTING.md](../CONTRIBUTING.md).

- [Setting up](#setting-up)
- [The command line](#the-command-line)
- [Changing the backend](#changing-the-backend)
- [Changing the page](#changing-the-page)
- [Tests](#tests)
- [Style](#style)
- [Changing the database](#changing-the-database)
- [Changing the packages](#changing-the-packages)
- [Making a release](#making-a-release)

## Setting up

You need 64-bit Windows 10 or 11 and Git. While it installs, the project takes about 2 GB of room, or 7 GB with PyTorch for an NVIDIA card, and the installer leaves another 10 GB free on Windows' own drive. You do not need Python or Node.js: the project brings its own, inside its folder.

```powershell
git clone <the address of your fork> ovl-dev
cd ovl-dev
& '.\Install Library.bat' -NoShortcut -NoStart
```

This is the same installer that everybody uses. Its options:

| Option | What it does |
|---|---|
| `-Yes` | asks nothing |
| `-Gpu cpu` | takes PyTorch for the processor, a download of about 380 MB in all. Enough for nearly all work on the code |
| `-Gpu cuda` | takes PyTorch for NVIDIA cards, about 2.2 GB in all. Without `-Gpu`, the installer chooses by your card |
| `-NoShortcut` | makes no icon on the desktop |
| `-NoStart` | does not open the library afterwards |
| `-Offline` | downloads nothing; it uses only what is in the folder already |

**The folder you cloned is a library of its own.** Its pictures, its database and its settings are in there too, in folders that Git ignores. Keep your real library in another folder, and never develop in it.

Choose a short path without `;` in it: the installer refuses paths of more than 126 characters.

To have something to look at:

```powershell
.\vl.cmd samples
```

This adds the sample pictures and processes them.

After a `git pull` that changed `app/uv.lock`, run `Install Library.bat` again. (`Start Library.bat` notices it by itself.)

## The command line

Everything runs through `vl`, in PowerShell as `.\vl.cmd`, in Git Bash as `./vl.sh`. It sets the environment, so that Python, its packages, the models and all caches stay inside the folder. Do not call Python, uv or npm directly: they would use what is installed on your PC, and write there.

| Command | What it is for |
|---|---|
| `vl serve` | starts the library's server and prints its address. `--port 8800` takes another port, `--open` opens the window |
| `vl stop` | stops it |
| `vl test` | runs the tests, see [below](#tests) |
| `vl smoke` | starts a server on a free port, asks it for a few things, and stops it. Takes some seconds, changes nothing |
| `vl doctor` | looks whether the library is healthy; `--quick` leaves out the slow parts, `--fix` repairs what is safe to repair |
| `vl web build` | builds the page |
| `vl web dev` | shows the page while you change it |
| `vl screenshot /guide` | takes a picture of a page of the running library with Microsoft Edge, into `data/cache/screens` |
| `vl python ...` | the library's own Python, for example `vl python -c "import vislib; print(vislib.__version__)"` |
| `vl uv ...` | the library's own uv |

Most commands print JSON with `--json`. All of them are described in [cli.md](cli.md).

## Changing the backend

The backend is in `app/vislib`, the command line in `app/vislib/cli.py`. There is nothing to build: change a file, then start `vl serve` again. It does not reload by itself.

Import and processing run as programs of their own (`vl import`, `vl ingest`), which the server starts. So they always use the newest code, even when the server is an old one.

The logs are in `data/logs`: `vl.log` for the library, `launcher.log` for the start files, `install.log` for the installation.

## Changing the page

The page is in `app/web/src`: React and TypeScript, without any other library at run time. In one window:

```powershell
.\vl.cmd serve
```

and in a second one:

```powershell
.\vl.cmd web dev
```

Open the address it prints (`http://127.0.0.1:5173/`). Changes show at once. The dev server passes all questions on to the library on the port in `library.toml` (8787), so the library has to run on that one.

The first time, `vl web` downloads Node.js and the build tools into the folder.

**The built page is part of the repository**, in `app/web/dist`, because the people who use the library have no Node.js. So when you change something in `app/web/src`:

```powershell
.\vl.cmd web build
git add app/web
```

`vl web build` checks the types first, and stops at an error. The names of the built files change with their contents; commit the removed ones, too. On GitHub, the job "the built page" builds the page again and fails when `app/web/dist` is not the result. If two branches both changed the page, merge the sources and build again instead of merging the built files.

`vl web build --offline` uses only packages that were downloaded before.

## Tests

```powershell
.\vl.cmd test                              # all of them
.\vl.cmd test tests/test_titles.py         # one file; the path begins inside app
.\vl.cmd test -k spreads                   # tests with this word in their name
.\vl.cmd test tests/test_books.py -x -vv   # other options go to pytest as they are
```

All of them take a while. Run the files that belong to your change while you work; GitHub runs everything for a pull request.

**Every test has a library of its own**, in a temporary folder, with watched folders inside it. `app/tests/conftest.py` makes it for each test without being asked (the fixture `vl_temp_root`), and its path has a space and an accent in it on purpose. `VL_TESTING=1` is set, and then the code refuses to open the real library around it (`vislib.paths`) and folders outside of the temporary one (`vislib.config`). Leave this as strict as it is. For the same reason `vl test` refuses pytest options like `--basetemp` or `-c`.

**Tests make their own files.** `app/tests/samples.py` draws small pictures and clips and puts together folders of invented films and games. `app/tests/test_titles.py` shows how to use it, `app/tests/test_books.py` how to make small books. No picture and no title of anybody else goes into the tests.

**Nothing in a test goes to the internet.** `app/tests/fakesite.py` is a small web server that plays the part of the download sites.

Tests with the mark `gpu` need an NVIDIA card. They are skipped when there is none, when it has too little free memory, or when the model is not downloaded.

Parts of the page that are plain functions (`facets.ts`, `view.ts` and others) are tested through `app/tests/test_web.py`.

Look at what you changed as well. `vl screenshot` helps, also in a pull request (with the sample pictures, please).

## Style

- Look at the code around your change, and write like it.
- Short modules with one task. A module begins with a description: what it is for, how it works, and why it does not do it in a simpler way if one would expect that.
- Plain words. Comments explain what the code cannot say: why, not what.
- Lines have up to about 150 characters.
- Python has type hints. `# noqa` marks are for [Ruff](https://github.com/astral-sh/ruff), which is not part of the installation.
- `.bat`, `.cmd` and `.ps1` files have Windows line ends and contain only ASCII; Git keeps the line ends right (`.gitattributes`). They must work in a folder with spaces, brackets, `%`, `!`, `&` and letters of any language in its path. Windows PowerShell 5.1 runs them, not a newer one.

**Texts for the user** are simple English sentences that say what happened and what to do now. No codes, no names of modules, no text of an exception. `app/vislib/trouble.py` turns errors of Windows, Python and the libraries into such sentences. When a message is not enough, it points to [troubleshooting.md](troubleshooting.md), and the case is explained there.

## Changing the database

The database is `data/library.db` (SQLite). A change of its tables is a new file in `app/vislib/migrations`:

1. Take the next number and a short name in small letters: `0010_example.sql`. The numbers have no gaps.
2. Begin with a comment that says what the change is for.
3. Write plain SQL. The app runs all new files in one transaction, checks the references between the tables afterwards, and only then notes the new version. If anything fails, the database stays as it was.
4. Before that, the app copies the database to `data/userdata/backups/db`, so a migration needs no backup of its own.
5. Add a test to `app/tests/test_db.py`: a database of the version before, with something in it, and what must be true afterwards. Tags, lists, favourites and decisions of the user have to survive every migration.

**Never change a migration that was released.** Libraries out there have run it already, and will not run it again. Write a new one.

`vl db info` shows the version of a library's database. The app brings it up to date by itself. A database of a newer version is refused, not changed.

## Changing the packages

`app/pyproject.toml` says what the library needs, and `app/uv.lock` fixes every version with its checksum. PyTorch is in there twice, as the extras `cuda` and `cpu`; a library has one of them.

Please open an issue before you add a package or raise a version. Everybody has to download it, and some of them only work together. Then:

1. Change `app/pyproject.toml`, and run `vl uv lock` (it needs the internet).
2. Look at what changed in `app/uv.lock`. Only what you wanted should be different.
3. Run `Install Library.bat`, then all tests.
4. Bring [THIRD_PARTY_LICENSES.md](../THIRD_PARTY_LICENSES.md) up to date: every package with its version and licence.

The models and llama.cpp are pinned in `app/vislib/models.py`, uv and Microsoft's C++ runtime in `app/scripts/repair-runtime.ps1`, Node.js in `app/vislib/web.py`.

## Making a release

For maintainers.

1. Put the new version into `app/pyproject.toml`, `app/vislib/__init__.py` and `app/web/package.json` (and `package-lock.json`), and run `vl uv lock`.
2. In [CHANGELOG.md](../CHANGELOG.md), give the part "Unreleased" the version and the date, and begin a new, empty one above it.
3. Build the page, run all tests, commit, push, and wait until the tests on GitHub are green.
4. Make a tag with a `v` before the version, and push it: `git tag v0.9.1`, then `git push origin v0.9.1`.
5. GitHub makes `Offline-Visual-Library-<version>.zip` and its checksum, and puts them into a **draft** of the release, with the text from the changelog. The ZIP file holds what is in the repository, without the tests and `.github`.
6. Download the ZIP file from the draft and install it in a new folder, as a user would. Then publish the draft.
