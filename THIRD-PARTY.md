# Third-party notices

This project's own code is under the [MIT licence](LICENSE). What it carries or uses from others keeps
the licence named here.

## Data and assets

| What | Licence | Source |
|---|---|---|
| GeoNames places, `backend/app/data/places.sqlite` (selected and reformatted) | CC BY 4.0 | <https://www.geonames.org> |
| Names of places and countries, in the same file | Unicode-3.0 | Unicode CLDR, <https://cldr.unicode.org> |
| World outline, `frontend/public/vendor/world.json` | public domain | Natural Earth, <https://www.naturalearthdata.com> |
| Shapes of some icons, after Material Symbols | Apache-2.0 | <https://github.com/google/material-design-icons> |

## Models it can use

The image holds no model. `tools/fetch_models.py` and the app download them to the server.

| Model | Licence | Source |
|---|---|---|
| CLIP ViT-B/32, for search by picture | MIT | OpenAI, <https://github.com/openai/CLIP>, converted by Immich |
| SigLIP2 ViT-B/16, for search by picture | Apache-2.0 | Google, <https://huggingface.co/google/siglip2-base-patch16-224> |
| YuNet, for finding faces | MIT | <https://github.com/opencv/opencv_zoo> |
| LaMa, for removing objects | Apache-2.0 | <https://huggingface.co/Carve/LaMa-ONNX> |
| AuraFace, for recognising faces | Apache-2.0 | <https://huggingface.co/fal/AuraFace-v1> |
| PP-OCR, for text in pictures | Apache-2.0 | <https://github.com/PaddlePaddle/PaddleOCR> |

## Pictures it finds online

The meme editor can search Openverse, Imgflip and Memegen. A picture found there keeps the licence of its
author; from Openverse the app asks only for public domain, CC0, CC BY and CC BY-SA.

## Programs in the image

Unmodified, each running as its own program.

| What | Licence | Source |
|---|---|---|
| Python | PSF-2.0 | <https://www.python.org>, base image |
| nginx | BSD-2-Clause | <https://nginx.org>, base image of the web part |
| Alpine packages of that image | each its own | <https://pkgs.alpinelinux.org> |
| Tesseract and its language files | Apache-2.0 | <https://github.com/tesseract-ocr> |
| libheif | LGPL-3.0 | <https://github.com/strukturag/libheif> |
| FFmpeg | LGPL-2.1-or-later and GPL-2.0-or-later | <https://ffmpeg.org> |
| Debian packages of the base image | each its own, in `/usr/share/doc` in the image | <https://www.debian.org> |

## Python packages in the image

Unmodified, from <https://pypi.org>, where each package links its source. The ones
this project chose, with their versions, are in `backend/requirements.lock` and `backend/requirements-ocr.lock`; the others
come with them. Each package's licence text is in the image beside it.

| Package | Licence |
|---|---|
| aiosqlite | MIT |
| alembic | MIT |
| annotated-doc | MIT |
| annotated-types | MIT |
| anyio | MIT |
| certifi | MPL-2.0 |
| cffi | MIT-0 |
| charset-normalizer | MIT |
| click | BSD-3-Clause |
| colorlog | MIT |
| cryptography | Apache-2.0 OR BSD-3-Clause |
| Deprecated | MIT |
| docstring_parser | MIT |
| fastapi | MIT |
| filelock | MIT |
| flatbuffers | Apache-2.0 |
| fsspec | BSD-3-Clause |
| greenlet | MIT AND PSF-2.0 |
| h11 | MIT |
| hf-xet | Apache-2.0 |
| httpcore | BSD-3-Clause |
| httpcore2 | BSD-3-Clause |
| httptools | MIT |
| httpx | BSD-3-Clause |
| httpx2 | BSD-3-Clause |
| huggingface_hub | Apache-2.0 |
| idna | BSD-3-Clause |
| jiter | MIT |
| limits | MIT |
| Mako | MIT |
| MarkupSafe | BSD-3-Clause |
| numpy | BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0 |
| omegaconf | BSD-3-Clause |
| onnxruntime | MIT |
| opencv-python-headless | Apache-2.0 (brings FFmpeg, LGPL-2.1) |
| opentelemetry-api | Apache-2.0 |
| packaging | Apache-2.0 OR BSD-2-Clause |
| pillow | MIT-CMU |
| pillow_heif | BSD-3-Clause (libheif: LGPL-3.0) |
| protobuf | BSD-3-Clause |
| pyclipper | MIT (Clipper: BSL-1.0) |
| pycparser | BSD-3-Clause |
| pydantic | MIT |
| pydantic-settings | MIT |
| pydantic_core | MIT |
| pytesseract | Apache-2.0 |
| python-dotenv | BSD-3-Clause |
| python-multipart | Apache-2.0 |
| PyYAML | MIT |
| rapidocr | Apache-2.0 |
| requests | Apache-2.0 |
| shapely | BSD-3-Clause (GEOS: LGPL-2.1) |
| six | MIT |
| slowapi | MIT |
| sniffio | MIT OR Apache-2.0 |
| SQLAlchemy | MIT |
| starlette | BSD-3-Clause |
| tokenizers | Apache-2.0 |
| tqdm | MPL-2.0 AND MIT |
| truststore | MIT |
| typing-inspection | MIT |
| typing_extensions | PSF-2.0 |
| urllib3 | MIT |
| uvicorn | BSD-3-Clause |
| uvloop | MIT OR Apache-2.0 |
| watchfiles | MIT |
| websockets | BSD-3-Clause |
| wrapt | BSD-2-Clause |
