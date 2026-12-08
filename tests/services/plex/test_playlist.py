from __future__ import annotations
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast
from unittest.mock import Mock
import pytest
from plistsync.core.playlist import Snapshot
from plistsync.services.plex.config import PlexConfig
from plistsync.services.plex.playlist import PlexPlaylist, PlexPlaylistID
from plistsync.services.plex.track import PlexTrack
from tests.abc.playlist import TestMultiRequestServicePlaylistBase

if TYPE_CHECKING:
    from collections.abc import Callable
    from plistsync.services.plex.api_types import (
        PlexApiPlaylistResponse,
        PlexApiPlaylistTrackResponse,
        PlexApiTrackResponse,
    )
    from plistsync.services.plex.library import PlexLibrary


class TestPlexPlaylist(TestMultiRequestServicePlaylistBase[PlexTrack, PlexConfig]):
    """Unit tests for the plex playlist collection."""

    @pytest.fixture(autouse=True)
    def setup(
        self,
        playlist_data: PlexApiPlaylistResponse,
        playlist_track_data: PlexApiPlaylistTrackResponse,
    ):
        self.playlist_data = playlist_data
        self.playlist_track_data = playlist_track_data

    def create_playlist(self) -> PlexPlaylist:
        self.playlist_data["leafCount"] = 1
        return PlexPlaylist(Mock(), self.playlist_data, [self.playlist_track_data])


class TestPlexPlaylistID:
    @pytest.mark.parametrize(
        "input_value, expected_id",
        [
            # Integer ID (primary Plex format)
            (12345, 12345),
            # String integer
            ("12345", 12345),
            # ratingKey (common Plex identifier)
            ("ratingKey=12345", 12345),
            # Plex web URL
            ("https://app.plex.tv/web/app#!/playlist/12345", 12345),
            ("http://127.0.0.1:32400/playlists/12345", 12345),
            # Plex protocol URL
            ("plex://playlist/12345", 12345),
            # Library section URLs
            ("/playlists/12345", 12345),
            ("plex://localhost:32400/playlists/12345", 12345),
            # Common uri
            ("plex:playlist:12345", 12345),
        ],
    )
    def test_valid_inputs(self, input_value: str | int, expected_id: int) -> None:
        """Test PlexPlaylistID.parse() extracts correct integer ID."""
        result = PlexPlaylistID.parse(input_value)
        assert result.id == expected_id
        assert isinstance(result, PlexPlaylistID)

    @pytest.mark.parametrize(
        "invalid_input",
        [
            # Wrong Plex types
            "ratingKey=abc123",  # non-numeric
            "playlist=12345",  # wrong prefix
            # Other services
            "spotify:playlist:abc123",
            "https://open.spotify.com/playlist/abc123",
            # Spotify ID starting with a digit must not match the numeric
            # plex patterns (regression: 'playlist/(\d+)' matched '2WDLy...').
            "https://open.spotify.com/playlist/2WDLyDwK2feBaApAG8AnVI",
            "tidal:playlist:12345678",
            # Malformed/missing ID
            "https://app.plex.tv/web/app#!/playlist/",
            "plex://playlist/",
            "ratingKey=",
            "",
            # Non-Plex URLs
            "https://youtube.com/playlist?v=abc123",
            # Random garbage
            "not a plex id",
            "123.45",  # float
        ],
    )
    def test_invalid_inputs(self, invalid_input: str | int) -> None:
        """Test invalid inputs raise ValueError."""
        with pytest.raises(ValueError, match="Invalid Plex playlist ID"):
            PlexPlaylistID.parse(invalid_input)


def track(key: str) -> PlexTrack:
    data: PlexApiTrackResponse = {"ratingKey": key, "title": key, "type": "track"}
    return PlexTrack(data)


class FakePlaylistApi:
    """In-memory stand-in for `PlexApi.playlist`.

    `add_tracks` appends, `move_track` places an item after `after_id` (or at
    the front), and every item gets its own `playlistItemID`.
    """

    def __init__(self) -> None:
        self.items: list[PlexApiPlaylistTrackResponse] = []
        self._next_id = 5000

    @property
    def keys(self) -> list[str]:
        """ratingKeys of the items, in playlist order."""
        return [item["ratingKey"] for item in self.items]

    def add_tracks(self, playlist_id: int, item_ids: list[str | int]) -> None:
        for item_id in item_ids:
            self._next_id += 1
            self.items.append(
                {
                    "ratingKey": str(item_id),
                    "playlistItemID": self._next_id,
                }
            )

    def get_items(self, playlist_id: int) -> list[PlexApiPlaylistTrackResponse]:
        # Copy, like a real HTTP response would.
        return [item.copy() for item in self.items]

    def move_track(
        self, playlist_id: int, pl_item_id: int, after_id: int | None = None
    ) -> None:
        item = self._find(pl_item_id)
        self.items.remove(item)

        index = 0 if after_id is None else self.items.index(self._find(after_id)) + 1
        self.items.insert(index, item)

    def remove_track(self, playlist_id: int, pl_item_id: int) -> None:
        self.items.remove(self._find(pl_item_id))

    def _find(self, item_id: int) -> PlexApiPlaylistTrackResponse:
        return next(item for item in self.items if item["playlistItemID"] == item_id)


@pytest.fixture
def make_playlist() -> Callable[..., tuple[PlexPlaylist, FakePlaylistApi]]:
    """Create a playlist and its backing fake API."""

    def _make(*keys: str) -> tuple[PlexPlaylist, FakePlaylistApi]:
        api = FakePlaylistApi()
        api.add_tracks(100, list(keys))

        # PlexPlaylist only reaches into `library.api.playlist`.
        library = SimpleNamespace(api=SimpleNamespace(playlist=api))

        data: PlexApiPlaylistResponse = {
            "ratingKey": "100",
            "title": "Test Playlist",
            "smart": False,
            "leafCount": len(keys),
        }

        return PlexPlaylist(cast("PlexLibrary", library), data), api

    return _make


class TestPlexPlaylistRemote:
    """Tests for the remote method implementations."""

    @pytest.mark.parametrize(
        ("base", "target"),
        [
            pytest.param("abc", "xabc", id="single-at-front"),
            pytest.param("abc", "axbc", id="single-in-middle"),
            pytest.param("abc", "abcx", id="single-at-end"),
            pytest.param("abc", "xyabc", id="two-at-front"),
            pytest.param("abc", "axybc", id="two-in-middle"),
            pytest.param("abc", "xyzabc", id="three-at-front"),
            pytest.param("abc", "xybc", id="two-at-front-after-delete"),
            pytest.param("abc", "abcxy", id="two-at-end"),
            pytest.param("abc", "cxyab", id="move-then-two-inserts"),
        ],
    )
    def test_insert_converges(self, make_playlist, base: str, target: str) -> None:
        """Committing an insert makes the remote playlist match the target."""
        playlist, api = make_playlist(*base)
        before = Snapshot(playlist.name, playlist.description, playlist.tracks)
        after = Snapshot(
            playlist.name, playlist.description, [track(k) for k in target]
        )

        playlist._remote_commit(before, after)

        assert api.keys == list(target)

    def test_edit_commits_batch_insert(self, make_playlist) -> None:
        """`edit()` applies a multi-track insert to the remote playlist."""
        playlist, api = make_playlist("a", "b", "c")

        with playlist.edit():
            playlist.tracks = [track("x"), track("y"), *playlist.tracks]

        assert api.keys == ["x", "y", "a", "b", "c"]
        assert [t.id for t in playlist.tracks] == ["x", "y", "a", "b", "c"]

    def test_move_converges(self, make_playlist) -> None:
        """Moves are applied in a way that a re-diff produces no further moves."""
        playlist, api = make_playlist("a", "b", "c", "d")
        before = Snapshot(playlist.name, playlist.description, playlist.tracks)
        after = Snapshot(
            playlist.name, playlist.description, [track(k) for k in "dacb"]
        )

        playlist._remote_commit(before, after)
        assert api.keys == ["d", "a", "c", "b"]

        # A fresh diff against the new remote state must be empty.
        playlist._remote_commit(
            Snapshot(playlist.name, playlist.description, playlist.tracks), after
        )
        assert api.keys == ["d", "a", "c", "b"]
