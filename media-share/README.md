# Media Share

Share original-quality photos and videos between Android and iPhone, on the
same Wi-Fi or over the internet.
Both phones use their browser; there is nothing to install on the iPhone.

## Same Wi-Fi

On a computer with Python 3.8+:

    python3 share.py

Or on the Android phone itself, in [Termux](https://termux.dev):

    pkg install python
    python share.py

Keep `share.py` and `index.html` in the same folder. Open the printed link on
both phones while they are on the same Wi-Fi. If it does not open, allow Python
through the computer's firewall and avoid guest Wi-Fi, which often blocks
devices from reaching each other.

## Anywhere (over the internet)

Install Cloudflare's free `cloudflared` tool once on the device that runs
`share.py` ([downloads](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/downloads/)).
No account or router change is needed. Then run:

    python3 share.py --online

Send the printed `https://` link to the other phone privately. Notes:

- The device running `share.py` must stay on, awake and online.
- The link changes at every start and stops working when you press Ctrl+C.
- Interrupted uploads retry by themselves; large files go in 8 MB pieces.
- Photos over 1 MB show no preview online, to save mobile data.
- Cloudflare describes these
  [quick tunnels](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/trycloudflare/)
  as for testing, with no uptime guarantee. They do not start if a
  `config.yaml` exists in your `.cloudflared` folder.

## Quality

The app stores and returns files byte for byte. A phone's own photo picker can
convert or compress a file *before* the app receives it. On iPhone, choose the
current/original format in the picker's Options, or send from the Files app.
Android's picker may remove location data.

HEIC photos may not preview on Android, but they still save unchanged.

## Privacy

Anyone with the link can view, add and delete files. A new key is made at every
start. Files remain in `shared/` until deleted.

- Same Wi-Fi: traffic is plain HTTP, so use a trusted network and do not expose
  the port to the internet.
- Online: traffic is encrypted between the phones and Cloudflare, and between
  Cloudflare and your device. It is not end-to-end encrypted: it passes through
  Cloudflare, which could technically read it.

## Test

    python3 -m unittest
