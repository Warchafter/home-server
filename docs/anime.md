# Anime: MyAnimeList ⇄ Sonarr ⇄ Jellyfin

MyAnimeList (MAL) is the list everything works from:

```
 Anime Recs (:8111)          MyAnimeList                 Sonarr                Jellyfin
 ranks each season  ──►  you mark Watching /  ──►  MAL import lists add  ──►  Anime library
 "Add to Sonarr" ─────────────────────────────►  series type Anime,           │
                         Plan to Watch              /media/anime               │
                              ▲                                                │
                              └──────────── Ani-Sync marks episodes watched ◄──┘
```

- **Anime Recs** ranks the previous, current and next season against your
  MAL history and explains each pick. Its button adds a show to Sonarr
  directly.
- **Sonarr's MyAnimeList import lists** add anything you put on MAL as
  *Watching* or *Plan to Watch*.
- **Ani-Sync** (Jellyfin plugin) updates MAL as you watch, so the list (and
  the recommendations) stay current.

Anime series go through Sonarr. Anime films go through Radarr or Seerr; Sonarr's
MAL import skips them, and Anime Recs links movies to Seerr instead.

Do the steps in order. Steps 1–3 are one-time setup the rest depends on.

## 1. A MyAnimeList API app

One MAL app serves both Ani-Sync and Anime Recs.

1. Go to https://myanimelist.net/apiconfig > **Create ID**.
2. App type **web**. Give it a real name and description (MAL staff review
   apps), and pick **non-commercial** and **hobbyist**.
3. **App Redirect URL:** `http://SERVER_IP:8093/AniSync/authCallback`
   (Jellyfin through Caddy). Ani-Sync needs this; Anime Recs doesn't.
4. Open the app and copy the **Client ID** and **Client Secret** into
   Vaultwarden.
   - The **Client ID** goes in the server's `.env` (step 4).
   - The **Client Secret** goes only into Ani-Sync's settings (step 6).
     Anime Recs never needs it.

## 2. The anime folder

The HDD must be mounted first, or the folder lands on the boot drive.

**[ RUN ON ]  [ home server ]  [ host ]  [ /srv/media ]  [ WRITES ]**
```
mountpoint /srv/media && sudo install -d -o 1000 -g 1000 /srv/media/anime
```
Creates `/srv/media/anime` owned by the container user (UID 1000); prints
"is not a mountpoint" and does nothing if the drive isn't mounted.

Sonarr and Jellyfin both see it as `/media/anime`.

## 3. Sonarr: root folder, quality profile, indexer

In Sonarr (`:8094`):

1. **Settings > Media Management > Root Folders > Add** → `/media/anime`.
2. **Settings > Profiles > Quality Profiles > +** named **Anime**:
   - Enable Bluray, WEBDL, WEBRip and HDTV at 1080p and 720p.
   - Upgrade until Bluray-1080p.
   - Optional: Profilarr's database has anime custom formats
     ("Anime Bluray Tier 1–5", "Anime WEB-DL Tier 1–2"). Score them per the
     [TRaSH anime guide](https://trash-guides.info/Sonarr/sonarr-setup-quality-profiles-anime/)
     to prefer well-known release groups. Profilarr has no ready-made anime
     profile, so this part is manual.
   - Anime Recs picks the first profile with "anime" in its name. Set
     `ANIME_QUALITY_PROFILE` in `.env` to use a different one.
3. Anime lives mostly on anime-specific trackers. In **Prowlarr** (`:8096`),
   add **Nyaa.si** (public). Prowlarr syncs it to Sonarr with the TV/Anime
   category (5070). Set its **Category** to **Anime - English-translated**:
   the default also returns French releases and raws without subtitles.

### Keeping it in English

Sonarr can't tell a French-subbed release from an English one by quality, so
custom formats do it. They score −10000 in the anime profiles, which means
"never grab":

- **French release**: VOSTFR, TRUEFRENCH and similar tags, plus the French
  groups on TRaSH's list. "MULTi" alone isn't matched, because good English
  releases use it too.
- **Anime raw (no subs)**: raw rips.
- **Hi10P (no GPU decoding)**: 10-bit H.264, common on older anime Blu-rays. The
  server's GPU can't decode it, so playing it on most devices would load the CPU.
  AV1 is blocked for the same reason; 10-bit x265 is fine. If an old show finds
  nothing at all, set this one's score to 0 and search again.

Two things about Sonarr that aren't obvious:

- **Quality beats format score.** The score only decides between releases of
  the same quality, or of qualities in the same group.
- **The score only guards grabbing, not importing.** A French Blu-ray that's
  already downloading still gets imported when it finishes, and on the *Anime*
  profile it replaces an English WEB copy, because Blu-ray ranks higher.

**Anime WEB-DL** is the profile for a show whose Blu-rays exist only in
French. WEB and Blu-ray 1080p share a group in it, so the format score
decides and an English WEB release beats, or later replaces, a French
Blu-ray. Move the show back to *Anime* when an English Blu-ray is out.

## 4. Deploy Anime Recs

Add to the server's `.env` (template in `.env.example`):

```
MAL_CLIENT_ID=<the Client ID from step 1>
MAL_USERNAME=<your MAL username>
```

`SONARR_API_KEY` is already there for Homepage and Command Center.

**[ RUN ON ]  [ home server ]  [ anime-recs + caddy ]  [ docker ]  [ WRITES ]**
```
cd ~/home-server && git pull
docker compose build anime-recs
docker compose up -d --no-deps anime-recs caddy
docker compose ps anime-recs caddy
```
Builds and starts the new container, and recreates Caddy so it publishes
port 8111. Caddy's restart drops every web UI for a second or two.

Open `http://SERVER_IP:8111`.
- The first run takes **about 5–10 minutes**. It pulls three season charts
  and every show's related entries at about 1 request/second, and the page
  shows progress.
- Results are cached in the `anime_recs_data` volume, so restarts show
  results immediately.
- It refreshes every 6 hours. The **Refresh** button forces a refresh, for
  example right after you update MAL.

**Reading a pick:**
- The red seal is the match score.
  - Filled and tilted means a strong match (75+).
  - A red ring means decent (55–74).
  - Grey means weak; these are hidden by default.
- On your own history, shows you gave a 10 average about 96, 9s about 88,
  and drops about 45.
- Each line under the title is a reason:
  - `+ Continues Dandadan (you gave it 10)`
  - `+ MAPPA: you average 8.6 over 19`
  - `− Ecchi · Romance: genres you tend to drop or rate low`

**What "Add to Sonarr" does:**
- It adds the series as type **Anime** under `/media/anime` with the anime
  profile, and Sonarr starts searching.
- For a new season of something you finished, it adds **only that season**
  ("Add S3 only").
- If the series is already in Sonarr, the button becomes "Monitor S3".
- Shows that aren't on TVDB yet (common for upcoming ones) can't be added
  until TVDB lists them.

## 5. Sonarr: MyAnimeList import lists

**Settings > Import Lists > + > MyAnimeList**. Make two, identical except
for List Status:

| Field | Value |
|---|---|
| Name | `MAL Watching` / `MAL Plan to Watch` |
| Enable Automatic Add | on |
| Search for Missing Episodes | on |
| Monitor | All Episodes |
| Root Folder | `/media/anime` |
| Quality Profile | Anime |
| Series Type | **Anime** |
| Season Folder | on |
| List Status | Watching / Plan to Watch |

Click **Authenticate with MyAnimeList**, sign in, then **Test** and
**Save**.

**Plan to Watch currently has 70 entries.** About 45 of them are series,
and they'll all be added and downloaded over the next few days. That's
roughly 1–2 TB, a guess based on about 1 GB per 1080p episode. The rest
are films and OVAs, which Sonarr skips or adds as specials. To stage it,
create the Watching list first and add Plan to Watch later.

## 6. Jellyfin: Anime library and Ani-Sync

1. **TheTVDB metadata.** Ani-Sync matches shows to MAL most reliably with
   TheTVDB metadata.
   - Go to **Dashboard > Plugins**, open the available plugins, then
     **TheTVDB > Install**, then restart Jellyfin.
2. **Library.** Go to **Dashboard > Libraries > Add Media Library**.
   - Content type **Shows**, name **Anime**, folder `/media/anime`.
   - Tick **TheTVDB** as the first metadata downloader for series, seasons
     and episodes.
3. **Ani-Sync.**
   - **Dashboard > Plugins > Repositories > +**, URL
     `https://raw.githubusercontent.com/vosmiic/jellyfin-ani-sync/master/manifest.json`.
   - Back on **Plugins**, filter **Available** > **Ani-Sync > Install**, then
     restart Jellyfin. Jellyfin 10.11.6 gets Ani-Sync 4.1; 4.7 needs
     Jellyfin 12. Before the 12.4 upgrade (Wave 3), uninstall Ani-Sync, then
     reinstall it after the upgrade.
   - Open the plugin's settings and set **API endpoint** to
     `http://SERVER_IP:8093`. Check it by opening
     `http://SERVER_IP:8093/AniSync/apiUrlTest`.
   - Paste the MAL **Client ID** and **Client Secret**.
   - Pick your Jellyfin user. Under **Libraries to check**, tick only
     **Anime**. Without this the plugin also tries to match regular TV, and
     its wiki warns that this puts wrong entries on your list.
   - Click **Authorize** and sign in to MAL.
   - Episodes you watch in Jellyfin now update your MAL progress.

Wiki: https://github.com/vosmiic/jellyfin-ani-sync/wiki

## 7. Catch MAL up

The list was last updated in February 2026. Ani-Sync only records what's
watched in Jellyfin from now on. Mark anything watched elsewhere (e.g.
Crunchyroll) by hand on MAL.

Your drops matter as much as your scores. The ranking treats a drop as a
3/10, so marking shows you abandoned as **Dropped** keeps the
recommendations honest.

## Troubleshooting

- **"MAL refused the request … check MAL_CLIENT_ID":** the ID is wrong, the
  app was removed by MAL staff (check https://myanimelist.net/apiconfig), or
  your anime list was made private.
- **"/media/anime isn't a Sonarr root folder yet":** do step 3.1.
- **"No Sonarr quality profile with anime in its name":** do step 3.2, or
  set `ANIME_QUALITY_PROFILE`.
- **"Not on TVDB yet":** the MAL → TVDB map (Fribb/anime-lists) has no TVDB
  id for that show yet. It updates daily; upcoming shows usually get one
  around airing.
- **Grabs are poor or missing:** check that Nyaa is in Prowlarr and synced
  to Sonarr, and that the series type is Anime. Anime uses absolute episode
  numbers, and a series set to Standard often finds nothing.
- **Working on the UI away from the server:**
  `cd anime-recs && DEMO=1 python app.py` (synthetic data, port 8000).
  `DEMO_LIST=<file>` uses a real list in MAL's
  `/users/{name}/animelist` shape. The tests run with
  `python -m unittest test_recommend`.
