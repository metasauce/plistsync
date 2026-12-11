from __future__ import annotations
import logging
from unittest.mock import patch
from uuid import UUID

import pytest
from plistsync.services.traktor.config import TraktorConfig
from plistsync.services.traktor.playlist import NMLPlaylistID
from plistsync.services.traktor.track import NMLPlaylistTrack
from tests.abc.playlist import (
    TestServicePlaylistBase,
)
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from plistsync.services.traktor import NMLPlaylist, NMLLibrary


class TestsTidalPlaylist(TestServicePlaylistBase[NMLPlaylistTrack, TraktorConfig]):
    """Unit tests for the spotify playlist collection."""

    supports_description = False

    @pytest.fixture(autouse=True)
    def setup(self, collection: NMLLibrary):
        self.library = collection

    def create_playlist(self) -> NMLPlaylist:
        return self.library.create_playlist(
            "A name",
        )


class TestTidalPlaylistIntegration:
    """Real tests against a live nml collection."""

    # TODO: Migrate tests from test_collection!
    def test_create(self, collection: NMLLibrary):
        count_before = len(list(collection._playlist_nodes()))
        pl_collection = collection.create_playlist(
            "A name",
        )

        assert len(list(collection._playlist_nodes())) == count_before + 1
        # and it's retrievable via public API
        fetched = collection.get_playlist_or_raise(id=pl_collection.uuid)
        assert fetched.name == "A name"
        assert fetched.uuid == pl_collection.uuid

    def test_edit_persists_metadata(self, collection: NMLLibrary):
        from plistsync.services.traktor import NMLLibrary

        pl_collection = collection.create_playlist("Old name")
        with pl_collection.edit():
            pl_collection.name = "New name"

        reloaded = NMLLibrary(collection.path, backup_before_write=False)
        fetched = reloaded.get_playlist_or_raise(id=pl_collection.id)

        assert fetched.name == "New name"

    def test_create_empty_playlist_persists(self, collection: NMLLibrary):
        """A new playlist without tracks still reaches the NML file."""
        from plistsync.services.traktor import NMLLibrary

        pl_collection = collection.create_playlist("Empty playlist")

        reloaded = NMLLibrary(collection.path, backup_before_write=False)
        fetched = reloaded.get_playlist_or_raise(id=pl_collection.id)

        assert fetched.name == "Empty playlist"
        assert fetched.tracks == []

    def test_noop_edit_does_not_write(self, collection: NMLLibrary):
        pl_collection = collection.create_playlist("A name")

        with patch.object(collection, "write") as write:
            with pl_collection.edit():
                pass

        write.assert_not_called()

    def test_failed_write_does_not_leak_into_later_commits(
        self, collection: NMLLibrary
    ):
        """A rolled back commit must not ride along on another playlist's write."""
        from plistsync.services.traktor import NMLLibrary

        one = collection.create_playlist("One")
        two = collection.create_playlist("Two")
        track = next(iter(collection.tracks))

        with patch.object(collection, "write", side_effect=OSError("disk full")):
            with pytest.raises(OSError):
                with one.edit():
                    one.tracks = [track]

        with two.edit():
            two.name = "Two renamed"

        reloaded = NMLLibrary(collection.path, backup_before_write=False)
        assert reloaded.get_playlist_or_raise(name="One").tracks == []

    def test_create_invalid_subnodes_count(
        self, collection: NMLLibrary, caplog
    ) -> None:
        subnodes_el = collection.tree.xpath(
            ".//PLAYLISTS/NODE[@TYPE='FOLDER'][@NAME='$ROOT']/SUBNODES"
        )[0]
        subnodes_el.set("COUNT", "not-an-int")

        with caplog.at_level(logging.WARNING):
            collection.create_playlist(
                "New PL",
            )

        assert "Invalid SUBNODES COUNT value" in caplog.text
        assert subnodes_el.get("COUNT") == "1"

    def test_create_invalid_name(self, collection: NMLLibrary, caplog):
        with caplog.at_level(logging.WARNING):
            collection.create_playlist(
                "$New PL",
            )

        assert "name changed" in caplog.text

    def test_create_raises_if_root_subnodes_missing(
        self, collection: NMLLibrary
    ) -> None:
        # sanity: the fixture file should normally have $ROOT/SUBNODES
        subnodes = collection.tree.xpath(
            ".//PLAYLISTS/NODE[@TYPE='FOLDER'][@NAME='$ROOT']/SUBNODES"
        )
        assert len(subnodes) == 1
        subnodes_el = subnodes[0]

        parent = subnodes_el.getparent()
        assert parent is not None

        # remove SUBNODES so xpath in upsert_playlist finds nothing
        parent.remove(subnodes_el)

        with pytest.raises(
            ValueError, match=r"Could not find SUBNODES in \$ROOT folder"
        ):
            collection.create_playlist("New PL")

    def test_get(self, collection: NMLLibrary):
        existing_uuid = "6868ecd66b354d37a33b965dae7a82e7"

        pl = collection.get_playlist(id=NMLPlaylistID.parse(existing_uuid))
        assert pl is not None

        with pytest.raises(ValueError, match="Could not find playlist"):
            pl = collection.get_playlist_or_raise(id="nope")

    def test_remote_delete(
        self,
        collection: NMLLibrary,
    ):
        pl_collection = collection.create_playlist("New PL")

        # Remove should work as upserted before
        pl_collection.delete()

        assert collection.get_playlist(id=pl_collection.uuid) is None


class TestNMLPlaylistID:
    @pytest.mark.parametrize(
        "input_value, expected_id",
        [
            # UUID object (direct support)
            (
                UUID("550e8400-e29b-41d4-a716-446655440000"),
                "550e8400-e29b-41d4-a716-446655440000",
            ),
            # UUID string (canonical form)
            (
                "550e8400-e29b-41d4-a716-446655440000",
                "550e8400-e29b-41d4-a716-446655440000",
            ),
            # Traktor URI formats
            (
                "traktor:playlist:550e8400-e29b-41d4-a716-446655440000",
                "550e8400-e29b-41d4-a716-446655440000",
            ),
            (
                "nml:playlist:550e8400-e29b-41d4-a716-446655440000",
                "550e8400-e29b-41d4-a716-446655440000",
            ),
            # XML / export formats
            (
                '<playlist uuid="550e8400-e29b-41d4-a716-446655440000">',
                "550e8400-e29b-41d4-a716-446655440000",
            ),
            (
                "<Playlist uuid='550e8400-e29b-41d4-a716-446655440000'>",
                "550e8400-e29b-41d4-a716-446655440000",
            ),
        ],
    )
    def test_valid_inputs(self, input_value, expected_id):
        """Test parsing of valid Traktor/NML UUID inputs."""
        result = NMLPlaylistID.parse(input_value)

        assert isinstance(result, NMLPlaylistID)
        assert str(result.id) == expected_id

    @pytest.mark.parametrize(
        "invalid_input",
        [
            # Wrong services
            "spotify:playlist:550e8400-e29b-41d4-a716-446655440000",
            "tidal:playlist:12345678",
            # Invalid UUIDs
            "550e8400-e29b-41d4-a716-zzzzzzzzzzzz",
            "550e8400-e29b-41d4-a716-44665544000",  # too short
            "550e8400-e29b-41d4-a716-446655440000-extra",
            # Missing values
            "traktor:playlist:",
            "nml:playlist:",
            "<playlist uuid=''>",
            # Garbage
            "not a uuid",
            "",
            "12345",
            "playlist://invalid",
        ],
    )
    def test_invalid_inputs(self, invalid_input):
        """Test invalid inputs raise ValueError."""
        with pytest.raises(ValueError):
            NMLPlaylistID.parse(invalid_input)
