# Contributing

Thank you for wanting to help. This page says what is welcome, how to begin, and the few rules that every change has to keep.

- How to set it up, test it and build the page: [docs/development.md](docs/development.md)
- How it works inside, and where to begin for typical changes: [docs/architecture.md](docs/architecture.md)
- How we treat each other: [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)
- A security problem: please not in an issue, see [SECURITY.md](SECURITY.md)

## Without writing code

- **Report what goes wrong.** [Open an issue](../../issues/new/choose); the form asks for what helps us find it.
- **Try it on a PC that is not like ours**: an AMD or Intel graphics card, an older NVIDIA card, Windows 10, a small screen, a slow disk, a Windows in your language. "It works here" is useful too.
- **Tell us where you got stuck.** If the installer, a message or a guide left you puzzled, that is a bug in our words.
- **Improve a text.** The guides are in [docs](docs). GitHub lets you edit them in the browser (the pencil button).

## What would help most

| Topic | What it is about | Where to begin |
|---|---|---|
| **More file formats and folder habits** | Your pictures lie in folders in a way the library does not understand, or your books have a format it cannot open | `app/vislib/importers/` and `app/vislib/taxonomy.yaml`, see [a new kind of source](docs/architecture.md#a-new-kind-of-source) |
| **Better cutting of book pages** | Pictures that are cut wrongly, are missed, or belong together | `app/vislib/segment.py` (scanned pages), `app/vislib/layout.py` (pages with pictures inside), `app/vislib/spreads.py` (two facing pages) |
| **AMD and Intel graphics cards** | Only NVIDIA cards are used today | see below |
| **Other languages for the page** | Everything is in English today | see below |
| **Linux and macOS** | Only Windows 10 and 11 (64 bit) today | see below |

For anything larger than a small correction, please open an issue first and say what you have in mind. Then nobody works for nothing.

### AMD and Intel graphics cards

Two parts of the library use the graphics card:

- **Descriptions** are written by a model that runs in llama.cpp. Its Vulkan build also works with AMD and Intel cards, and it is on the list of downloads already (`llama-vulkan` in `app/vislib/models.py`). But nothing uses it yet: `app/vislib/stages/describe.py` asks for an NVIDIA card (`card_fits`) and `app/vislib/llama.py` starts the CUDA build. This is the best place to begin.
- **Search by meaning** runs in PyTorch, which is installed in one of two builds: for NVIDIA cards, or for the processor (`app/pyproject.toml`, `app/vislib/gpu.py`, `app/vislib/embedders.py`). On a PC with another card it works on the processor, more slowly.

You need such a card to try it. A pull request that says which card and which driver it was tried with is worth a lot.

### Other languages

The page's texts stand directly in the components (`app/web/src`), and many messages come from the server (`app/vislib`). There is no list of texts to translate yet. The first step is such a list: small, without a new package if possible, and with English as the text that is shown when a translation is missing. Please open an issue before you begin, because this touches nearly every file of the page.

### Linux and macOS

The library was made for Windows from the first day. What stands in the way:

- The start files, the installer and the repair are batch files and PowerShell scripts, and `vl.sh` is made for Git Bash on Windows.
- `app/uv.lock` lists packages for 64-bit Windows only (`environments` in `app/pyproject.toml`), and several places expect Windows' layout of the packages' folder (`runtime/venv/Lib/site-packages`, `python.exe`).
- Some modules call Windows directly: `drives.py`, `winfile.py`, `recycle.py`, `watchedit.py`, `gpu.py`, `child.py` and `llama.py` (programs that must end together with the library). Copying a library to a drive is built on drive letters and Windows' file systems.
- Smaller things: comic books in CBR files are opened with Windows' `tar.exe`, and the app's window is Microsoft Edge without its bars.

A good first step would be a library that opens on Linux with the processor only, without copies on drives.

## Rules on content

These two are strict. They protect you and the project.

1. **Nothing that fetches pictures from other people's websites.** No downloaders, no scrapers, no browser extensions that save from a site, and no importers that go online. The library reads files that you have already. How somebody came by them is their own responsibility.
2. **No pictures, pages, clips or texts of others in this repository**: not in issues, pull requests, tests, documentation or commit messages. Do not post a page of an artbook, a film still or a screen of a game, not even to show a bug. Show the problem with one of the sample pictures, with a picture you made yourself, or with one that a test draws (`app/tests/samples.py` makes films, games and pictures out of numbers). Do not use names of real films, games, books or artists in tests and examples either. Invented ones are in use already, "Harbour Lights (2019)" for example.

## What a change has to keep

The library makes a few promises. A change that breaks one of them cannot be merged, however good it is otherwise.

- **Originals are never changed.** Nothing writes to, renames or deletes a file under `sources/`, and a file reaches that folder only through the importer.
- **Everything lies in one folder that can be moved.** No absolute paths in the database or in settings that travel along, nothing in the registry, nothing in the user's profile.
- **No internet at run time.** Nothing goes online unless the user asked for that download. No telemetry, no check for updates, no fonts or scripts from other addresses.
- **The server answers on 127.0.0.1 only.**
- **What the user made is never lost**: tags, lists, favourites, decisions. Steps that run by themselves never write or delete such data.
- **Free software only**, under a licence that fits the AGPL. Please ask before you add a package: each one has to be downloaded by everybody, and each one needs a line in [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).

## A pull request, step by step

1. Fork the repository, clone your fork, and set it up as [docs/development.md](docs/development.md) describes.
2. Make a branch, and keep to one topic. Two small pull requests are better than one large one.
3. Write a test that fails without your change, where that is possible.
4. Run the tests of the part you changed. If you changed the page, build it and commit `app/web/dist` with it.
5. Say in the pull request what changes for the person who uses the library, and how you tried it. A screenshot helps when something looks different (of the sample pictures, please).

All tests run on GitHub as well, on a fresh Windows with a fresh installation.

Do not worry if something is not perfect. We would rather finish it together with you than not see it.

## Licence of your contribution

The project is under the [GNU Affero General Public License, version 3 or later](LICENSE). By opening a pull request you agree that your contribution is under the same licence, and you confirm that you may give it. Pictures that you add to the samples must be your own work, given away under [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/).
