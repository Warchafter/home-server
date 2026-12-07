#!/usr/bin/env bash
# Step 3 of docs/media-drive.md: partition and format the HC510 media drive.
#
# Finds the drive by model among USB disks, refuses unless there is exactly one
# match with nothing mounted, shows what it found, and only writes after you
# type ERASE. It can never select the NVMe: only /dev/disk/by-id/usb-* links
# whose disk model is the HGST are considered.
#
#   bash scripts/media-drive-format.sh
set -euo pipefail

MODEL=HUH721010ALE600

declare -A seen=()
DISK=""
for link in /dev/disk/by-id/usb-*; do
  [[ -e $link && $link != *-part* ]] || continue
  dev=$(readlink -f "$link")
  lsblk -dno MODEL "$dev" 2>/dev/null | grep -q "$MODEL" || continue
  [[ -n ${seen[$dev]:-} ]] && continue
  seen[$dev]=1
  DISK=$link
done

if (( ${#seen[@]} != 1 )); then
  echo "STOP: expected exactly one $MODEL on USB, found ${#seen[@]}. Nothing changed."
  exit 1
fi

dev=$(readlink -f "$DISK")
if [[ -n $(lsblk -no MOUNTPOINTS "$dev" | tr -d '[:space:]') ]]; then
  echo "STOP: something on $dev is mounted. Nothing changed."
  exit 1
fi

lsblk -o NAME,SIZE,MODEL,SERIAL,TRAN,MOUNTPOINTS "$dev"
echo
echo "This ERASES $dev"
echo "  ($DISK)"
read -r -p "Type ERASE to continue, anything else cancels: " answer
if [[ $answer != ERASE ]]; then
  echo "Cancelled. Nothing changed."
  exit 1
fi

sudo parted -s "$DISK" mklabel gpt mkpart media ext4 1MiB 100%
sudo udevadm settle
# -m 0: no 5% root reserve (~500 GB). largefile: fewer inodes, suits video.
# If mkfs asks "Proceed anyway?", that's a leftover signature: answer y.
sudo mkfs.ext4 -L media -m 0 -T largefile "$DISK-part1"
echo
sudo blkid "$DISK-part1"
echo
echo "Done. For step 4: DISK=$DISK"
