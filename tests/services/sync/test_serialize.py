"""Tests for the SyncedPlaylist serialization layer."""

from __future__ import annotations

import json

from plistsync.core.playlist import PlaylistInfo
from plistsync.services.sync.playlist import SyncedPlaylist
from plistsync.services.sync.serialize import PlaylistInfoFieldSerializer


class TestPlaylistInfoFieldSerializer:
    """Round-tripping single PlaylistInfo field values through JSON.

    The info register stores one field value per op, so this serializer sees
    ``"Mix"`` / ``None`` / ``("dnb", "live")``, never a whole info object.
    """

    def test_tuple_becomes_json_array(self):
        state = PlaylistInfoFieldSerializer().dump(("dnb", "foo/bar/"))

        assert state == ["dnb", "foo/bar/"]
        # save_to() uses a plain json.dump, so the state has to be JSON-native
        assert json.loads(json.dumps({"path": state}))["path"] == state

    def test_array_becomes_tuple(self):
        loaded = PlaylistInfoFieldSerializer().load(["dnb", "foo/bar/"])

        assert loaded == ("dnb", "foo/bar/")
        assert isinstance(loaded, tuple)

    def test_scalar_values_pass_through(self):
        serializer = PlaylistInfoFieldSerializer()

        assert serializer.dump("Mix") == "Mix"
        assert serializer.load("Mix") == "Mix"
        assert serializer.dump(None) is None
        assert serializer.load(None) is None

    def test_segments_are_kept_verbatim(self):
        """A folder name may contain the separator and trailing slashes."""
        segments = ("foo/bar/", "/", "a//b")

        loaded = PlaylistInfoFieldSerializer().load(
            PlaylistInfoFieldSerializer().dump(segments)
        )

        assert loaded == segments

    def test_roundtrip_is_stable(self):
        """dump/load has to be a fixed point, or the LWW register churns."""
        serializer = PlaylistInfoFieldSerializer()
        for value in ("Mix", None, ("dnb", "live"), ()):
            once = serializer.load(serializer.dump(value))
            assert once == value
            assert serializer.dump(once) == serializer.dump(value)


class TestSyncedPlaylistPathSerialization:
    def test_saved_path_comes_back_as_tuple(self, tmp_path):
        playlist = SyncedPlaylist("Mix")
        playlist.info = PlaylistInfo(name="Mix", path=("dnb", "foo/bar/"))

        path = tmp_path / "sync.json"
        playlist.save_to(path)

        raw = json.loads(path.read_text())
        # The stored op value is a JSON array, keyed by field name.
        assert {"key": "path", "value": ["dnb", "foo/bar/"]}.items() <= next(
            op for op in raw["info"]["ops"] if op["key"] == "path"
        ).items()

        loaded = SyncedPlaylist.load_from(path)
        assert loaded.info["path"] == ("dnb", "foo/bar/")
        assert isinstance(loaded.info["path"], tuple)
