<h1 align="center">Offline Visual Library</h1>

<p align="center">
  Your artbooks, film stills, game screens and picture folders in one searchable library.<br>
  On your own PC, without the internet, without an account.
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: AGPL-3.0-or-later" src="https://img.shields.io/badge/license-AGPL--3.0--or--later-3f7f6f"></a>
  <img alt="Windows 10 and 11, 64-bit" src="https://img.shields.io/badge/Windows-10%20%7C%2011%20(64--bit)-3b6ea5">
  <img alt="Works offline" src="https://img.shields.io/badge/works-offline-555555">
  <a href="CONTRIBUTING.md"><img alt="Contributions welcome" src="https://img.shields.io/badge/contributions-welcome-b5651d"></a>
</p>

<p align="center">
  <a href="#install"><b>Install</b></a> ·
  <a href="#first-steps"><b>First steps</b></a> ·
  <a href="#what-it-does"><b>What it does</b></a> ·
  <a href="docs/user-guide.md"><b>User guide</b></a> ·
  <a href="docs/troubleshooting.md"><b>Help</b></a> ·
  <a href="CONTRIBUTING.md"><b>Contribute</b></a>
</p>

![The library window with the sample pictures: paintings, film stills and game screens side by side, filters on the left](docs/images/library.jpg)

<p align="center"><sub>Every picture on this page is a sample picture of this project. A script in this repository draws them all, so no film, game or book of anybody else is shown.</sub></p>

> [!IMPORTANT]
> This repository is new. The program, the user guide and the guides for contributors are here. Still to come: the pages on troubleshooting, data files and the command line, the sample pictures and the tests, and then the first release (0.9.0).

## What is it for?

Artists collect references: artbooks as PDF files, stills from films, screens of games, folders full of studies. After a few years nobody finds anything in them any more.

Offline Visual Library brings them together. Drop your files on its window. It copies them into its own folder, cuts the pages of artbooks into single pictures, reads the artists' names from the captions, and then finds a picture by words, by colour, by likeness, or by what it shows: *lighthouse in the fog*.

Everything happens on your PC. Nothing is uploaded, there is no account, and after the installation the library needs no internet.

## What it does

| | |
|---|---|
| **One place for everything** | Artbooks (PDF, EPUB, CBZ and more), films and series, games, plain folders. Your own files stay where they are; the library works with copies. |
| **Artbooks become pictures** | Pages are cut into their single pictures, double pages are put together, and credits are read from the captions. You can correct every cut by hand. |
| **Search in five ways** | By title, artist and tag; by what a picture shows; by colour; by likeness to a picture in the library; by likeness to a picture you drop on the window. |
| **Study values** | Black and white, three values, and a squint view that blurs a picture down to its big shapes. One key each. |
| **Your own order** | Favourites, lists and tags, for one picture or for hundreds at once. |
| **Written descriptions** | If you like, a model on your own graphics card describes every picture, so that words find it. |
| **Goes where you go** | The library is one folder. Copy it to a flash drive or another PC, and bring your changes back later. |

![One picture opened: palette with colour codes, the film it belongs to, tags and lists on the right, value studies at the bottom](docs/images/picture.jpg)

## Install

You need Windows 10 or 11 (64-bit) and an internet connection for the installation. No administrator rights are needed, and nothing is installed into Windows: everything lies in one folder.

1. Click the green **Code** button at the top of this page, then **Download ZIP**.
2. Right-click the ZIP file, choose **Extract All…**, and pick a place with enough room, for example `C:\Library`. (Avoid folders that sync to the cloud.)
3. Open the new folder and double-click **`Install Library.bat`**. It looks at your PC, tells you what it will download, asks once, and does the rest.
4. The library opens by itself. Later, open it with **`Start Library.bat`** or with the icon on your desktop.

> [!NOTE]
> Windows may show a blue window, "Windows protected your PC", because this program is not signed by a company. Click **More info**, then **Run anyway**. If you would rather look first: the installer is a readable text file, [`app/scripts/install.ps1`](app/scripts/install.ps1).

| | With an NVIDIA graphics card | Without one |
|---|---|---|
| Download during the installation | about 2.2 GB | about 340 MB |
| Room on the drive | about 4 GB (7 GB while it installs) | about 1.5 GB (2 GB while it installs) |
| Search by what a picture shows (optional) | 2.3 GB more | 2.3 GB more, and about 5 GB of free memory; slower for new pictures |
| Written descriptions (optional) | 5 GB more, for cards with 8 GB of memory | not possible |

The two optional parts are offered inside the library, with a button. Your pictures come on top: the library keeps a copy of every file you add.

## First steps

1. **Add something.** Drop files or folders on the window, or press **+ Add**. If you only want to look around, add the sample pictures of this project.
2. **Look around.** *All pictures* shows everything; *Books*, *Films*, *Games* and *Folders* are the shelves. Click a picture to open it, press <kbd>?</kbd> for all keys.
3. **Find something.** Type into the search box (<kbd>/</kbd>), pick a colour, or tick filters on the left.
4. **Keep something.** <kbd>F</kbd> makes a favourite, <kbd>L</kbd> puts a picture on a list, and <kbd>T</kbd> in an open picture adds a tag.
5. **Study something.** <kbd>V</kbd> shows black and white, <kbd>Q</kbd> squints.

The [user guide](docs/user-guide.md) explains everything step by step. Films and games look best with a folder for each title, such as `Harbour Lights (2019)`; a small text file in it can hold the director, the year and tags ([file format](docs/file-format.md)).

## Privacy and the internet

The library is a small server that only your own PC can reach (`127.0.0.1`), and its window is a page of your browser. It sends nothing anywhere: no statistics, no accounts, no cloud. It goes online only when you ask for it: to install or repair itself, and to download the two optional models from their official pages (Hugging Face and GitHub).

## Your pictures and copyright

This project contains the program and its own sample pictures, nothing else. It has no function that takes pictures, films or books from websites, and none will be added.

Please add only what you may keep and use: your own work, books and files you bought, free material, and whatever the law of your country allows for private study. A picture in your library still belongs to the people who made it, so do not publish it without their permission.

## Questions

<details>
<summary><b>Does it change or delete my files?</b></summary>

No. It copies what you add into its own folder and works with the copies. (There is a setting that moves files instead of copying them; it is off.)
</details>

<details>
<summary><b>Can I take a picture out of the library again?</b></summary>

Not with a button yet. It is the first thing on the list of what comes next.
</details>

<details>
<summary><b>Do I need a graphics card?</b></summary>

No. Without an NVIDIA card everything except the written descriptions works; new pictures take longer until they can be found by what they show.
</details>

<details>
<summary><b>How do I update it?</b></summary>

Close the library, download the new ZIP, and extract it over your folder ("Replace the files"). Your pictures and your data are not in the ZIP and stay as they are. The next start brings the packages up to date if that is needed.
</details>

<details>
<summary><b>How do I get rid of it?</b></summary>

Close the library and delete its folder, and the icon on the desktop. Nothing else was installed. The copies of your pictures are in that folder too, so take out first what you want to keep.
</details>

<details>
<summary><b>macOS or Linux?</b></summary>

Not at the moment. [CONTRIBUTING.md](CONTRIBUTING.md) says what stands in the way; help is welcome.
</details>

## Documentation

| For users | For contributors |
|---|---|
| [User guide](docs/user-guide.md) | [Contributing](CONTRIBUTING.md) |
| [If something goes wrong](docs/troubleshooting.md) | [Architecture](docs/architecture.md) |
| [Data files for films and games](docs/file-format.md) | [Development](docs/development.md) |
| [The command line, `vl`](docs/cli.md) | [Changelog](CHANGELOG.md) |

## Contributing

Ideas, bug reports and pull requests are welcome. Good places to begin: importers for other ways of keeping pictures, better cutting of book pages, other graphics cards, translations of the page, macOS and Linux. Please read [CONTRIBUTING.md](CONTRIBUTING.md) first, and never post pictures that are not yours.

## Licence

[GNU Affero General Public License, version 3 or later](LICENSE). You may use, change and share the program; whoever passes on a changed version must keep its source open as well. The packages and models it uses have licences of their own: [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md). The sample pictures are free for everybody ([CC0](https://creativecommons.org/publicdomain/zero/1.0/)).
