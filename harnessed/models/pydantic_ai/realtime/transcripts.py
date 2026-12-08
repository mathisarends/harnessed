from typing import NamedTuple


class TranscriptUpdate(NamedTuple):
    text: str
    appended: str


def fold_transcript(current: str, text: str, *, final: bool) -> TranscriptUpdate:
    """Fold a transcript event into the text so far.

    A partial event carries a delta. A final event carries the whole text: when it
    extends the deltas only its new suffix is appended, otherwise it replaces them.
    Deltas already streamed cannot be taken back, so a replacement appends nothing.
    """
    if not final:
        return TranscriptUpdate(current + text, text)
    if text.startswith(current):
        return TranscriptUpdate(text, text[len(current) :])
    stripped = current.strip()
    if stripped and text.strip().startswith(stripped):
        # Providers trim the final snapshot that their deltas started with a space.
        return TranscriptUpdate(text, text.strip()[len(stripped) :])
    return TranscriptUpdate(text, "")
