from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from shutil import copyfile
from typing import TYPE_CHECKING, overload

from lxml import etree

from plistsync.core.collection import IDLookup, InfoLookup, Library, TrackStream
from plistsync.core.ids import FilePath, PlaylistID
from plistsync.logger import log

from .config import TraktorConfig
from .path import NMLPath
from .playlist import NMLPlaylist, NMLPlaylistID
from .track import NMLTrack
from .utility import sanitize_plist_name, xpath_string_escape

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from typing import Self
    from uuid import UUID

    from lxml.etree import _Element, _ElementTree

    from plistsync.core import TrackID, TrackInfo

    from .track import NMLPlaylistTrack


class NMLLibrary(
    Library[NMLTrack, NMLPlaylist, TraktorConfig],
    TrackStream[NMLTrack],
    IDLookup[NMLTrack],
    InfoLookup[NMLTrack],
):
    """A Traktor NML Library.

    Allows to parse and interact with a Traktor NML file. I.e. traktor export playlist

    NML files have no unique track identifiers, so track lookups use the file path
    (indexed lazily) or a metadata scan.
    """

    path: Path
    tree: _ElementTree
    backup_before_write: bool
    _track_index_cache: dict[NMLPath, NMLTrack] | None

    def __init__(self, path: Path | str, backup_before_write: bool):
        self.path = Path(path)
        if not self.path.exists():
            raise FileNotFoundError(f"File {path} does not exist")
        self.backup_before_write = backup_before_write
        # An NML file is a XML file
        self.tree = etree.parse(self.path)
        self._track_index_cache = None

    @classmethod
    def from_config(cls, config: TraktorConfig) -> Self:
        """Construct a Traktor library from a service config."""
        return cls(Path(config.path), backup_before_write=config.backup_before_write)

    def write(self, backup: bool | None = None):
        """Write changes to NML file.

        Creates backup if backup=True or config 'traktor.backup_before_write' enabled.
        """

        if backup is None:
            backup = self.backup_before_write

        if backup:
            nml_backup = self.path.with_suffix(
                f".{datetime.now().strftime('%Y%m%d-%H%M%S')}.bak"
            )
            copyfile(self.path, nml_backup)

        self.tree.write(
            self.path,
            encoding="utf-8",
            xml_declaration=True,
            standalone=False,
        )
        log.debug(f"Written collection changes to '{self.path}'")

    # ------------------------ LibraryCollection protocol ------------------------ #

    @property
    def playlists(self) -> Iterable[NMLPlaylist]:
        """Get all playlists in the NML file as NMLPlaylist objects."""
        for node in self._playlist_nodes():
            pl = NMLPlaylist(self, node)
            if pl.name.startswith("_"):
                continue
            yield pl

    @overload
    def get_playlist(
        self, *, id: PlaylistID | str | UUID | None = None
    ) -> NMLPlaylist | None: ...
    @overload
    def get_playlist(self, *, name: str | None = None) -> NMLPlaylist | None: ...

    def get_playlist(
        self,
        *,
        id: PlaylistID | str | UUID | None = None,
        name: str | None = None,
    ) -> NMLPlaylist | None:
        """Get a specific playlist.

        Exactly one of the kwargs must be given. Either search by name or by uuid.

        If Ids are not found this raises, but if names are not found it retuns None.
        """
        if (name is None) == (id is None):
            raise ValueError("Exactly one of name or id must be provided")

        # resolve name via user playlists
        if name is not None:
            s_name = sanitize_plist_name(name)
            if s_name != name:
                log.warning(
                    f"Playlist name changed from `{name}` to `{s_name}`"
                    " to avoid issues with Traktor.",
                )

            root_node = self._get_playlist_root_node_by_name(s_name)

            if root_node is None:
                log.debug(f"No playlist found for name={name!r}")
                return None

            return NMLPlaylist(self, root_node)

        assert id is not None

        # normalize into PlaylistID
        if isinstance(id, PlaylistID):
            playlist_id = id
        else:
            try:
                playlist_id = NMLPlaylistID.parse(id)
            except ValueError:
                log.warning(f"Invalid playlist id format: {id!r}")
                return None

        # enforce traktor boundary
        if not isinstance(playlist_id, NMLPlaylistID):
            raise TypeError(f"Expected NMLPlaylistID, got {type(playlist_id).__name__}")

        root_node = self._get_playlist_root_node_by_uuid(str(playlist_id))
        if root_node is None:
            log.debug(f"No playlist found for id={id!r}")
            return None

        return NMLPlaylist(self, root_node)

    def create_playlist(
        self,
        name: str,
        description: str | None = None,
        tracks: Sequence[NMLTrack] | None = None,
    ):
        root_node = NMLPlaylist._create_root_node(name)

        # Insert under playlists root
        subnodes = self.tree.xpath(
            ".//PLAYLISTS/NODE[@TYPE='FOLDER'][@NAME='$ROOT']/SUBNODES"
        )
        if len(subnodes) == 0:
            raise ValueError("Could not find SUBNODES in $ROOT folder in NML file")
        subnodes_el = subnodes[0]
        subnodes_el.append(root_node)

        # Increment count in library
        count_raw = subnodes_el.get("COUNT", "0")
        try:
            count = int(count_raw)
        except ValueError:
            log.warning(f"Invalid SUBNODES COUNT value: {count_raw!r}, treating as 0")
            count = 0
        subnodes_el.set("COUNT", str(count + 1))

        # The node is new, so its first commit has to reach the file even if
        # the playlist stays empty.
        pl = NMLPlaylist(self, root_node, persisted=False)

        with pl.edit():
            # Description not supported
            # pl.description = description
            if tracks:
                pl.tracks = tracks

        return pl

    def _playlist_nodes(self) -> Iterable[_Element]:
        """Get all playlists in the NML file."""
        nodes = self.tree.xpath(".//NODE[@TYPE='PLAYLIST']")
        return nodes

    def _get_playlist_root_node_by_uuid(self, uuid: str) -> _Element | None:
        """Get a playlist by uuid."""

        node = self.tree.xpath(
            f".//NODE[@TYPE='PLAYLIST']/*[@UUID={xpath_string_escape(uuid)}]/.."
        )
        if len(node) > 0:
            return node[0]
        else:
            return None

    def _get_playlist_root_node_by_name(self, name: str) -> _Element | None:
        node = self.tree.xpath(
            f".//NODE[@TYPE='PLAYLIST'][@NAME={xpath_string_escape(name)}]"
        )
        if len(node) > 0:
            return node[0]
        else:
            return None

    # --------------------------- IDLookup protocol ------------------------------ #

    def find_by_ids(self, ids: Iterable[TrackID]) -> NMLTrack | None:
        """Find a track by its identifiers.

        Only FilePath lookups are supported.
        """
        for tid in ids:
            if isinstance(tid, FilePath):
                return self.find_by_traktor_path(NMLPath.from_path(tid.path))
        return None

    def find_by_traktor_path(self, traktor_path: NMLPath) -> NMLTrack | None:
        """Find a track by its file path.

        The volume id is ignored, playlist paths only contain the volume name.
        """
        return self._track_index().get(traktor_path)

    # --------------------------- InfoLookup protocol ---------------------------- #

    def find_by_info(self, info: TrackInfo) -> Iterable[NMLTrack]:
        """Find tracks by metadata, scanning the collection.

        Every supplied, non-empty field must match as a case-insensitive substring;
        artists and albums match if any requested value is contained in any value of
        the track. Results preserve collection order.

        TODO: make this behaviour consistent across services.
        """
        title = (info.get("title") or "").casefold()
        artists = {a.casefold() for a in info.get("artists") or [] if a}
        albums = {a.casefold() for a in info.get("albums") or [] if a}

        if not (title or artists or albums):
            return

        def matches(needles: set[str], candidates: Iterable[str]) -> bool:
            folded = [c.casefold() for c in candidates]
            return any(n in c for n in needles for c in folded)

        for track in self.tracks:
            if title and title not in (track.title or "").casefold():
                continue
            if artists and not matches(artists, track.artists):
                continue
            if albums and not matches(albums, track.albums):
                continue
            yield track

    # --------------------------- TrackStream protocol --------------------------- #

    @property
    def tracks(self) -> Iterable[NMLTrack]:
        entries = self._collection.findall("ENTRY")
        for entry in entries:
            yield NMLTrack(entry)

    def __len__(self) -> int:
        collection = self.tree.find("COLLECTION")
        if collection is None:
            return 0

        n_str = collection.get("ENTRIES", 0)
        return int(n_str)

    # ---------------------------------- Helper ---------------------------------- #

    def _track_index(self) -> dict[NMLPath, NMLTrack]:
        """Return a path index for the collection, building the cache on first use."""
        if self._track_index_cache is None:
            index: dict[NMLPath, NMLTrack] = {}
            for track in self.tracks:
                index.setdefault(track.traktor_path, track)
            self._track_index_cache = index
        return self._track_index_cache

    @property
    def _collection(self):
        collection = self.tree.find("COLLECTION")
        if collection is None:
            raise ValueError("Could not find COLLECTION in NML file")
        return collection

    def insert_track(self, track: NMLTrack | NMLPlaylistTrack, force: bool = False):
        """
        Insert a track into the xml, if not present yet.

        This is needed when you want a playlist to contain a track for which you know
        it exists on the target disk, but it was not imported into Traktor yet.
        Traktor will then load the track's metadata when its first loaded into a deck.

        You can force insertion to avoid the check for existence (which is done via
        the track's file-path and volume)
        """

        existing = self.find_by_traktor_path(track.traktor_path)
        if existing is not None and not force:
            log.debug(
                f"Found existing track for {track.traktor_path}, skipping insertion."
            )
            return existing

        # Keep this deliberately "old" so Traktor will refresh metadata/cover on load.
        # Any date in the past works; using epoch date is explicit and stable.
        # See https://github.com/metasauce/plistsync/issues/54
        collection = self._collection
        entry = etree.SubElement(collection, "ENTRY")
        entry.set("MODIFIED_DATE", "2008/10/16")
        entry.set("MODIFIED_TIME", "0")

        entry.append(track.traktor_path.to_nml_location())
        # This does not deal with the volume ids yet:
        # For playlist tracks we have no volume ids, but library entries always
        # have them afaik. If we wanted to be more precise, we should check the
        # library for an occurence of the volume by name and use that volumes' id.

        info = etree.SubElement(entry, "INFO")
        info.set("IMPORT_DATE", date.today().strftime("%Y/%-m/%-d"))

        mod_info = etree.SubElement(entry, "MODIFICATION_INFO")
        mod_info.set("AUTHOR_TYPE", "user")

        # Keep COLLECTION/ENTRIES in sync
        count = int(collection.get("ENTRIES", "0"))
        collection.set("ENTRIES", str(count + 1))
        inserted = NMLTrack(entry)
        if self._track_index_cache is not None:
            self._track_index_cache.setdefault(inserted.traktor_path, inserted)

        log.debug(f"Inserted track into COLLECTION: {inserted.traktor_path}")
        return inserted
