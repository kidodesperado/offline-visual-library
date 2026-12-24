# Security

## Reporting a problem

Please do not write about a security problem in a public issue. Use GitHub's private form: the **Security** tab of this repository, then **Report a vulnerability**. Only the maintainers can read it.

It helps to know:

- what somebody could do with it, and what they need for that;
- the steps to see it, if possible with a file you made yourself;
- the version (`vl version`), and your version of Windows.

This is a small project of volunteers. You will get an answer as soon as somebody has read it, but we cannot promise a day. We will tell you when it is fixed, and name you in the [changelog](CHANGELOG.md) if you like.

Only the newest release gets corrections.

## What the program does on the network

The library is made to work without the internet. It connects to other computers in these cases only, and each of them begins with something you do:

| When | With whom | What for |
|---|---|---|
| You start the installer | `github.com`, `releases.astral.sh`, `files.pythonhosted.org`, `download-r2.pytorch.org`, and `download.visualstudio.microsoft.com` if your Windows lacks Microsoft's C++ runtime | uv, Python and the packages |
| You start `Repair Library.bat` and something is missing | the same; it says how much it would download, and asks first | the missing parts |
| You press a download button on the page **Getting started**, or use `vl models download` | `huggingface.co` and `github.com`, and the servers they send the files from | the models |
| You build the page yourself (`vl web`) | `nodejs.org`, `registry.npmjs.org` | the tools for it; only people who change the page need them |

There is no account, no telemetry, no crash report and no check for updates. Your pictures, their names and your searches never leave your PC.

**What is downloaded is checked.** uv, Microsoft's C++ runtime, Node.js, the models and llama.cpp are each pinned to a SHA-256 checksum in this repository. The Python packages are pinned the same way in `app/uv.lock`, and the parts of the page in `app/web/package-lock.json`. A file that is not exactly the expected one is thrown away. Python itself is fetched by uv, which checks it against its own list.

## What runs on your PC

- **A small web server on `127.0.0.1`.** Other computers cannot reach it. It answers only to requests for `127.0.0.1` or `localhost`, refuses requests that come from other websites, and changes something only for requests with a header that other websites cannot send.
- **It has no password.** Every program on your PC can talk to it while the library is open, also one of another person who is signed in to the same PC at that moment.
- **It runs with your own rights**, never as an administrator, and it is not installed into Windows.
- **The search model brings a few Python files of its own**, which are run. They are pinned by their checksums like everything else, so no other code can slip in later.
- **The library is not encrypted.** Whoever can read its folder, or a drive with a copy of it, can see everything in it.

## Files from others

The library opens the files you give it: PDF and EPUB books, comic archives, pictures, videos. That is done by PyMuPDF, Pillow, libheif, OpenCV with FFmpeg, and Windows' own `tar.exe`. A file that was built to attack one of these programs could do harm, as in every other viewer. So treat books and pictures of unknown origin with the care you would take elsewhere, and keep the library up to date.
