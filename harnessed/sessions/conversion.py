from collections.abc import Iterable, Iterator

from pydantic.dataclasses import dataclass

from harnessed.errors import SessionFormatError
from harnessed.events import Approval, DurableEvent, Inbox, Model, Session
from harnessed.events.unions import SESSION_EVENT_TYPES
from harnessed.models.assets import AssetValue, MemoryAssets
from harnessed.models.values import JSONMapping, to_dict

from .commit import SessionCommit
from .documents import STORAGE_CONFIG, StoredDocument, decode
from .files import MemoryFiles, TextValue
from .log import SessionLog
from .state import SessionState

_EXTENSION = "journal.extension"
_REQUEST = "journal.request"


@dataclass(frozen=True, config=STORAGE_CONFIG)
class _Snapshot:
    session_id: str
    sequence: int
    state: SessionState
    control: Session.ControlChangedEvent
    seed: tuple[Inbox.AddedEvent | Approval.RequestedEvent | Approval.ResolvedEvent, ...] = ()
    assets: tuple[AssetValue, ...] = ()
    files: tuple[TextValue, ...] = ()


@dataclass(frozen=True, config=STORAGE_CONFIG)
class _Entry:
    sequence: int
    record: JSONMapping
    assets: tuple[AssetValue, ...] = ()
    files: tuple[TextValue, ...] = ()


def convert_session(
    snapshot: StoredDocument, journal: Iterable[StoredDocument] = ()
) -> SessionCommit:
    """Convert a session stored by Harnessed 0.37 into its first commit.

    Pass the stored ``SessionSnapshot`` and ``JournalEntry`` documents, then give
    the commit to the new store's ``write``. An open turn stays open and waits
    for ``resume()``. Messages the snapshot no longer held, because compaction
    had replaced them, are not recovered. Application events are skipped.
    """
    base = decode(_Snapshot, snapshot, name="0.37 session snapshot")
    entries = sorted(
        (decode(_Entry, document, name="0.37 journal entry") for document in journal),
        key=lambda entry: entry.sequence,
    )
    entries = [entry for entry in entries if entry.sequence >= base.sequence]
    if [entry.sequence for entry in entries] != list(
        range(base.sequence, base.sequence + len(entries))
    ):
        raise SessionFormatError("The journal does not continue its snapshot")
    files = {value.key: value for value in (*base.state.files, *base.files)}
    files.update((value.key, value) for entry in entries for value in entry.files)
    assets = [*base.state.assets, *base.assets]
    assets.extend(value for entry in entries for value in entry.assets)
    log = SessionLog.recording(
        base.session_id,
        state=base.state,
        assets=MemoryAssets(tuple(assets)),
        files=MemoryFiles(tuple(files.values())),
    )
    log.replay((*base.seed, base.control), position=base.sequence)
    for entry in entries:
        log.replay(_events(entry), position=entry.sequence)
    log.replay((), position=base.sequence + len(entries))
    return log.pending_commit()


def _events(entry: _Entry) -> Iterator[DurableEvent]:
    record = to_dict(entry.record)
    kind = record.get("type")
    if kind == _EXTENSION:
        return
    if kind == _REQUEST:
        # The conversation already holds the messages that the request repeated.
        yield decode(Model.RequestedEvent, record["event"], name="0.37 model request")
        return
    event = SESSION_EVENT_TYPES.get(str(kind))
    if event is None:
        raise SessionFormatError(f"Unknown 0.37 journal record {kind!r}")
    yield decode(event, record, name=f"0.37 {kind} record")


__all__ = ["convert_session"]
