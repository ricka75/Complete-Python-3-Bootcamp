# Media Share

Share original-quality photos and videos between Android and iPhone over Wi-Fi.
Both phones use their browser; there is nothing to install on the iPhone.

## Start

On a computer with Python 3.8+:

    python3 share.py

Or on the Android phone itself, in [Termux](https://termux.dev):

    pkg install python
    python share.py

Keep `share.py` and `index.html` in the same folder. Open the printed link on
both phones while they are on the same Wi-Fi. If it does not open, allow Python
through the computer's firewall and avoid guest Wi-Fi, which often blocks
devices from reaching each other.

## Quality

The app stores and returns files byte for byte. A phone's own photo picker can
convert or compress a file *before* the app receives it. On iPhone, choose the
current/original format in the picker's Options, or send from the Files app.
Android's picker may remove location data.

HEIC photos may not preview on Android, but they still save unchanged.

## Privacy

Anyone with the link can view, add and delete files. A new key is made at every
start. Traffic is plain HTTP, so use a trusted Wi-Fi network and do not expose
the port to the internet. Files remain in `shared/` until deleted.

## Test

    python3 -m unittest
