# Third-party licences

Offline Visual Library itself is free software under the [GNU Affero General Public License, version 3 or later](LICENSE). It stands on the work of many other people. This page lists all of it, with versions and licences.

**What is part of this repository, and what is not.** The repository holds the program's own code, its built page (which contains React) and its sample pictures. Everything else on this page is *not* in it: the installer downloads it from the official addresses onto your PC, into the library's own folder. The licence texts come along with each package: look in `runtime\venv\Lib\site-packages\<package>-<version>.dist-info`.

The versions are those of [`app/uv.lock`](app/uv.lock) and [`app/web/package-lock.json`](app/web/package-lock.json). When this page and those files disagree, the files are right: please report it.

## In this repository

| Part | Version | Licence | Where |
|---|---|---|---|
| [React](https://github.com/facebook/react): `react`, `react-dom`, `scheduler` | 19.3.1 (`scheduler` 0.28.0) | MIT | inside the built page, `app/web/dist` |
| Sample pictures, the clip and the sample book | | [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/): use them for whatever you like | `app/samples`, `docs/images`. The script `app/scripts/make_samples.py` draws them. The titles and people in them are invented. |
| The icon | | as the program (AGPL-3.0-or-later) | `app/assets/library.ico` |

The page uses no web fonts and loads nothing from other addresses. It is drawn with the fonts of your Windows.

## Downloaded by the installer

### Programs

| Part | Version | Licence | From |
|---|---|---|---|
| [uv](https://github.com/astral-sh/uv), gets Python and the packages | 0.13.15 | MIT or Apache-2.0 | its releases on GitHub |
| [Python](https://www.python.org/), as built by [python-build-standalone](https://github.com/astral-sh/python-build-standalone) | 3.12 | PSF-2.0; the libraries inside it have their own licences | releases.astral.sh |
| [Microsoft Visual C++ runtime](https://learn.microsoft.com/cpp/windows/latest-supported-vc-redist), six DLL files | 14.52, or the files your Windows has already | Microsoft's licence for redistributable files; **not free software** | your own Windows; downloaded from Microsoft only when Windows lacks them |

### Python packages the library uses itself

They come from the Python Package Index (pypi.org), PyTorch from download.pytorch.org.

| Package | Version | Licence | What it does here |
|---|---|---|---|
| [fastapi](https://github.com/fastapi/fastapi) | 0.168.1 | MIT | answers the page's questions (the local web server) |
| [huggingface-hub](https://github.com/huggingface/huggingface_hub) | 2.7.0 | Apache-2.0 | needed by transformers; the app's own downloads do without it |
| [opencv-python-headless](https://github.com/opencv/opencv-python) | 5.1.0.95 | Apache-2.0 | finds the pictures on book pages, takes a frame out of videos |
| [pillow](https://github.com/python-pillow/Pillow) | 13.0.0 | MIT-CMU | opens pictures and makes the small previews |
| [pillow-heif](https://github.com/bigcat88/pillow_heif) | 1.9.0 | BSD-3-Clause (the package), GPL-2.0 (its Windows build as a whole) | opens iPhone photos (HEIC, HEIF) |
| [pymupdf](https://github.com/pymupdf/PyMuPDF) | 2.2 | AGPL-3.0 (or a commercial licence of Artifex) | opens and draws PDF and EPUB books |
| [pyyaml](https://github.com/yaml/pyyaml) | 6.0.5 | MIT | reads the tag files |
| [rapidocr](https://github.com/RapidAI/RapidOCR) | 3.10.1 | Apache-2.0 (code and models) | reads the text on scanned pages; its three small models are inside the package |
| [starlette](https://github.com/Kludex/starlette) | 1.10.0 | BSD-3-Clause | the base of FastAPI; sends pictures and videos to the page |
| [transformers](https://github.com/huggingface/transformers) | 5.27.1 | Apache-2.0 | loads the search model |
| [uvicorn](https://github.com/Kludex/uvicorn) | 0.57.0 | BSD-3-Clause | runs the local web server |
| [torch](https://github.com/pytorch/pytorch) | 2.15.0 | BSD-3-Clause; bundled parts under Apache-2.0, BSD-2-Clause, BSL-1.0, ISC, MIT and Zlib | calculates with the search model, on the graphics card or on the processor |
| [torchvision](https://github.com/pytorch/vision) | 0.29.2 | BSD-3-Clause | prepares pictures for the model |

Some of these packages carry other people's libraries inside them:

- **PyTorch for NVIDIA cards** (the `cuda` build) contains NVIDIA's CUDA 13.2 libraries (cuBLAS, cuDNN, cuFFT and others). They are **not free software**: NVIDIA's own licence applies to them. The `cpu` build is made without them.
- **PyTorch** also contains Intel's OpenMP runtime and Math Kernel Library, under Intel's own terms.
- **pillow-heif** contains libheif and libde265 (LGPL-3.0), x265 (GPL-2.0) and the MinGW runtime (GPL-3.0 with the GCC exception).
- **opencv-python-headless** contains FFmpeg (LGPL-2.1) and a number of picture libraries; all are listed in its `LICENSE-3RD-PARTY.txt`.
- **numpy** contains OpenBLAS and LAPACK (BSD-3-Clause) and the GCC runtime (GPL-3.0 with the GCC exception).
- **pillow** contains FreeType, HarfBuzz, Little CMS, libavif, libjpeg-turbo, libpng, libwebp, OpenJPEG, libtiff, XZ, zlib-ng and Brotli, each under its own permissive licence.

### Packages that these bring along

| Package | Version | Licence |
|---|---|---|
| [annotated-doc](https://github.com/fastapi/annotated-doc) | 0.0.7 | MIT |
| [annotated-types](https://github.com/annotated-types/annotated-types) | 0.8.0 | MIT |
| [anyio](https://github.com/agronholm/anyio) | 4.16.0 | MIT |
| [certifi](https://github.com/certifi/python-certifi) | 2026.11.20 | MPL-2.0 |
| [charset-normalizer](https://github.com/jawah/charset_normalizer) | 3.5.3 | MIT |
| [click](https://github.com/pallets/click) | 8.5.1 | BSD-3-Clause |
| [colorama](https://github.com/tartley/colorama) | 0.4.6 | BSD-3-Clause |
| [colorlog](https://github.com/borntyping/python-colorlog) | 6.12.0 | MIT |
| [filelock](https://github.com/tox-dev/filelock) | 4.6.1 | MIT |
| [flatbuffers](https://github.com/google/flatbuffers) | 26.12.11 | Apache-2.0 |
| [fsspec](https://github.com/fsspec/filesystem_spec) | 2026.9.0 | BSD-3-Clause |
| [h11](https://github.com/python-hyper/h11) | 0.16.0 | MIT |
| [hf-xet](https://github.com/huggingface/xet-core) | 1.8.2 | Apache-2.0 |
| [httpcore2](https://github.com/pydantic/httpx2) | 2.18.1 | BSD-3-Clause |
| [httpx2](https://github.com/pydantic/httpx2) | 2.18.1 | BSD-3-Clause |
| [idna](https://github.com/kjd/idna) | 3.22 | BSD-3-Clause |
| [jinja2](https://github.com/pallets/jinja) | 3.1.6 | BSD-3-Clause |
| [kernels](https://github.com/huggingface/kernels) | 0.19.1 | Apache-2.0 |
| [markdown-it-py](https://github.com/executablebooks/markdown-it-py) | 4.3.0 | MIT |
| [markupsafe](https://github.com/pallets/markupsafe) | 3.0.4 | BSD-3-Clause |
| [mdurl](https://github.com/executablebooks/mdurl) | 0.1.2 | MIT |
| [mpmath](https://github.com/mpmath/mpmath) | 1.3.0 | BSD-3-Clause |
| [networkx](https://github.com/networkx/networkx) | 3.7 | BSD-3-Clause |
| [numpy](https://github.com/numpy/numpy) | 2.5.5 | BSD-3-Clause, with parts under 0BSD, MIT, Zlib and CC0-1.0 |
| [omegaconf](https://github.com/omry/omegaconf) | 2.4.0 | BSD-3-Clause |
| [onnxruntime](https://github.com/microsoft/onnxruntime) | 1.32.0 | MIT |
| [opentelemetry-api](https://github.com/open-telemetry/opentelemetry-python) | 1.46.1 | Apache-2.0 |
| [packaging](https://github.com/pypa/packaging) | 26.4 | Apache-2.0 or BSD-2-Clause |
| [protobuf](https://github.com/protocolbuffers/protobuf) | 7.37.0 | BSD-3-Clause |
| [psutil](https://github.com/giampaolo/psutil) | 7.2.2 | BSD-3-Clause |
| [pyclipper](https://github.com/fonttools/pyclipper) | 1.4.0 | MIT |
| [pydantic](https://github.com/pydantic/pydantic) | 2.14.4 | MIT |
| [pydantic-core](https://github.com/pydantic/pydantic) | 2.50.5 | MIT |
| [pygments](https://github.com/pygments/pygments) | 2.21.0 | BSD-2-Clause |
| [pymupdf-layout](https://github.com/pymupdf/PyMuPDF) | 2.2 | empty packages that belong to PyMuPDF 2 |
| [pymupdf4llm](https://github.com/pymupdf/PyMuPDF) | 2.2 | empty packages that belong to PyMuPDF 2 |
| [regex](https://github.com/mrabarnett/mrab-regex) | 2026.12.10 | Apache-2.0 and CNRI-Python |
| [requests](https://github.com/psf/requests) | 2.34.2 | Apache-2.0 |
| [rich](https://github.com/Textualize/rich) | 15.0.0 | MIT |
| [safetensors](https://github.com/huggingface/safetensors) | 0.8.0 | Apache-2.0 |
| [setuptools](https://github.com/pypa/setuptools) | 84.2.1 | MIT |
| [shapely](https://github.com/shapely/shapely) | 2.2.0 | BSD-3-Clause; it brings GEOS (LGPL-2.1) |
| [shellingham](https://github.com/sarugaku/shellingham) | 1.5.4 | ISC |
| [six](https://github.com/benjaminp/six) | 1.17.0 | MIT |
| [sympy](https://github.com/sympy/sympy) | 1.14.0 | BSD-3-Clause |
| [tabulate](https://github.com/astanin/python-tabulate) | 0.10.0 | MIT |
| [tokenizers](https://github.com/huggingface/tokenizers) | 0.23.3 | Apache-2.0 |
| [tomlkit](https://github.com/python-poetry/tomlkit) | 0.15.3 | MIT |
| [tqdm](https://github.com/tqdm/tqdm) | 4.70.1 | MPL-2.0 and MIT |
| [truststore](https://github.com/sethmlarson/truststore) | 0.10.5 | MIT |
| [typer](https://github.com/fastapi/typer) | 0.29.3 | MIT |
| [typing-extensions](https://github.com/python/typing_extensions) | 4.16.0 | PSF-2.0 |
| [typing-inspection](https://github.com/pydantic/typing-inspection) | 0.4.5 | MIT |
| [urllib3](https://github.com/urllib3/urllib3) | 2.8.1 | MIT |

`opentelemetry-api` is an interface without anything behind it: nothing is measured, and nothing is sent.

### Only for the tests

The installer brings them as well; the library itself does not use them.

| Package | Version | Licence |
|---|---|---|
| [pytest](https://github.com/pytest-dev/pytest) | 9.2.0 | MIT |
| [iniconfig](https://github.com/pytest-dev/iniconfig) | 2.3.1 | MIT |
| [pluggy](https://github.com/pytest-dev/pluggy) | 1.7.0 | MIT |

## Downloaded only when you ask for it

The page **Getting started** in the app offers these. Without them, everything else works.

| Part | Version | Licence | From |
|---|---|---|---|
| Search model: [Mistral-Multimodal-Embed-1B](https://huggingface.co/mistralai/Mistral-Multimodal-Embed-1B) | `bfdaf7bd` | Apache-2.0 | Hugging Face |
| Model that writes descriptions: [Qwen3-VL-4B-Instruct, 8 bits](https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct-GGUF) | `1cd86afb` | Apache-2.0 | Hugging Face |
| [llama.cpp](https://github.com/ggml-org/llama.cpp), runs that model | b12977 | MIT | its releases on GitHub |
| NVIDIA's CUDA 13.5 runtime for llama.cpp | from the same release | NVIDIA's own licence; **not free software** | the same page |

`vl models list` shows them all, and `app/vislib/models.py` holds the exact files with their checksums. The search model consists of numbers and of a few Python files. Those files are pinned by their checksums too, so the code that runs on your PC is exactly the code that was looked at.

## Only for people who change the page

`vl web build` downloads these into the library's folder. The library itself never starts them.

| Part | Version | Licence |
|---|---|---|
| [Node.js](https://nodejs.org/) with npm | 26.15.0 | MIT; the parts inside it have their own licences |
| [Vite](https://github.com/vitejs/vite) | 8.4.4 | MIT |
| [@vitejs/plugin-react](https://github.com/vitejs/vite-plugin-react) | 6.3.1 | MIT |
| [TypeScript](https://github.com/microsoft/TypeScript) | 7.0.2 | Apache-2.0 |
| [Rolldown](https://github.com/rolldown/rolldown), used by Vite | 1.5.0 | MIT |
| [Lightning CSS](https://github.com/parcel-bundler/lightningcss), used by Vite | 1.33.0 | MPL-2.0 |
| [PostCSS](https://github.com/postcss/postcss), used by Vite | 8.5.35 | MIT |
| Types for React (`@types/react`, `@types/react-dom`) and `csstype` | 19.3.4, 19.3.0, 3.2.4 | MIT |
| Small helpers: `fdir`, `nanoid`, `picomatch`, `tinyglobby` | 6.5.0, 3.3.20, 4.0.7, 0.2.17 | MIT |
| Small helpers: `picocolors`; `source-map-js`; `detect-libc` | 1.1.1; 1.3.0; 2.1.2 | ISC; BSD-3-Clause; Apache-2.0 |

## Parts of Windows

The library asks a few programs that belong to Windows for help and does not bring them along: PowerShell (installing and repairing), `expand.exe` (unpacks Microsoft's C++ runtime), `tar.exe` (opens CBR comic files) and Microsoft Edge (shows the app's window; without it, your default browser does).

## Something is wrong or missing here?

Please open an issue. Attribution matters to us, and a missing line is a bug like any other.
