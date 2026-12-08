from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from plistsync.core.ids import PlaylistID
from plistsync.core.playlist import (
    MultiRequestServicePlaylist,
    PlaylistInfo,
)
from plistsync.logger import log

from .config import PlexConfig
from .track import PlexTrack

if TYPE_CHECKING:
    from collections.abc import Sequence

    from .api import PlexApi
    from .api_types import (
        PlexApiPlaylistResponse,
        PlexApiPlaylistTrackResponse,
    )
    from .library import PlexLibrary


@dataclass(frozen=True)
class PlexPlaylistID(PlaylistID):
    id: int
    # TODO: maybe we can add the server name to truely
    # make it unique

    @classmethod
    def parse(cls, value: str | int) -> PlexPlaylistID:
        """Parse Plex playlist ID from supported formats."""

        if isinstance(value, int):
            return cls(value)

        value = str(value).strip()

        # plain numeric string
        if re.fullmatch(r"\d+", value):
            return cls(int(value))

        # extract first numeric ID after known plex patterns
        # Note: the digits must be the complete path segment, otherwise e.g.
        # a Spotify URL (open.spotify.com/playlist/2WDLy...) would match.
        patterns = [
            r"ratingKey=(\d+)",
            r"/playlists?/(\d+)(?:[/?#]|$)",
            r"plex:playlist:(\d+)",
            r"plex://[^/]+/.*?/(\d+)",  # plex protocol variants
        ]

        for pattern in patterns:
            if m := re.search(pattern, value):
                return cls(int(m.group(1)))

        raise ValueError(f"Invalid Plex playlist ID: {value!r}")

    @property
    def serial(self) -> str:
        """Plistsync's internal representation Plex URI."""
        return f"plex:playlist:{self.id}"

    def __str__(self) -> str:
        """Compact display, understood by Plex API."""
        return str(self.id)

    def __int__(self) -> int:
        """Compact display, understood by Plex API."""
        return self.id


class PlexPlaylist(MultiRequestServicePlaylist[PlexTrack, PlexConfig]):
    """
    A collection of all tracks in a Plex playlist.

    Notes
    -----
    - Plex playlists DO NOT allow the same track multiple times.
    - Plex playlists are not hard-linked to a particular section_id.
      they can contain tracks from multiple libraries.
    """

    library: PlexLibrary

    data: PlexApiPlaylistResponse
    tracks_data: list[PlexApiPlaylistTrackResponse]

    _tracks: list[PlexTrack] | None = None  # None indicates fetch on access

    def __init__(
        self,
        library: PlexLibrary,
        data: PlexApiPlaylistResponse,
        tracks_data: list[PlexApiPlaylistTrackResponse] | None = None,
    ):
        """Create a new instance of Plex playlist from a given api response."""
        self.library = library
        self.data = data
        self.tracks_data = tracks_data or []

        if len(self.tracks_data) == self.data.get("leafCount", 0):
            self._tracks = [PlexTrack(t) for t in self.tracks_data]

    @property
    def api(self) -> PlexApi:
        """Get the Plex API instance associated with this playlist."""
        return self.library.api

    @property
    def is_smart(self) -> bool:
        """Check if the playlist is a smart playlist.

        Tracks cannot be added to smart playlists.
        """
        return self.data.get("smart", False)

    # ----------------------- Required (Playlist protocol) ----------------------- #

    @property
    def info(self) -> PlaylistInfo:
        """Get basic info about the playlist."""
        info = PlaylistInfo()
        info["name"] = self.data["title"]
        if description := self.data.get("summary"):
            info["description"] = description
        return info

    @info.setter
    def info(self, value: PlaylistInfo):
        self.data["title"] = value.get(
            "name",
            self.data.get("name", ""),  # type: ignore[typeddict-item]
        )
        self.data["summary"] = (
            value.get(
                "description",
                self.data.get("description", ""),  # type: ignore[typeddict-item]
            )
            or ""
        )

    @property
    def tracks(self) -> list[PlexTrack]:
        """Return the tracks in this playlist.

        Might load them from the API if not already loaded.
        """
        if self._tracks is None:
            return self._refetch_tracks()
        return self._tracks

    @tracks.setter
    def tracks(self, value: Sequence[PlexTrack]) -> None:
        self._tracks = list(value)

    @property
    def id(self) -> PlexPlaylistID:
        """Get the unique identifier of the playlist (ratingKey)."""
        return PlexPlaylistID(int(self.data["ratingKey"]))

    # -------------------- Required (ServicePlaylist protocol) ------------------- #

    def _remote_delete(self):
        self.api.playlist.delete(int(self.id))

    # -------------- Required (MultiRequestServicePlaylist protocol) ------------- #

    def _remote_insert_track(
        self,
        idx: int,
        track: PlexTrack | list[PlexTrack],
        tracks_before: list[PlexTrack],
    ) -> None:
        """Add track(s) at idx.

        Plex only supports appending, so the batch is added at the end and then
        moved into place one track at a time.
        """
        tracks = track if isinstance(track, list) else [track]

        self.api.playlist.add_tracks(
            playlist_id=int(self.id), item_ids=[t.id for t in tracks]
        )
        self._refetch_tracks()

        if idx == len(tracks_before):
            return  # appended at the end, already in place

        # The batch is appended in order, so moving the last item to idx
        # repeatedly leaves the batch in its original order at idx.
        for t in reversed(tracks):
            self._remote_move_track(-1, idx, t, tracks_before)

    def _remote_delete_track(
        self,
        idx: int,
        track: PlexTrack | list[PlexTrack],
        tracks_before: list[PlexTrack],
    ):
        """
        Delete Track from playlists.

        Plex does not allow duplicate items in playlists.
        """
        if not isinstance(track, list):
            track = [track]

        for t in track:
            t_data = None
            for td in self.tracks_data:
                if td.get("ratingKey") == t.id:
                    t_data = td
                    break

            if t_data is None:
                log.warning(
                    f"Could not find track data for track id {t.id} in playlist. "
                    "This should not happen, please consider opening an issue."
                )
                continue

            pl_item_id = t_data.get("playlistItemID", -1)

            self.api.playlist.remove_track(int(self.id), pl_item_id)
        self._refetch_tracks()

    def _remote_move_track(
        self,
        old_idx: int,
        new_idx: int,
        track: PlexTrack,
        tracks_before: list[PlexTrack],
    ) -> None:
        """Move track in a playlist.

        Plex playlists cannot contain duplicates, so `old_idx` is only used to
        find the playlist item; the target position is given by `new_idx`.
        """
        log.debug(f"Moving track {track.id} to idx {new_idx}")

        if new_idx == 0 or len(self) == 1:
            after_id = None
        else:
            after_id = self.tracks_data[new_idx - 1].get("playlistItemID", -1)

        pl_item_id = self.tracks_data[old_idx].get("playlistItemID", -1)
        if self.tracks_data[old_idx].get("ratingKey", -1) != track.id:
            raise ValueError(f"Key mismatch for {old_idx=} vs {track=}")

        self.api.playlist.move_track(int(self.id), pl_item_id, after_id)
        self._refetch_tracks()

    def _remote_update_metadata(self, new_name=None, new_description=None):
        self.api.playlist.update(
            int(self.id),
            new_name,
            new_description,
        )

    @staticmethod
    def _track_key(track: PlexTrack):
        return track.id

    # ---------------------------- Track lazy loading ---------------------------- #

    def __len__(self) -> int:
        if self._tracks is None:
            return self.data.get("leafCount", -1)
        else:
            return len(self._tracks)

    def _refetch_tracks(self) -> list[PlexTrack]:
        """Refetch the tracks from the online playlist.

        Only works if the playlist is online.
        """
        self.tracks_data = self.api.playlist.get_items(int(self.id))
        self._tracks = [PlexTrack(item) for item in self.tracks_data]
        return self._tracks
