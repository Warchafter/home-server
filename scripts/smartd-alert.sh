#!/bin/sh
# smartd -M exec hook: forwards SMART warnings (failing health, new bad/pending
# sectors, failed self-tests, over-temperature) to Telegram/Discord through
# alert-check.py --send. See docs/media-drive.md §6.
#
# smartd runs this as root. Install a root-owned COPY (not a symlink into the
# repo, which the normal user can edit):
#   sudo install -o root -g root -m 0755 scripts/smartd-alert.sh /usr/local/sbin/smartd-alert
# and it drops to the normal user before running anything from the repo.
#
# smartd runs hooks with a minimal PATH that lacks /usr/sbin (where runuser
# lives), so set PATH and call runuser by absolute path.
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
export PATH
#
# smartd's message starts with "Device: <the long by-id path> [SAT], ", which
# says nothing useful in a chat; strip it and name the drive.
case ${SMARTD_DEVICE:-} in
    /dev/nvme*) DRIVE="System SSD" ;;
    *) DRIVE="Media HDD" ;;
esac
MSG=${SMARTD_MESSAGE:-${SMARTD_FAILTYPE:-unknown} warning, no details}
MSG=${MSG#Device: *, }
exec /usr/sbin/runuser -u wachacha -- /usr/bin/python3 /home/wachacha/home-server/scripts/alert-check.py \
    --send "$DRIVE: $MSG — sudo smartctl -a ${SMARTD_DEVICE:-/dev/sda}"
