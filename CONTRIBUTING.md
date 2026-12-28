# Contributing

## What you can do

- **Use it**: run, change, share and sell it under the [MIT licence](LICENSE). Keep the licence text with it.
- **Report a problem or ask for a feature**: open an issue. Remove names, addresses and keys from logs first.
- **Send a change**: fork the repository and open a pull request. For a larger change open an issue first.
- **Report a security problem**: privately, as [SECURITY.md](SECURITY.md) describes, never in an issue.

Only the maintainers merge. The checks of a first pull request start after a maintainer allows them; a pull
request is merged when they are green and the change fits the project, or closed with the reason. What you
send is published under the same licence.

## Run the tests

```sh
cd backend && pip install -r requirements.txt
python3 -m pytest -q -p no:cacheprovider -n auto
```

HMedia refuses to start without HMC. The browser harnesses and the mock HMC are described in
[docs/development.md](docs/development.md).

## Make a change

- Every change moves `VERSION` by one position (`x.yy.z`: technology, feature, fix; the middle
  part always has two digits) and resets the ones below it.
- Add one plain line to `CHANGELOG.md`.
- Check with `vendor/hmkit/tools/version-check . origin/main`.
- Use invented data only: no real person, address, account or picture in a test, fixture or
  screenshot. Pictures in tests are made on the spot.
- Translations: interface strings are JSON files per language. Dates and times stay European in
  every language; `tools/locale-check` flags a US format.
- A test pins behaviour that can break again. Keep a test only if it checks something a person
  sees or does, a contract or security boundary, or a path in daily use.

To report a vulnerability, see [SECURITY.md](SECURITY.md).
