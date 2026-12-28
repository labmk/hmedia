# HMedia

HMedia is a private archive for the pictures and videos of a household. It collects them from Telegram
channels, phones and old folders in one place on your own server, and reads the words inside them:
search finds what a picture says and shows, not only its file name.

It is for a few people who share an archive, not a public gallery. Everyone with access can correct a
caption. Nothing leaves the server unless the household turns AI on and HMC picks an outside model.

![HMFoto's timeline: a grid of invented sample pictures, with the search, favourites and tools buttons above it](docs/images/main.png)

## What you get

- **Everything in one place**: JPEG, PNG, GIF, WEBP, HEIC, MP4, MOV, M4V, WebM, 3GP, from files,
  drag and drop, the clipboard, phones, a Telegram channel or a channel's exported history.
- **Search by what is written** in a picture or video, by its description, and by what it looks like.
- **A timeline** by the date a picture is from; tap for full screen, pinch for more tiles.
- **Corrections stick**: a person's edit is never overwritten by a machine.
- **Photos**: albums, a map of places with home on it, faces and people, labels such as art and
  food, dust and glare correction you review before it is kept.
- **Memes**: a random one, a meme maker, a Telegram bot that answers with a meme.
- **Phones follow the library**: what a phone uploaded, deleted or put in an album stays in step.
- **Installs like an app**, with offline copies; English, German and Russian; System, Light, Dark.

## Install

HMedia runs only under [HMC](https://github.com/labmk/HMC), a control panel for a small home
server that installs, updates and backs up apps like this one. HMC also signs people in.

In HMC open the **App Store**, choose HMFoto or HMeme, and press **Install**.

First use:

- Picture search needs model files, fetched once (see [Running it](docs/operations.md)).
- AI, text recognition on photos and the Telegram bot are off until the household turns them on in
  HMC. The bot's token is set under **Plugins** in the app's menu.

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
