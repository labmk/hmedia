# HMedia

**A self-hosted library for photos and videos from phones, existing folders and Telegram.**

Install **HMFoto** for family photographs or **HMeme** for memes and shared media.
Each installation keeps a separate collection. Both let you browse by date and edit captions.
Picture search needs additional model files. Text recognition on photos and AI features are optional.

![HMFoto's timeline: a grid of invented sample pictures, with the search, favourites and tools buttons above it](docs/images/main.png)

## Choose a library

| Library | Tools |
|---|---|
| HMFoto | Organise albums, explore locations, identify people and review image corrections. |
| HMeme | Browse random memes, create your own and configure a Telegram bot. |

Import files by dragging, pasting or uploading them. You can also import exported Telegram
history. HMedia preserves manual caption edits during automatic processing.

## Install

In the [HMC](https://github.com/labmk/HMC) **App Store**, choose **HMFoto** or **HMeme** and press **Install**.

- Download the [model files for picture search](docs/operations.md) before searching by visual similarity.
- Enable AI or photo text recognition in HMC if you need them. Check the provider before enabling hosted processing.
- To use the optional Telegram bot, enable it in HMC and enter its token under **Plugins**.

## Limits

- It is an archive for a household, not a public gallery and not a sign-in service.
- It does not run without HMC.
- Picture search works only after the model files are in place; the rest works without them.
- Duplicates are merged only on exact pixel matches.
- Telegram delivers new posts only. Earlier posts come in by forwarding them or by importing the history.

## Documentation

- [How to use it](docs/user.md)
- [How it is built](docs/architecture.md)
- [Running it](docs/operations.md)
- [Development](docs/development.md)
- [Changes](CHANGELOG.md)
- [Contributing](CONTRIBUTING.md) and [Security](SECURITY.md)

MIT licence, see [LICENSE](LICENSE). Others' work: [third-party notices](THIRD-PARTY.md). Source: <https://github.com/labmk/hmedia>.

Made with AI, directed by a human: [AI declaration](AI-DECLARATION.md).
