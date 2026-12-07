# Media drive (10 TB HDD over USB)

The HGST Ultrastar HC510 10 TB (HUH721010ALE600, refurbished, ~65k hours,
2-year seller warranty, 30-day returns) sits in a USB 3 enclosure with UASP
and its own 12 V power adapter. It is mounted **at `/srv/media` itself**, so
`MEDIA_PATH` and every stack file stay as they are. The containers that use it
only need a `docker stop` / `docker start`, and nothing is recreated. That
matters until upgrade Wave 3 is done (docs/upgrade-2026-11.md).

| Step | When |
|---|---|
| 1–2. Identify + SMART checks, long self-test | The day it arrives. Nothing is written to the drive. Problems go back to the seller within 30 days |
| 3. Format | After step 2 passes |
| 4. Move `/srv/media` onto it | Same day or later. About an hour of media downtime |
| 5. USB power settings | Right after 4 |
| 6. SMART alerts to Telegram | Right after 4 |
| 7. Delete the old copy | A week later |

Plug the enclosure's power adapter into the UPS's **battery** outlets, next to
the server. If the server stays up while the drive loses power, that's worse
than both going down together.

---

## 1. Identify the drive

Plug it in, then:

**[ RUN ON ]  [ home server ]  [ host ]  [ READ-ONLY ]**
```bash
lsblk -o NAME,SIZE,MODEL,SERIAL,TRAN
lsusb -t | grep -i 'mass storage'
ls -l /dev/disk/by-id/ | grep -v part
```
- `lsblk`: a `9.1T` disk with `TRAN` = `usb` (e.g. `sda`). The NVMe
  (`nvme0n1`) is the boot disk, so never use that one.
- `lsusb -t`: the enclosure's line should say **`Driver=uas`**. `usb-storage`
  works but is slower and less reliable; return the enclosure if it says that.
- `by-id`: the name pointing at that disk, e.g. `usb-ORICO_..._XXXX-0:0`.
  Everything below uses it instead of `/dev/sdX`, because sdX letters can
  change between boots.

Set it for this shell session (and again in every new session):

**[ RUN ON ]  [ home server ]  [ host ]  [ READ-ONLY ]**
```bash
DISK=/dev/disk/by-id/usb-REPLACE_WITH_THE_NAME_FROM_ABOVE
readlink -f "$DISK"; cat /sys/block/$(basename "$(readlink -f "$DISK")")/queue/logical_block_size
```
Should print the `/dev/sdX` you found and `512`. The drive is 512e, so that's
expected.

## 2. SMART checks (inside the 30-day return window)

**[ RUN ON ]  [ home server ]  [ host ]  [ WRITES ]**
```bash
sudo apt install -y --no-install-recommends smartmontools tmux
```
Installs smartmontools, which also starts smartd (§6 configures it), and tmux
for the long self-test below. Use the apt tmux, not the snap (which wants
`--classic`).
`--no-install-recommends` skips the mail stack (bsd-mailx → postfix and its
setup prompt); alerts go through `smartd-alert` to Telegram, not email.

**[ RUN ON ]  [ home server ]  [ host ]  [ READ-ONLY ]**
```bash
sudo smartctl -i -H -A -d sat "$DISK"
sudo smartctl -l error -d sat "$DISK"
```

| Check | Expect | Send it back if |
|---|---|---|
| Model / serial | HUH721010ALE600, serial matches the label | different drive |
| `SMART overall-health` | `PASSED` | anything else |
| `9 Power_On_Hours` | ~65,000 | wildly different from the listing |
| `5 Reallocated_Sector_Ct` | 0 | > 0 |
| `196 Reallocated_Event_Count` | 0 | > 0 |
| `197 Current_Pending_Sector` | 0 | > 0 |
| `198 Offline_Uncorrectable` | 0 | > 0 |
| `199 UDMA_CRC_Error_Count` | 0 or small | climbing (that's usually the cable or enclosure, not the drive) |
| `194 Temperature_Celsius` | < 45 | |
| Error log | `No Errors Logged` | errors listed |

Then the full surface test. It runs inside the drive and takes about
**17–20 hours** (smartctl prints its own estimate). Some USB enclosures put the
drive to sleep mid-test, so keep polling it from a `tmux` session:

**[ RUN ON ]  [ home server ]  [ host ]  [ READ-ONLY ]**
```bash
sudo smartctl -t long -d sat "$DISK"
tmux new -s smart
```
Inside tmux (a new shell, so set `DISK` again):
```bash
DISK=/dev/disk/by-id/usb-REPLACE_WITH_THE_NAME_FROM_ABOVE
sudo watch -n 300 "smartctl -c -d sat $DISK | grep -A1 'Self-test execution'"
```
(The test only reads; it doesn't change any data. Detach with `Ctrl-b d`,
reattach with `tmux attach -t smart`.) When it reaches 0% remaining:

**[ RUN ON ]  [ home server ]  [ host ]  [ READ-ONLY ]**
```bash
sudo smartctl -l selftest -d sat "$DISK"
sudo smartctl -A -d sat "$DISK" | grep -E '^ *(5|196|197|198|199) '
```
- `Completed without error` and the counters still 0 mean the drive passes.
- `Completed: read failure` or new pending/reallocated sectors mean you return it.
- `Interrupted` or `Aborted by host` mean the enclosure slept, so run it again.
  If it keeps being interrupted, read the whole disk instead (~12 h), then
  check the counters again:
  `sudo dd if="$DISK" of=/dev/null bs=16M status=progress`

## 3. Format

**[ RUN ON ]  [ home server ]  [ host ]  [ WRITES ]**
```bash
if lsblk -dno MODEL "$(readlink -f "$DISK")" | grep -q 'HUH721010ALE600' \
   && [ -z "$(lsblk -no MOUNTPOINTS "$(readlink -f "$DISK")" | tr -d '[:space:]')" ]; then
  echo "OK: $(readlink -f "$DISK") is the HGST, nothing on it mounted"
  sudo parted -s "$DISK" mklabel gpt mkpart media ext4 1MiB 100% \
    && sudo udevadm settle \
    && sudo mkfs.ext4 -L media -m 0 -T largefile "$DISK-part1" \
    && sudo blkid "$DISK-part1"
else
  echo "STOP: DISK is not the HGST or something on it is mounted. Nothing changed."
fi
```
Erases the new drive and creates one ext4 filesystem on it. The `if` refuses
to touch anything unless `$DISK` resolves to the HGST with nothing mounted, so
a wrong or unset `$DISK` can never reach the NVMe. If mkfs asks
`contains a ... file system ... Proceed anyway? (y,N)`, that's a leftover
signature from the drive's previous life: answer `y` (the `if` already
confirmed it's the HGST).
`-m 0` skips ext4's 5% root reserve, which would waste 500 GB on a media
disk. `largefile` means fewer inodes, which suits big video files and still
leaves millions. Note the `UUID="…"` from `blkid` for step 4.

For a few hours after the first mount, `ext4lazyinit` finishes initialising
the disk in the background. That's normal.

## 4. Move `/srv/media` onto it

Optional first: clear leftovers in `downloads/incomplete` so they don't get copied.

**4a. Bulk copy while everything keeps running** (~20–30 min for ~200 GB):

**[ RUN ON ]  [ home server ]  [ host ]  [ WRITES ]**
```bash
sudo du -sh /srv/media
sudo mkdir -p /mnt/newmedia
sudo mount -o noexec,nosuid,nodev,noatime "$DISK-part1" /mnt/newmedia
sudo rsync -aHAX --info=progress2 /srv/media/ /mnt/newmedia/
```
Copies the library to the new drive; the old copy is untouched.
`-H` keeps hardlinks (downloads ↔ library), so seeding torrents don't use
the space twice.

**4b. Stop the containers that use `/srv/media`** (downtime starts):

**[ RUN ON ]  [ home server ]  [ docker ]  [ WRITES ]**
```bash
docker ps --format '{{.Names}}' | xargs docker inspect --format '{{.Name}}{{range .Mounts}} {{.Source}}{{end}}' \
  | awk '/ \/srv\/media/ {print substr($1,2)}' | tee ~/media-containers.txt
docker stop $(cat ~/media-containers.txt)
```
Stops those containers (Sonarr, Radarr, Bazarr, qBittorrent, Jellyfin,
Kavita, Calibre-Web, Storyteller, Syncthing, Cleanuparr, MCP, Backrest…) and
saves their names. `docker stop` only stops them; nothing is recreated or
upgraded.

**4c. Final sync, then check hardlinks survived:**

**[ RUN ON ]  [ home server ]  [ host ]  [ WRITES ]**
```bash
sudo rsync -aHAX --delete --exclude=/lost+found --info=progress2 /srv/media/ /mnt/newmedia/
sudo find /srv/media    -xdev -type f -links +1 | wc -l
sudo find /mnt/newmedia -xdev -type f -links +1 | wc -l
sudo du -sh /srv/media /mnt/newmedia
```
Copies the last changes. The two counts should match, and the sizes roughly
match. Stop here if they don't. `--exclude=/lost+found` stops `--delete` from
removing ext4's own `lost+found` on the new drive (it isn't in the source).
`/mnt/newmedia` must still be mounted from 4a; after a reboot or in a new
shell, set `DISK` and mount it again first.

**4d. Swap: old folder aside, drive mounted at `/srv/media`:**

**[ RUN ON ]  [ home server ]  [ host ]  [ WRITES ]**
```bash
sudo umount /mnt/newmedia
sudo mv /srv/media /srv/media.old
sudo mkdir /srv/media
sudo chattr +i /srv/media
echo "UUID=PASTE_UUID_FROM_STEP_3 /srv/media ext4 noexec,nosuid,nodev,noatime,nofail,x-systemd.device-timeout=30s 0 2" | sudo tee -a /etc/fstab
sudo findmnt --verify
sudo systemctl daemon-reload
sudo mount /srv/media
findmnt /srv/media && ls /srv/media
```
Renames the old folder, adds the drive to `/etc/fstab` and mounts it.
- `chattr +i` makes the **empty** folder under the mountpoint read-only. If
  the drive is ever missing, apps then fail loudly instead of quietly filling
  the NVMe. `alert-check` also reports it as not mounted.
- `nofail` lets the server still boot without the drive.
- `noexec,nosuid,nodev`: nothing on the media drive can be run as a
  program. That's the fake-release protection (docs/security-hardening.md §7).
- `findmnt --verify` must print no errors before you go on.

**4e. Make Docker wait for the drive at boot:**

**[ RUN ON ]  [ home server ]  [ host ]  [ WRITES ]**
```bash
sudo mkdir -p /etc/systemd/system/docker.service.d
printf '[Unit]\nWants=srv-media.mount\nAfter=srv-media.mount\n' | sudo tee /etc/systemd/system/docker.service.d/media-drive.conf
sudo systemctl daemon-reload
```
Adds a systemd drop-in so Docker starts after the drive is mounted. If the
drive is missing, Docker waits at most 30 s and starts anyway. No restart is
needed now; it applies from the next boot.

**4f. Start the containers again** (downtime ends):

**[ RUN ON ]  [ home server ]  [ docker ]  [ WRITES ]**
```bash
docker start $(cat ~/media-containers.txt)
```
Starts the same containers. They now see the HDD at the same path.

Check: Jellyfin plays something; Sonarr/Radarr show no missing files
(*System → Status* / *Wanted*); `python3 ~/home-server/scripts/alert-check.py --print`
lists no media-mount problem.

**Rollback** (any time before step 7):
```bash
docker stop $(cat ~/media-containers.txt)
sudo umount /srv/media && sudo chattr -i /srv/media && sudo rmdir /srv/media
sudo mv /srv/media.old /srv/media
sudo sed -i '\# /srv/media ext4 #d' /etc/fstab && sudo rm /etc/systemd/system/docker.service.d/media-drive.conf && sudo systemctl daemon-reload
docker start $(cat ~/media-containers.txt)
```

## 5. USB power settings

**[ RUN ON ]  [ home server ]  [ host ]  [ READ-ONLY ]**
```bash
for d in /sys/bus/usb/devices/*/; do [ -f "$d/idVendor" ] && printf '%s %s:%s %s power=%s\n' "$(basename "$d")" "$(cat "$d/idVendor")" "$(cat "$d/idProduct")" "$(cat "$d/product" 2>/dev/null)" "$(cat "$d/power/control")"; done
```
Find the enclosure's line. If it says `power=on`, you're done. If it says
`power=auto`, Linux may suspend it and the drive drops off. Fix it with that
line's `VVVV:PPPP` and device id (e.g. `2-1`):

**[ RUN ON ]  [ home server ]  [ host ]  [ WRITES ]**
```bash
echo 'ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="VVVV", ATTR{idProduct}=="PPPP", ATTR{power/control}="on"' | sudo tee /etc/udev/rules.d/50-media-drive-no-autosuspend.rules
echo on | sudo tee /sys/bus/usb/devices/2-1/power/control
```
Turns off USB autosuspend for the enclosure, now and on every boot.

Many enclosures also spin the drive down after ~10 minutes idle. That's
harmless; the first play after a quiet spell just waits a few seconds for
spin-up.

## 6. SMART alerts to Telegram

smartd checks the drive every 30 minutes, runs a short self-test daily and a
long one monthly. Warnings (health, new bad or pending sectors, failed
tests, over 55 °C) go to the same Telegram bot through `alert-check.py --send`.

**[ RUN ON ]  [ home server ]  [ host ]  [ WRITES ]**
```bash
cd ~/home-server && git pull
sudo install -o root -g root -m 0755 scripts/smartd-alert.sh /usr/local/sbin/smartd-alert
sudo sed -i 's/^DEVICESCAN/#DEVICESCAN/' /etc/smartd.conf
echo "$DISK -d sat -a -o on -S on -n standby,10,q -s (S/../.././02|L/../01/./03) -W 4,50,55 -m <nomailer> -M exec /usr/local/sbin/smartd-alert -M test" | sudo tee -a /etc/smartd.conf
sudo systemctl restart smartmontools
```
Installs the hook as a root-owned copy, swaps smartd's default "scan and
email root" line for one that watches the media drive, and restarts smartd.
`-M test` sends one test message now. You should get a
`💽 … SMART EmailTest …` message on Telegram. Then remove the test flag:

**[ RUN ON ]  [ home server ]  [ host ]  [ WRITES ]**
```bash
sudo sed -i 's/ -M test$//' /etc/smartd.conf
sudo systemctl restart smartmontools
```
Stops the test message from repeating on every smartd restart.

The hook runs as root but drops to `wachacha` before running anything from
the repo. That's why it's a copy in `/usr/local/sbin` and not a link into
`~/home-server`, which the normal user can edit.

## 7. Delete the old copy (a week later)

**[ RUN ON ]  [ home server ]  [ host ]  [ WRITES ]**
```bash
findmnt /srv/media && sudo rm -rf /srv/media.old
```
Frees the old copy's space on the NVMe. `findmnt` guards against deleting
anything while the drive isn't mounted.

## Later

- **Local backup copy (3-2-1):** a second Backrest repository on this drive,
  e.g. `/srv/media/.backrest`. See docs/backups.md "Later: a local copy".
- **Warranty claims:** keep the ServerPartDeals order email. The warranty
  runs 2 years from delivery, so until about December 2028.
