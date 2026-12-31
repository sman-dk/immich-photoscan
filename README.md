# immich-photoscan

**Workflow oriented photoscanner for Immich - Scan, crop & adjust and easily add Immich persons, geolocation etc. before uploading to Immich**

1. **Scan and prepare.** You put the photos on the scanner. They are found, cropped and straightened for you, and you adjust the colours.
2. **Review.** E.g. your parents or grandparents open a simple page in the browser and see one photo at a time, and add who, where and when. There is nothing about scanning on the page, and crop and colours are locked, so they cannot be changed by accident.
3. **Upload.** You send the finished photos to [Immich](https://immich.app), with dates, places, people and tags in the right fields.

![A photo being reviewed, with date, description, place and named faces](docs/review.jpg)

> This is an unofficial Immich tool. It is not affiliated with or endorsed by the Immich project.

**[Read the user guide](docs/USER_GUIDE.md)** · **[Install](#install-or-update)**

## Made for adding what people remember

- **Rough dates are fine.** "1984", "July 1984" or "circa 1979" is enough. The text goes in the description and a real timestamp in the metadata, so photos sort correctly.
- **Names by clicking faces.** Faces are found automatically. Click one, type two letters and choose. The people come from your Immich server, and anyone not born when the photo was taken is listed last.
- **Places with your own names**, such as "Grandma's house", picked on a map once and reused with one click.
- **Recent choices as buttons.** The last dates, places and people are always one click away, because photos from the same album belong together.
- **Batches.** Photos from one album can share date, place, people, tags and Immich album, so only the differences have to be added.
- **Everything is saved as you go**, and *Approve and next* moves on to the next photo.
- **Five languages:** English, Danish, German, French and Spanish.

## And for scanning

- **Several photos per scan.** Put as many on the glass as you like.
- **Colours.** One slider removes fading and colour casts, with a large live preview and 1:1 zoom.
- **Originals are kept.** The raw scan is never changed, and crops and colours can be edited later.
- **Duplicates.** You are warned if a photo looks like one you already have, even if it is rotated.
- **Later edits** update the photo that is already in Immich.

![Three photos found on one scan](docs/scan.jpg)

![The same photo as scanned, and with the Auto slider at 75](docs/before-after.jpg)

### Is this the right tool for you?

Other projects also scan several photos at once and send them to Immich. [immich-scanner](https://github.com/zhitko/immich-scanner) is a good choice if you mainly want to restore photos: it has scratch repair, noise removal and AI enlargement, and runs in Docker. Choose immich-photoscan if the most important thing is to get names, places and dates added while someone still remembers them.

## Requirements

- Debian or Ubuntu with systemd and Python 3.10 or newer. It is developed and tested on Ubuntu. Debian uses the same packages, and other distributions are not supported by the installer.
- A scanner that works with [SANE](http://www.sane-project.org/sane-supported-devices.html). `scanimage -L` must list it. Used so far with a Fujitsu fi-6230Z and a Canon CanoScan 8000F.
- An Immich server. Tested with version 4.0.1. You can scan and edit without one.

## Install or update

Download the [latest installer](../../releases/latest/download/immich-photoscan-installer.sh), and run it as your own user:

```bash
curl -fLO https://github.com/sman-dk/immich-photoscan/releases/latest/download/immich-photoscan-installer.sh
bash immich-photoscan-installer.sh
```

It asks for your sudo password, installs the packages it needs, and starts a service. At the end it prints the address and, the first time, the password.

Run the same two commands to update. Settings and photos are kept, and if the new version does not start, the previous one is restored.

### Connect to Immich

In Immich, open **Account Settings → API Keys** and create a key with these permissions:

`asset.upload`, `asset.read`, `asset.update`, `asset.delete`, `asset.copy`, `album.read`, `album.create`, `albumAsset.create`, `albumAsset.delete`, `tag.create`, `tag.asset`, `person.read`, `person.create`, `person.update`, `face.read`, `face.create`, `face.update`, `face.delete`

`asset.delete` is only used to move an old version to Immich's trash when you upload an edited one.

Put the address and the key in the settings file, and restart:

```bash
sudo vim /opt/immich-photoscan/.env      # IMMICH_URL and IMMICH_API_KEY
sudo systemctl restart immich-photoscan
```

## Using it

The **[user guide](docs/USER_GUIDE.md)** goes through all four pages with pictures.

### Tags

Default tags for uploads are set under Settings. `{date}` becomes the day of upload and `{batch}` the name of the batch.

### Language

Settings has two choices: the language of the app, and the language of the text it writes to Immich, such as "June 1984" and `People/…`. Changing the second marks uploaded photos as changed until you upload them again.

## Your data

Everything is stored on your own computer, in the folder set by `PHOTOSCAN_DATA`. For a new installation that is `~/immich-photoscan-data`.

| Folder or file | Contents |
|---|---|
| `raw/` | Original scans, compressed without loss |
| `export/` | Finished JPEG files with metadata, and XMP files |
| `fotoscan.db` | All details, crops and upload status |
| `backup/` | Daily copies of the database for the last week |
| `cache/`, `tmp/` | Can be deleted at any time |

Back up `raw/` and `fotoscan.db`.

**What leaves your computer:** finished photos go to your own Immich server. Map tiles and place searches come from OpenStreetMap's servers, which see the map area and the words you search for, never your photos.

**Security:** the app is made for a trusted home network. It uses plain HTTP and one shared password. Do not open it to the internet without a reverse proxy with HTTPS in front.

## Settings file

`/opt/immich-photoscan/.env`. Restart the service after changes.

| Name | Meaning |
|---|---|
| `PHOTOSCAN_HOST` | `0.0.0.0` for the local network, `127.0.0.1` for this computer only |
| `PHOTOSCAN_PORT` | Default `8090` |
| `PHOTOSCAN_PASSWORD` | Required unless the host is `127.0.0.1` |
| `PHOTOSCAN_DATA` | Folder for photos and database, as a full path |
| `PHOTOSCAN_TIMEZONE` | For example `Europe/Berlin`. Empty uses the computer's own |
| `PHOTOSCAN_JPEG_QUALITY` | Default `95` |
| `PHOTOSCAN_DEMO` | `1` adds a simulated scanner |
| `NOMINATIM_URL` | Address of your own Nominatim server, or `off` for no place search |

Names that start with `FOTOSCAN_`, used before version 18, still work.

The place search uses OpenStreetMap's public server, whose [limits](https://operations.osmfoundation.org/policies/nominatim/) are shared by everyone who uses this app. Answers are therefore cached. Set `NOMINATIM_URL` if you run your own server.

## Troubleshooting

```bash
journalctl -u immich-photoscan -e                   # log
scanimage -L                                        # is the scanner found?
sudo -u "$USER" -g scanner scanimage -L             # with the same group as the service
```

- **Photos become one frame:** leave about 1 cm between them, or use *Split*.
- **Pale photos on a white lid:** put a sheet of black card behind them.
- **The scan is upside down:** turn on *Turn 180°* for the scanner under Settings.

## Uninstall

```bash
sudo systemctl disable --now immich-photoscan
sudo rm -r /etc/systemd/system/immich-photoscan.service /opt/immich-photoscan
sudo systemctl daemon-reload
```

Your photos and database stay in the data folder.

## Development

Python with FastAPI, OpenCV and SQLite. The interface is plain JavaScript without a build step.

```bash
sudo apt install sane-utils libimage-exiftool-perl python3-venv
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt pytest scikit-image
PHOTOSCAN_DEMO=1 .venv/bin/python -m immich_photoscan   # http://127.0.0.1:8090
.venv/bin/python -m pytest
```

**Translations** are in `immich_photoscan/static/locales`, with the English text as the key. To add a language, copy one of the files, translate the values, and add the language in `i18n.py` and in the two language fields of `Settings` in `app.py`. A test checks that nothing is missing. The first translations have not been checked by native speakers, so corrections are welcome.

**Releases:** change the version in `immich_photoscan/__init__.py`, and push a tag with the same number, such as `v18`. GitHub then builds the installer and attaches it to a new release. `bash packaging/build.sh` builds it locally.

## License

[GPL-3.0-or-later](LICENSE). Third-party components are listed in [THIRD_PARTY.md](THIRD_PARTY.md).
