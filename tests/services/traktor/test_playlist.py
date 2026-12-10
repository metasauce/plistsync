from __future__ import annotations
import logging
from uuid import UUID

import pytest
from plistsync.core.playlist import PlaylistInfo
from plistsync.services.traktor.config import TraktorConfig
from plistsync.services.traktor.library import NMLLibrary
from plistsync.services.traktor.playlist import NMLPlaylistID
from plistsync.services.traktor.track import NMLPlaylistTrack
from tests.abc.playlist import (
    TestServicePlaylistBase,
)
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from plistsync.services.traktor import NMLPlaylist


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


class TestNMLFolders:
    """Folder support: playlists live in nested NODE[@TYPE='FOLDER'] elements.

    The fixture NML nests its playlist as ``$ROOT/Events/Silvester 25/...``,
    where ``$ROOT`` is Traktor's container and not part of a user's path.
    """

    @staticmethod
    def _root_subnodes(collection: NMLLibrary):
        subnodes = collection.tree.xpath(
            ".//PLAYLISTS/NODE[@TYPE='FOLDER'][@NAME='$ROOT']/SUBNODES"
        )
        assert len(subnodes) == 1
        return subnodes[0]

    @staticmethod
    def _folder_count(collection: NMLLibrary, path: tuple[str, ...]) -> int:
        """Read the SUBNODES COUNT of an existing folder."""
        node = collection.find_folder(path)
        assert node is not None, f"folder {path} not found"
        subnodes = node.find("SUBNODES")
        assert subnodes is not None, f"folder {path} has no SUBNODES"
        return int(subnodes.get("COUNT", "0"))

    def test_path_of_nested_playlist(self, collection: NMLLibrary):
        pl = collection.get_playlist_or_raise(name="Silvester Full Playthrough")

        assert pl.info["name"] == "Silvester Full Playthrough"
        assert pl.info["path"] == ("Events", "Silvester 25")

    def test_path_of_top_level_playlist(self, collection: NMLLibrary):
        pl = collection.create_playlist("Top Level")

        # Traktor supports folders, so the key is always present -- top level is ()
        assert pl.info["path"] == ()
        assert isinstance(pl.info["path"], tuple)

    def test_create_playlist_in_new_folders(self, collection: NMLLibrary):
        root_count = int(self._root_subnodes(collection).get("COUNT", "0"))

        pl = collection.create_playlist("Nested", path=("dnb", "live"))

        assert pl.info["path"] == ("dnb", "live")
        assert int(self._root_subnodes(collection).get("COUNT", "0")) == root_count + 1

        assert collection.find_folder(("dnb",)) is not None
        assert collection.find_folder(("dnb", "live")) is not None
        assert self._folder_count(collection, ("dnb",)) == 1
        assert self._folder_count(collection, ("dnb", "live")) == 1

        # and it round trips through the public lookup
        fetched = collection.get_playlist_or_raise(id=pl.id)
        assert fetched.info["path"] == ("dnb", "live")

    def test_create_playlist_reuses_existing_folder(self, collection: NMLLibrary):
        count_before = self._folder_count(collection, ("Events",))

        pl = collection.create_playlist("Next Silvester", path=("Events",))

        assert pl.info["path"] == ("Events",)
        assert self._folder_count(collection, ("Events",)) == count_before + 1
        # no duplicate folder was created
        assert (
            len(
                [
                    n
                    for n in self._root_subnodes(collection).findall("NODE")
                    if n.get("NAME") == "Events"
                ]
            )
            == 1
        )

    def test_info_setter_moves_playlist(self, collection: NMLLibrary):
        pl = collection.create_playlist("Movable")
        root_count = int(self._root_subnodes(collection).get("COUNT", "0"))

        pl.info = PlaylistInfo(name="Movable", path=("Archive",))

        assert pl.info["path"] == ("Archive",)
        # The playlist leaves $ROOT, the new Archive folder takes its place, so
        # the top level count is unchanged...
        assert int(self._root_subnodes(collection).get("COUNT", "0")) == root_count
        # ...but it is no longer a child of $ROOT.
        assert pl.root_node.getparent() is not self._root_subnodes(collection)
        assert self._folder_count(collection, ("Archive",)) == 1

        # Moving a nested playlist out to the root works too.
        pl.info = PlaylistInfo(name="Movable", path=())
        assert pl.info["path"] == ()
        assert pl.root_node.getparent() is self._root_subnodes(collection)
        # Archive stays behind as an empty folder.
        assert int(self._root_subnodes(collection).get("COUNT", "0")) == root_count + 1
        assert self._folder_count(collection, ("Archive",)) == 0

    def test_move_to_same_folder_is_a_noop(self, collection: NMLLibrary):
        pl = collection.create_playlist("Stable", path=("Keep",))
        before = self._folder_count(collection, ("Keep",))

        pl.info = PlaylistInfo(path=("Keep",))

        assert self._folder_count(collection, ("Keep",)) == before
        assert pl.info["path"] == ("Keep",)

    def test_info_setter_without_path_keeps_folder(self, collection: NMLLibrary):
        pl = collection.create_playlist("Stay", path=("Keep", "Me"))

        pl.info = PlaylistInfo(name="Renamed")

        assert pl.info["name"] == "Renamed"
        assert pl.info["path"] == ("Keep", "Me")

    def test_folder_name_keeps_separator(self, collection: NMLLibrary):
        """A folder name may contain '/' -- it is not a separator for Traktor."""
        pl = collection.create_playlist("Slashy", path=("a/b/",))

        assert pl.info["path"] == ("a/b/",)
        folder = collection.find_folder(("a/b/",))
        assert folder is not None
        assert folder.get("NAME") == "a/b/"

    def test_empty_folder_segment_raises(self, collection: NMLLibrary):
        with pytest.raises(ValueError, match="Folder names must not be empty"):
            collection.create_playlist("Bad", path=("ok", ""))

    def test_folder_name_is_sanitized(self, collection: NMLLibrary, caplog):
        with caplog.at_level(logging.WARNING):
            pl = collection.create_playlist("Sanitized", path=("$ROOT-ish",))

        assert "Folder name changed" in caplog.text
        assert pl.info["path"] == ("*ROOT-ish",)

    def test_path_survives_write_and_reload(self, collection: NMLLibrary):
        collection.create_playlist("Persisted", path=("dnb", "live"))
        collection.write(backup=False)

        reloaded = NMLLibrary(collection.path, backup_before_write=False)

        pl = reloaded.get_playlist_or_raise(name="Persisted")
        assert pl.info["path"] == ("dnb", "live")
        assert reloaded.find_folder(("dnb", "live")) is not None
