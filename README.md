# PhoneBox Homelab

A Homelab page for [PhoneBox](https://github.com/ersinkoc/phonebox), fed by a small script on a Linux server
(a Raspberry Pi or any box on your network). Every minute it pushes the server's state to the panel:

- a status line: **✓ All good**, or the problems (a stopped container, a monitor down, an old backup, a full disk,
  a hot CPU, Jellyfin or Pi-hole not answering)
- the machine: temperature, CPU, RAM, disk, uptime
- **Sonarr / Radarr**: downloads in progress with progress and time left, the latest imports with posters
  (consecutive episodes of a series grouped), and what comes out in the next 7 days
- **Jellyfin**: whether it answers and how many streams are playing
- **Uptime Kuma**: every monitor as a green / red dot, the names of the ones that are down
- **Pi-hole**: share of blocked queries, whether blocking is on
- **Docker**: running / total containers, the names of the stopped ones
- **backups**: age of the newest file in your backup folders
- notifications on the panel: a monitor going down (with sound, wakes the night screen) and back up, a backup older
  than a day, and (opt-in) every new import
- opt-in, separate: **free games** of the week on the Epic Games Store and your **Steam wishlist** on sale, as a list
  for a *Pushed value* widget, with a toast for each new one

Each service is optional: leave it out of the config and its box is not shown.
It only reads: it never restarts, changes or deletes anything on the server or in your services.

The script is one Python file, standard library only (Python 3.8+). It runs on the server, not on the PC.

## How it talks to PhoneBox

The script uses PhoneBox's [webhook endpoints](https://github.com/ersinkoc/phonebox/blob/main/docs/GUIDE.md#webhooks)
on the agent's Wi-Fi port: `POST https://<pc>:8766/api/push/<key>` and `/api/notify`, with the **webhook key** as
`Authorization: Bearer`. That key opens only the webhook endpoints, never the phone API.

The agent's certificate is self-signed, so the script does not trust a CA: it **pins the certificate by its SHA-256**.
On every connection it reads the certificate the PC presents and closes the connection, before sending the key or any
data, if it is not the pinned one.

A Custom HTML widget (`homelab-widget.html`) draws the page from the `homelab` push. It is built with `textContent`
only: nothing that comes from your services is parsed as HTML.

## Install

### 1. On the PC (PhoneBox)

1. PhoneBox settings (`http://127.0.0.1:8765`) › **Wi-Fi**: turn it on and copy the **webhook key**.
2. Add the page. Either run, on the PC:
   ```sh
   python add_page.py
   ```
   which adds a **Homelab** page as the last page (it saves the current settings to `settings-backup-<time>.json`
   first), or add it by hand: a new page with one **Custom HTML** widget, 12 × 6, *transparent*, with the content of
   `homelab-widget.html`. By hand, also fill `NAV` at the top of the script part with the ids of the pages before and
   after it, if you want a sideways swipe to turn the page.
3. Optional: a **Pushed value** widget with key `homelab-status` on Home (a one-line status), and one with key
   `game-deals`, list style, if you turn the deals on.

### 2. On the server

```sh
mkdir -p ~/phonebox-homelab ~/.config
cp phonebox_homelab.py ~/phonebox-homelab/
cp config.example.env ~/.config/phonebox-homelab.env
chmod 600 ~/.config/phonebox-homelab.env
nano ~/.config/phonebox-homelab.env          # PB_URL, PB_TOKEN, then the services you have
```

### 3. Pinning the certificate

Get the SHA-256 of the PhoneBox certificate **on the PC itself** (so nobody on the network can stand in between), in
PowerShell:

```powershell
$c = New-Object Net.Sockets.TcpClient('127.0.0.1', 8766); $s = New-Object Net.Security.SslStream($c.GetStream(), $false, { $true }); $s.AuthenticateAsClient('phonebox'); ([Security.Cryptography.SHA256]::Create().ComputeHash($s.RemoteCertificate.GetRawCertData()) | ForEach-Object { $_.ToString('x2') }) -join ''; $c.Close()
```

Then on the server:

```sh
python3 ~/phonebox-homelab/phonebox_homelab.py --fingerprint
```

prints what the server sees at `PB_URL`. If the two match, put the value in `PB_FINGERPRINT`. If they don't, something
on the network answers in place of your PC: don't pin it. If PhoneBox makes a new certificate (after re-pairing, for
example), the script stops sending until you pin the new one.

### 4. Try it, then schedule it

```sh
python3 ~/phonebox-homelab/phonebox_homelab.py --dry-run     # prints the payloads, sends nothing, changes no state
python3 ~/phonebox-homelab/phonebox_homelab.py               # one real push: the page should fill in
crontab -e
```

and add:

```
* * * * * /usr/bin/python3 $HOME/phonebox-homelab/phonebox_homelab.py >> $HOME/.cache/phonebox-homelab.log 2>&1
```

The log has one line per failing part (`sonarr: URLError: ...`), never keys or tokens. Slow parts are cached in
`~/.cache/phonebox-homelab/` (Sonarr / Radarr and Uptime Kuma 1 minute, Pi-hole 5 minutes, deals 3 hours).

### Service notes

| Service | Setting | Notes |
|---|---|---|
| Docker | `DOCKER=1` | Runs `docker ps -a` (read-only). The cron user must be in the `docker` group, which is root-equivalent on that machine: leave `DOCKER=0` if you don't want that. |
| Jellyfin | `JELLYFIN_URL`, `JELLYFIN_API_KEY` | `GET /Sessions`: counts the sessions that are playing. |
| Sonarr / Radarr | `SONARR_URL`, `SONARR_API_KEY`, `RADARR_*` | `GET /api/v3/queue`, `/history`, `/calendar`. |
| Pi-hole v6 | `PIHOLE_URL`, `PIHOLE_PASSWORD` | `GET /api/stats/summary`, `/api/dns/blocking`. Use an **app password**; the session is closed again every run. |
| Uptime Kuma | `KUMA_URL`, `KUMA_API_KEY` | `GET /metrics` with an API key (Settings › API Keys). Monitor names come from there. |
| Backups | `BACKUP_DIRS`, `BACKUP_SUFFIX` | Only the files' modification times are read. |

## Privacy: what leaves the machine

The script has no telemetry and no server of its own. It sends **only what you configure**:

| Part | Where it connects | What is sent | Turn off |
|---|---|---|---|
| Push and notifications | Your PhoneBox PC, `PB_URL` (LAN), pinned TLS | The webhook key; the values on the page: host name or `HOST_LABEL`, machine numbers, container and monitor names, titles and episode numbers of your downloads and imports, poster addresses | Remove the cron line |
| Host metrics, backups | Nothing (local files) | — | `HOST_METRICS=0`, empty `BACKUP_DIRS` |
| Docker | Nothing (local `docker` CLI) | — | `DOCKER=0` |
| Jellyfin, Sonarr, Radarr, Pi-hole, Uptime Kuma | The URLs you set (normally on your LAN) | Their API key / password; read-only requests | Leave the URL empty |
| Posters (on the phone) | `image.tmdb.org`, `artworks.thetvdb.com` (whatever Sonarr / Radarr stored) | The phone loads the images; the address says which series or film it is | `POSTERS=0` |
| Image proxy (on the phone) | Off by default; only if you set `IMAGE_PROXY` in the widget | The poster addresses | Leave `IMAGE_PROXY` empty |
| Epic free games (opt-in) | `store-site-backend-static.ak.epicgames.com` | Your country code (`EPIC_COUNTRY`) | `EPIC_FREE_GAMES=0` |
| Steam wishlist (opt-in) | `api.steampowered.com`, `store.steampowered.com` | Your SteamID64, the app IDs on your wishlist, your store country | Empty `STEAM_ID` |

Every request carries the user agent `phonebox-homelab/<version>`.

## Changes to PhoneBox settings

The script itself changes no settings: it only sends pushed values (`homelab`, `homelab-status`, `game-deals`) and
notifications. `add_page.py`, if you run it, adds one page with id `homelab` and one Custom HTML widget, after saving
the current settings to `settings-backup-<time>.json`; `add_page.py --remove` takes that page away again. Turning on
Wi-Fi in PhoneBox, which the webhook port needs, is your own step.

## Uninstall

On the server:

```sh
crontab -e                                   # delete the phonebox_homelab.py line
rm -r ~/phonebox-homelab ~/.cache/phonebox-homelab ~/.cache/phonebox-homelab.log
rm ~/.config/phonebox-homelab.env
```

On the PC: `python add_page.py --remove` (or delete the Homelab page in the settings), delete the `homelab-status` /
`game-deals` widgets if you added them, and remove the pushed values (they survive restarts):

```sh
curl -X DELETE http://127.0.0.1:8765/api/push/homelab
curl -X DELETE http://127.0.0.1:8765/api/push/homelab-status
curl -X DELETE http://127.0.0.1:8765/api/push/game-deals
```

If you no longer push from any other machine, turn off Wi-Fi in PhoneBox or make a new webhook key.

## Not in this version

Buttons on the page that act on the server (pause Pi-hole, restart a container, start a search) are left out on
purpose: they need a PhoneBox shortcut that runs a command on the server over SSH, which is a decision for each user.
If they come later they will be off by default, with each action listed here.

## License

MIT, see [LICENSE](LICENSE). This is a community add-on, maintained by [@Rontaro](https://github.com/Rontaro): it is
not made or reviewed by the PhoneBox project. Problems and ideas go to this repository's issues.
