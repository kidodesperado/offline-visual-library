# User guide

This guide goes from the first start to daily use. You do not have to read it in one go: look up what you need.

Something does not work? See [Troubleshooting](troubleshooting.md).

## Contents

- [Start and close](#start-and-close)
- [Getting started: samples and models](#getting-started-samples-and-models)
- [Add files](#add-files)
- [Watched folders and Update](#watched-folders-and-update)
- [How folders become films, games and tags](#how-folders-become-films-games-and-tags)
- [Artbooks](#artbooks)
- [Browse](#browse)
- [Search](#search)
- [Filters](#filters)
- [Study values](#study-values)
- [Favourites and lists](#favourites-and-lists)
- [Tags](#tags)
- [Written descriptions](#written-descriptions)
- [Keyboard shortcuts](#keyboard-shortcuts)
- [Take the library with you](#take-the-library-with-you)
- [Move the library](#move-the-library)
- [Backups](#backups)
- [Room on the disk](#room-on-the-disk)
- [Update the app](#update-the-app)
- [What the library cannot do yet](#what-the-library-cannot-do-yet)

## Start and close

**Start.** Double-click `Start Library.bat` in the library's folder, or the icon "Offline Visual Library" on your desktop if you asked the installer for one. Two windows open:

- a black window. This is the library itself. Leave it open while you use the library; you can minimise it.
- the app window, where you see your pictures. It is a Microsoft Edge window without address bar, or a tab of your browser if there is no Edge.

When you start the library a second time, it only opens the app window again.

**Close.** Choose **Tools > Close the library**. Closing the black window does the same. When you close only the app window, the library goes on running in the black one.

If something is still going on, such as adding files or copying to a drive, the library tells you before it closes. What is interrupted goes on the next time.

The library runs only on your PC. It opens no door to the network, and after the installation it needs no internet.

## Getting started: samples and models

When the library is empty, the page **Getting started** opens by itself. You find it again under **Tools > Getting started**. It has three parts:

1. **Put something in.** Add your own pictures, or try the library with the sample pictures. The samples were made for this app.
2. **Get the search model.** Two optional downloads (see below).
3. **Then have a look around.** Short steps with a **Show me** button that takes you to an example in your library.

The library works without the two downloads. They add this:

| Download | What you get | Size | What it needs |
|---|---|---|---|
| **Search by meaning** (recommended) | Search for what a picture shows ("boats in fog"), **Find similar**, and automatic tags such as mood and lighting | about 2.3 GB | Works on every PC. Much faster with an NVIDIA graphics card. Without one it needs about 5 GB of free memory |
| **Written descriptions** | One or two sentences about every picture, which the search finds too | about 5 GB | An NVIDIA RTX graphics card (20 series or newer) with 8 GB of memory |

You can leave the page while a download runs. If you close the library, the download stops and goes on from there when you start it again. After the download everything runs on your PC; your pictures are never sent anywhere.

**You only tried the samples and want to begin afresh?** Single pictures cannot be taken out yet, but an empty library is easy to get. Do this only while nothing of your own is in the library:

1. Close the library.
2. Delete the folders `data` and `sources` in the library's folder.
3. Start the library again. It is empty, and the downloads from Getting started are still there.

## Add files

There are four ways:

- **Drop** files or folders anywhere on the app window.
- Press **+ Add** (or the key `A`), then **Choose files** or **Choose a folder**.
- **Paste** files that you copied in File Explorer with `Ctrl+V`.
- Let the library **watch a folder** (see the next chapter).

**Your own files stay where they are.** The library keeps its own copy in its folder and never changes, moves or deletes yours. So the pictures take room twice, as long as you keep both.

A single picture is special, because you may want to search with it instead:

- Drop one picture: the left half of the window says **Find similar**, the right half **Add to the library**.
- Paste one picture: the library looks for similar ones. While the Add panel is open, it adds the picture.

### Before you press Add

The card **Ready to add** shows what the library understood. For every folder you choose where its pictures go:

- **Folders**: a plain folder of pictures. It keeps its name, or you type another one.
- **Films and series** or **Games**: each folder in it becomes a film, a series or a game.

Books always go to Books. Files that cannot be added are listed with the reason. Press **Add … files**, and the library copies them, makes small pictures and reads the colours. The report at the end has a button **Show them**.

While files are being copied from the page, keep the app window open. If it closes too early, the library offers to go on with what has arrived.

If a picture is in the library already, it does not come in a second time.

### Which files

| | |
|---|---|
| Pictures | JPG, PNG, WebP, GIF, BMP, TIFF, AVIF, HEIC |
| Videos | MP4, WebM, MOV, MKV, M4V |
| Books | PDF, CBZ, CBR, EPUB, AZW3 |

Other files are left out, and the library says what to do. Project files of painting programs (Photoshop, Clip Studio Paint, Krita, Procreate and others) must be saved as PNG or JPG first. Camera raw files too. ZIP archives must be unpacked first. Old video formats such as AVI and WMV must be changed to MP4.

The library can show the pages of a book only if the book is not protected. A PDF with a password, a book with copy protection, and AZW3 files (Kindle) stay in the library as files, without pages.

From the app window you can add up to 20,000 files at once. For more, let the library watch the folder.

## Watched folders and Update

Let the library watch a folder in which you collect pictures, for example the folder where your browser saves them.

1. Press **+ Add**, then **Watch another folder…**.
2. Open the folder.
3. Under **It holds** choose what is in it: *Pictures, videos and books*, *Films and series, a folder for each* or *Games, a folder for each*.
4. Press **Watch this folder**.

Then press **Update** whenever you want the new files. The button tells you how many are waiting, for example "Update (24 new files)". Nothing comes in before you press it. Files that are still being downloaded are left for the next time.

You can also double-click `Update Library.bat`. It does the same without opening the app.

The cross beside a folder stops watching it. Your folder and everything that is already in the library stay as they are.

A whole drive, your user folder, the folders of Windows and the library's own folder cannot be watched.

*For people who like settings files:* the list is in `machine.toml` in the library's folder. There you can also let the library move files out of a watched folder instead of copying them. See [the settings files](file-format.md#settings-files).

## How folders become films, games and tags

You do not have to tag everything by hand. The library reads the names of your folders and files.

**Films and series.** One folder for each, with the year in brackets:

```
Films
  Harbour Lights (2019)
    Night scenes
      0h12m05s.jpg
    1h02m03s.jpg
  Night Ferry (2016)
    S01E02
      corridor.jpg
```

- `Harbour Lights (2019)` becomes the film *Harbour Lights* from 2019.
- `Night scenes` becomes its section.
- `1h02m03s` is the time in the film, `S01E02` the episode of a series.

**Games.** One folder for each. The folders in it are the screens:

```
Games
  Paper Rivers (2021)
    Inventory
      bag.png
    Map
      world.png
```

**Folders.** In a plain folder, the names of the sub-folders become tags. Some names mean more: in a folder `Lighting`, `Colour`, `Mood`, `Time of day`, `Medium`, `Environment`, `Theme` or `Tonal value`, each sub-folder is a value of that group. A picture in `Refs/Lighting/Low sun` gets the tag *Lighting: Low sun*.

If the same picture lies in several of your folders, the library keeps it once, with all the tags.

A small text file beside your pictures can say much more: credits, a series, your own tags, captions, web addresses. [Data files](file-format.md) explains it, with examples.

## Artbooks

Add a PDF, EPUB, CBZ or CBR, and the library cuts its pages into single pictures.

- A picture over two facing pages is put together again (a *spread*).
- Pages of text are read, so the search finds their words, but they are hidden from the pictures.
- Captions beside the pictures are read. Names in them become *Artist* tags, and words such as "gouache", "storyboard" or "value study" become tags too.
- Pictures of the same design at several stages are linked. The picture view shows them under **Compare stages**.

Click a book on the shelf **Books** to open it. **Pictures** shows what was cut out, **Pages** shows the book page by page.

All this is done by a program, and it makes mistakes. You can put them right:

1. Open **Tools > Review books**, or press **Check cuts** on the page of the book.
2. Click a page. Then choose:
   - **Pictures as found**. Click an outline to drop a picture, for example a logo.
   - **Page only**. The whole page is one picture.
   - **Skip**. The page is left out.
   - **My own boxes**. Press **Draw a box** and draw around the pictures.
   - **Join with p. …** makes one picture of two facing pages.
3. Press **Save**, and **Process now** when you are done with the book.

At the top of a book you can also choose whether it is an artbook or a reference book, whether its text pages are shown, and whether you have checked it (**Mark as reviewed**). The parts **Two-page spreads to check** and **Design stages to check** ask you where the program was not sure.

**Reset to automatic** takes your decisions about a page back. The book file itself is never changed.

## Browse

At the top are **All pictures**, **Books**, **Films**, **Games**, **Folders** and **Lists**.

- The shelves show every book, film, series, game and folder as a card. Click a card to open it.
- The slider changes the size of the pictures, and the menu beside it their order: newest, oldest, title, random.
- `Space` gives a quick look at a picture. `Enter` or a double-click opens it with all its details.
- In the open picture, `Z` shows it in full size, and the arrow keys go on to the next one.
- **Show in Explorer** shows you the original file. Copy it from there if you need it, but do not rename, move or delete it.
- **Light** and **Dark** change the grey of the background.

Right-click a picture for **Find similar**, **Open**, **Add to Favourites**, **Add to list…** and the way to its book, film or game.

To select several pictures, use `Ctrl`+click and `Shift`+click. Then add them all to a list or give them all a tag.

## Search

Press `/` and type.

**Words.** The search looks through titles, names, tags, captions, the text of book pages and written descriptions. With several words, all of them must be there. The last word may be incomplete: `old harb` finds "old harbour".

**Meaning.** With the search model you can describe what you want to see: `a small boat under a huge sky`. The pictures with your words come first, then those that show what you mean.

**Colour.** Press **Colour** and choose up to three colours. You get pictures that have all of them, the closest first. **Loose**, **Close** and **Exact** say how close it must be.

**Similar pictures.** Right-click a picture and choose **Find similar**, or press `S` in the open picture. This needs the search model.

**With your own picture.** Drop one picture on the left half of the window, or paste it. It is only used for the search and is not added.

You can put all of this together with the filters. Everything that is on stands above the pictures; click it there to take it away.

## Filters

The list on the left shows what your pictures have in common: source, type, colour, mood, artist, year and more. Tick as many as you like.

- Two ticks in one group: pictures with either of them.
- Ticks in different groups: pictures with all of them.

**Hide low resolution** leaves out pictures below 800 pixels on the long side. **Include text-only pages** shows the hidden text pages of books. `\` hides the list.

Some values were *added automatically, may be wrong*. They come from the search model, which looked at the picture. You can remove them from a picture (see [Tags](#tags)).

## Study values

- `V` or **B&W** shows all pictures without colour.
- `Q` or **Squint** blurs them, so that only the big shapes are left. `Shift+Q` changes how strongly.
- `N` in an open picture leaves three values: dark, middle and light.
- `G` puts a middle grey around the open picture.

This changes only the view. Your files stay as they are.

The information panel of a picture also shows its palette, and the lightness of each colour as grey.

## Favourites and lists

- `F` makes a picture a favourite. Press it again to take it back.
- `L` puts it into a list: choose one, or type a name to make a new one. `Shift+L` uses the last list again.
- You can also drag pictures onto a list on the left.

Under **Lists** you find them all. Right-click a picture in a list to move it to the top or to the bottom. The menu `⋯` of a list renames it, gives it a colour or deletes it. `Delete` takes a picture out of the list that is shown. The picture itself always stays in the library.

If you did something by mistake, press **Undo** in the message that follows.

## Tags

Open a picture and press `T`, or **Add tag**. Type a word and press `Enter`. It becomes one of **My tags**. To put it in another group, choose the group first, for example *Mood* or *Lighting*.

To give a tag to many pictures, select them first.

You can take away any tag, also one that the library added itself. It does not come back; the picture remembers it under **Removed tags**, and one click there restores it.

A tag with a dashed outline was added automatically.

## Written descriptions

With the second download on the page Getting started, the library writes one or two sentences and some keywords about every picture. The search finds them.

- It works in the background while the library is open. Every picture takes some seconds, so a large library needs many hours or days.
- Under **+ Add** you see how far it is. **Pause descriptions** frees the graphics card, for example for a game.
- New pictures are described after they are added.

A program wrote these sentences from the picture alone. They can be wrong.

## Keyboard shortcuts

Press `?` in the app to see this list.

| Anywhere | |
|---|---|
| `/` | Search (on a shelf: find a title) |
| `A` | Add files |
| `V` | Black and white |
| `Q` | Squint |
| `Shift+Q` | Squint strength: light, medium, strong |
| `\` | Hide or show the filters |
| `?` | The list of shortcuts |

| In the search box | |
|---|---|
| `Enter` or `↓` | Go to the results |
| `Esc` | Clear the words |

| Pictures | |
|---|---|
| Arrow keys | Move between pictures |
| `Home`, `End` | First and last picture |
| `Space` | Quick look |
| `Enter` | Open the picture |
| `Ctrl+Space`, `Ctrl`+click | Select or unselect |
| `Shift`+click | Select a range |
| `Esc` | Clear the selection |
| `-`, `=` | Smaller and larger pictures |

| Favourites and lists | |
|---|---|
| `F` | Favourite on or off |
| `L` | Add to a list |
| `Shift+L` | Add to the last list used, or remove from it |
| `Delete` | Remove from the list shown (the picture stays) |

| Quick look and open picture | |
|---|---|
| `←`, `→` or `Page Up`, `Page Down` | Previous and next picture |
| `Shift+←`, `Shift+→` or `[`, `]` | Previous and next page of a book |
| `I` | Hide or show the information panel |
| `Backspace` | Back to the picture you came from |
| `G` | Middle grey around the picture |
| `N` | Three values |
| `Z` | Full size and back |
| `+`, `-` | Zoom |
| `S` | Find similar |
| `T` | Add a tag |
| `Esc` | Close, or back from zoom |

## Take the library with you

You can carry the whole library on a USB drive and open it on another Windows PC. Nothing has to be installed there.

### Make a copy

1. Plug in the drive and open **Tools > Copy to a drive**.
2. Choose the drive, or **Another folder…**.
3. Under **What to take** choose what goes along. The app, your lists and tags and all small pictures always do. You can leave out books, films, games or folders in full size; the copy still shows their small pictures.
4. Look at the room and the time, then press **Copy to …**.

You can pause, or even unplug by mistake: what is copied stays, and you go on later. At the end every file is read back from the drive and compared.

Some drives are refused:

- Drives with the FAT32 file system cannot hold large files. The page tells you what to do.
- A library cannot run from a CD, from a network drive or from a write-protected drive.

Before you unplug the drive, close the library on it and use "Safely Remove Hardware" in Windows.

### Use the copy

Double-click `Start Library.bat` on the drive. The top of the window says that this is a copy. You can do everything there, also add files. Folders that your main library watches are not read there.

### Bring changes back

Plug the drive into your PC and open your main library. If the copy has changes, a line tells you so.

1. Press **Bring them back**. Lists, favourites, tags, decisions about books and new files come over.
2. Then update the copy on the page **Copy to a drive**, so that both are the same again.

If you changed the same thing on both sides, the main library's version stays, and the page lists it under **Changed on both sides**.

### If the main library is gone

A copy can take its place. Open **Tools > Copy to a drive** in the copy and choose **Make this one the main library…**. From then on it is a library of its own. See [Troubleshooting](troubleshooting.md#the-main-library-is-lost-and-you-have-a-copy) first.

## Move the library

The library is one folder, and it does not matter where the folder lies.

- **In the app:** open **Tools > Copy to a drive**, then **Move the library instead…**. Everything is copied there, and every file is read back and compared. The old folder stays until you delete it yourself.
- **By hand:** close the library, then move or copy its folder in File Explorer, and start it at the new place. If the library is not sure whether you moved or copied it, it asks [Is this folder a copy?](troubleshooting.md#the-library-asks-is-this-folder-a-copy).

Choose a place with a short path, for example `D:\Library`. The path may have at most 126 characters and no semicolon. Do not put the library into a folder that OneDrive, Dropbox or a similar program synchronises.

## Backups

**What the library does by itself.** Once a day, if something changed, it saves your favourites, lists, tags and decisions about books as a small ZIP file in `data\userdata\backups`. The newest ten are kept.

**What this does not cover.** These backups hold no pictures, and they are on the same disk. If the disk breaks, both are gone. So make a real second copy now and then: **Tools > Copy to a drive**, to another disk. The next time only what is new gets copied.

You can also let the library save the small ZIP files on a second disk. Close the library and write this into `machine.toml` in its folder (make the file with a text editor if there is none):

```toml
[backup]
mirror = "E:/Library backups"
```

To put a backup back, see [Restore your lists and tags](troubleshooting.md#restore-your-lists-and-tags).

## Room on the disk

**Tools > Stats** shows under **Disk use** where the room goes. The **Clear** buttons delete only what the library can make again.

The library is careful with your disk:

- On the drive of Windows it always leaves 10 GB free, on other drives 1 GB.
- On the drive of Windows it grows to at most 100 GB. When it comes near, it stops and tells you. Press **Change…** beside the limit to allow more.

If your drive is small, move the library to a larger one.

## Update the app

1. Close the library.
2. Download the new version and unpack the ZIP file into the library's folder. Say yes when Windows asks whether to replace files.
3. Double-click `Start Library.bat`. If the new version needs other packages, it asks before it downloads them.

Your pictures, lists and tags are in the folders `data` and `sources`. They are not part of the download, so they stay as they are. Before the new version changes the form of the database, it saves a copy of it.

## What the library cannot do yet

- **Nothing can be taken out.** There is no button yet to remove a picture, a book or a film from the library. Do not delete files in the folder `sources` yourself: the library would show them as missing.
- **Notes.** You cannot write notes to a picture. Use tags and lists.
- **Other systems.** The library runs on Windows 10 and 11 (64-bit), and not on macOS, Linux or a phone.
