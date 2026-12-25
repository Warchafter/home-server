// Tiles follow the address the dashboard was opened with.
//
// services.yaml can only hold one address per tile (SERVER_IP, the LAN one),
// which is unreachable away from home. This swaps that address for the one in
// the address bar: opened at 192.168.0.117, tiles go there; opened at the
// Tailscale IP or MagicDNS name, tiles go there instead. Ports stay the same.
//
// Only private LAN addresses are swapped, so named links (Vaultwarden's ts.net
// URL, bookmarks, Tailscale's admin page) are left alone.
(() => {
  const LAN = /^(192\.168\.|10\.|172\.(1[6-9]|2\d|3[01])\.)[\d.]+$/;

  const follow = (href) => {
    let url;
    try {
      url = new URL(href, location.href);
    } catch {
      return href;
    }
    if (!LAN.test(url.hostname) || url.hostname === location.hostname) return href;
    url.hostname = location.hostname;
    return url.href;
  };

  // Fix a link as it's hovered, focused or pressed rather than once at load:
  // Homepage redraws its tiles, and this catches ones drawn later too.
  const fix = (event) => {
    const link = event.target.closest?.("a[href]");
    if (!link) return;
    const href = follow(link.href);
    if (href !== link.href) link.href = href;
  };
  for (const type of ["pointerover", "pointerdown", "focusin", "click", "auxclick", "contextmenu"]) {
    document.addEventListener(type, fix, true);
  }

  // Quick search (just start typing) opens results with window.open.
  const open = window.open.bind(window);
  window.open = (url, ...rest) => open(url ? follow(String(url)) : url, ...rest);
})();
