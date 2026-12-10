"""Serialization layer for :class:`SyncedPlaylist`.

Composes with :class:`FugueSerializer` for the internal CRDT and provides
round-trip dump/load via plain TypedDict states.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Generic, Protocol, TypedDict, TypeVar

from plistsync.core import PlaylistID, TrackID
from plistsync.core.track import OfflineTrack
from plistsync.services import ServiceLoader
from plistsync.services.sync.crdt.serialize import (
    FugueSerializer,
    LWWSerializer,
    Serializer,
)
from plistsync.services.sync.playlist import (
    SyncedPlaylist,
    SyncedPlaylistID,
    _TrackLink,
)

if TYPE_CHECKING:
    from plistsync.core.playlist import ServicePlaylist
    from plistsync.services import Service
    from plistsync.services.sync.crdt.serialize import (
        FugueState,
        LWWRegisterState,
    )

S = TypeVar("S")  # serialized track format (e.g. dict or str)

# The info register is keyed by field name, so its ops hold the value of a
# single PlaylistInfo field rather than a whole info object.
PlaylistInfoFieldInMem = str | tuple[str, ...] | None
"""In-memory value of one `PlaylistInfo` field."""

PlaylistInfoFieldOnDisk = str | list[str] | None
"""Serialized (JSON-native) form."""


class LibraryResolver(Protocol):
    """Resolve a linked service playlist from a service instance and ID."""

    def __call__(
        self,
        service: Service,
        playlist_id: PlaylistID,
    ) -> ServicePlaylist | None: ...


class SyncedPlaylistState(TypedDict, Generic[S]):
    """Serialized form of a :class:`SyncedPlaylist`."""

    version: int
    """Version of the serialized state. Used for compatibility checks."""

    id: str
    """Unique identifier for the synced playlist."""

    info: LWWRegisterState[PlaylistInfoFieldOnDisk]
    """Serialized LWW register for the playlist's info.

    Each op holds the JSON form of a single field value, see
    :class:`PlaylistInfoFieldSerializer`."""

    fugue: FugueState[S]
    """Serialized Fugue state for the playlist's track list."""

    linked_playlists: dict[int, str]
    """Mapping of replica IDs to linked playlist serials."""


class TrackLinkSerializer(Serializer[_TrackLink, dict]):
    """Serializer for :class:`_TrackLink` instances."""

    def dump(self, value: _TrackLink) -> dict:
        return {
            "track": {
                "ids": [id.serial for id in value.track.ids],
                "info": value.track.info,
            },
            "in_playlists": [pid.serial for pid in value.playlists],
        }

    def load(self, data: dict) -> _TrackLink:
        track_ids: list[TrackID] = []
        for id in data["track"]["ids"]:
            if not (track_id := TrackID.from_serial(id)):
                raise ValueError(f"Invalid track ID serial {id!r}")
            track_ids.append(track_id)

        playlist_ids: list[PlaylistID] = []
        for pid in data["in_playlists"]:
            if not (playlist_id := PlaylistID.from_serial(pid)):
                raise ValueError(f"Invalid playlist ID serial {pid!r}")
            playlist_ids.append(playlist_id)

        return _TrackLink(
            track=OfflineTrack(
                ids=track_ids,
                info=data["track"]["info"],
            ),
            playlists=set(playlist_ids),
        )


class PlaylistInfoFieldSerializer(
    Serializer[PlaylistInfoFieldInMem, PlaylistInfoFieldOnDisk]
):
    """Serializer for a single :class:`PlaylistInfo` field value.

    The info register is keyed by field name, so its ops hold the value of
    *one* field, not a whole `PlaylistInfo`. All field values are JSON-native
    except ``path``: its tuple of folder names is stored as a JSON array of
    strings, because JSON has no tuple and it would otherwise come back as a
    list and never compare equal to the tuple held in memory.

    Notes
    -----
    Assumes tuples are the only non-JSON-native field values. A future field
    typed as a list would round-trip as a tuple; give it a dedicated
    serializer if that ever happens.
    """

    def dump(self, value: PlaylistInfoFieldInMem) -> PlaylistInfoFieldOnDisk:
        return list(value) if isinstance(value, tuple) else value

    def load(self, data: PlaylistInfoFieldOnDisk) -> PlaylistInfoFieldInMem:
        return tuple(data) if isinstance(data, list) else data


class SyncedPlaylistSerializer(Serializer[SyncedPlaylist, SyncedPlaylistState[dict]]):
    """Round-trip serializer for :class:`SyncedPlaylist`."""

    def __init__(
        self,
    ) -> None:
        self._fugue_ser: FugueSerializer[_TrackLink, dict] = FugueSerializer(
            TrackLinkSerializer()
        )
        self._lww_ser: LWWSerializer[PlaylistInfoFieldInMem, PlaylistInfoFieldOnDisk] = (
            LWWSerializer(PlaylistInfoFieldSerializer())
        )

    def dump(self, value: SyncedPlaylist) -> SyncedPlaylistState[dict]:
        linked_playlists: dict[int, str] = {
            rid: pid.id.serial for rid, pid in value._linked_playlists.items()
        }

        return SyncedPlaylistState(
            version=1,
            id=value.id.serial,
            info=self._lww_ser.dump(value._info),
            fugue=self._fugue_ser.dump(value._fugue),
            linked_playlists=linked_playlists,
        )

    def load(
        self,
        data: SyncedPlaylistState[dict],
        *,
        library_resolver: LibraryResolver | None = None,
    ) -> SyncedPlaylist:
        sp = SyncedPlaylist(
            name="",
            description="",
        )

        # Override auto-generated ID with the persisted one.
        sp._id = SyncedPlaylistID.parse(data["id"])
        sp._fugue = self._fugue_ser.load(data["fugue"])
        sp._info = self._lww_ser.load(data["info"])

        for rid_str, pid_serial in data["linked_playlists"].items():
            service_pl_id = PlaylistID.from_serial(pid_serial)
            if service_pl_id is None:
                raise ValueError(
                    f"Invalid linked playlist serial {pid_serial!r}"
                    f" for replica {rid_str!r}"
                )

            if not (service := ServiceLoader.get(service_pl_id.service())):
                raise ValueError(
                    f"Service {service_pl_id.service()!r} not available"
                    f" maybe the service is not installed or configured?"
                )

            if library_resolver is None:
                raise ValueError(
                    "Loading linked playlists requires a library_resolver; "
                    "the caller must provide one."
                )

            playlist = library_resolver(service, service_pl_id)
            if playlist is None:
                raise ValueError(
                    f"Service {service_pl_id.service()!r} could not resolve"
                    f" playlist {service_pl_id.serial!r}."
                )
            sp._linked_playlists[int(rid_str)] = playlist

        return sp
