"""Unit tests for the Tidal library ID lookups."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, cast

from plistsync.core.ids import ISRC
from plistsync.services.tidal import TidalLibrary, TidalTrackID

if TYPE_CHECKING:
    import pytest

    from plistsync.services.tidal.api import TidalApi
    from plistsync.services.tidal.api_types import TrackResource


def _track(track_id: str, isrc: str) -> TrackResource:
    return cast(
        "TrackResource",
        {"id": track_id, "type": "TRACKS", "attributes": {"isrc": isrc}},
    )


class _FakeTracksApi:
    """Resolves a fixed catalog, missing entries become ``None``."""

    def __init__(self, tracks: dict[str, TrackResource]) -> None:
        self._tracks = tracks

    def get_many(self, ids: list[str]) -> tuple[list[TrackResource | None], dict]:
        return [self._tracks.get(track_id) for track_id in ids], {}

    def get_many_by_isrc(
        self, isrcs: list[str]
    ) -> tuple[list[TrackResource | None], dict]:
        by_isrc = {t["attributes"]["isrc"]: t for t in self._tracks.values()}
        return [by_isrc.get(isrc) for isrc in isrcs], {}


class _FakeApi:
    def __init__(self, tracks: dict[str, TrackResource]) -> None:
        self.tracks = _FakeTracksApi(tracks)


def _library(catalog: dict[str, TrackResource]) -> TidalLibrary:
    return TidalLibrary(cast("TidalApi", _FakeApi(catalog)))


def test_find_many_by_ids_missing_tidal_id(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A missing Tidal id must not break the lookup of the other tracks."""
    caplog.set_level(logging.DEBUG, logger="plistsync")
    library = _library({"100": _track("100", "GBBZH9601601")})

    found = list(
        library.find_many_by_ids(
            [
                [ISRC("GBBZH9601601")],
                [TidalTrackID("100")],
                [TidalTrackID("999")],  # not in the catalog
            ]
        )
    )

    assert [track.id if track else None for track in found] == ["100", "100", None]
    assert "'999' not found" in caplog.text


def test_find_many_by_ids_missing_isrc(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A missing ISRC must not break the lookup of the other tracks."""
    caplog.set_level(logging.DEBUG, logger="plistsync")
    library = _library({"100": _track("100", "GBBZH9601601")})

    found = list(
        library.find_many_by_ids(
            [
                [TidalTrackID("100")],
                [ISRC("GBXJH1000082")],  # not in the catalog
            ]
        )
    )

    assert [track.id if track else None for track in found] == ["100", None]
    assert "GBXJH1000082" in caplog.text
