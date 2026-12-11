# Python library

The same workflow as the CLI is available programmatically through
`plistsync.services.sync`. Every CLI step maps to a method on the `SyncedPlaylist`
class. If you are new to synced playlists, start with
{doc}`Getting started <getting-started>`, and for the commands see
{doc}`the command line page <cli>`. The examples use Spotify and Tidal, so those
services need to be installed, configured, and authenticated. Any other service with
playlists works the same way.

## Create a synced playlist

```python
from plistsync.services.sync import SyncedPlaylist

synced = SyncedPlaylist(name="My Mix", description="The tracks we both like")
```

`synced.id` holds the playlist's unique ID. You can seed the collection with initial tracks via the `tracks=` argument, a sequence of `OfflineTrack`.

## Link/register playlists

Fetch real playlists from your services and register them as replicas:

```python
from plistsync.cli.config import UserDirConfigIO
from plistsync.services.spotify.config import SpotifyConfig
from plistsync.services.spotify.library import SpotifyLibrary
from plistsync.services.tidal.config import TidalConfig
from plistsync.services.tidal.library import TidalLibrary

spotify = SpotifyLibrary.from_config(UserDirConfigIO().load(SpotifyConfig))
tidal = TidalLibrary.from_config(UserDirConfigIO().load(TidalConfig))

spotify_playlist = spotify.get_playlist_or_raise(
    url="https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M"
)
tidal_playlist = tidal.get_playlist_or_raise(
    url="https://tidal.com/playlist/..."
)

synced.register(spotify_playlist)
synced.register(tidal_playlist)
```

`register()` accepts any `ServicePlaylist` and immediately aligns it with the internal collection: the playlist's tracks are merged in, and the internal state (including name and description) is pushed back. Same round-trip the CLI performs.

Metadata can differ per service. Pass `overwrite=` to set it before the initial push, or call `meta_overwrite()` later. Overrides are partial: fields you omit keep the internal value. Both take effect when the playlist is pushed, not when the call returns.

```python
from plistsync.core.playlist import PlaylistInfo
from plistsync.services.sync import IGNORE

synced.register(
    traktor_playlist,
    overwrite=PlaylistInfo(name="My Mix (Traktor)"),
)
synced.meta_overwrite(tidal_playlist, IGNORE)  # leave Tidal metadata alone
synced.save_to("my-mix.json")
```

Use `IGNORE` as the whole override to keep all metadata of that playlist out of sync in both directions: changes on that service do not reach the internal playlist, and internal metadata changes are not pushed there. Tracks ofc are still synchronized.

```{warning}
Registering service playlists to a SyncedPlaylist will immediately sync them.
This will likely change their tracks, name, and description.

Your music apps might need a restart/reload to show the changes.
```

## Inspect

```python
print(synced.name, synced.id)
print(synced.n_linked)  # number of linked playlists

for track, playlists in synced.track_associations():
    print(track.title, "→", ", ".join(p.name for p in playlists))
```

`track_associations()` yields each track of the internal collection together with the set of linked playlists it currently appears in. This is the same information (✓/✗) you get via the CLI command `sync show`.

## Run a synchronisation

```python
synced.sync()
```

`sync()` runs the full pipeline (fetch, merge, enrich, push), so changes made anywhere (in the other services' apps, on another machine, or via another replica) propagate to all linked playlists. See {doc}`Internal sauce <internal-sauce>` for what each phase does.

## Persist and reload

```python
from plistsync.cli.config import UserDirConfigIO

synced.save_to("my-mix.json")

# ...later, in another process or on another machine...
config_io = UserDirConfigIO()
synced = SyncedPlaylist.load_from("my-mix.json", config_io=config_io)
```

`save_to()`/`load_from()` persist and restore the full state, including the CRDT operation history, not just a snapshot, so a restored synced playlist can keep merging with operations produced later. Loading re-resolves the linked playlists from their services, so those services must be installed and configured.

The sync module does not decide how your application loads service configs, so pass a `ConfigIO`. `ConfigIO` provides `resolve_library_playlist()`. The CLI passes the same config IO. Playlists without linked playlists load without one.

To remove a synced playlist programmatically, just delete the file:

```python
from pathlib import Path

Path("my-mix.json").unlink()
```

Like the CLI command `sync remove`, this keeps your linked playlists on your services untouched.
