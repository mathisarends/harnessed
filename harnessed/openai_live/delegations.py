class PendingDelegations:
    def __init__(self) -> None:
        self._expected: dict[str, str] = {}

    def expect(self, message_id: str, *, delegation_id: str) -> None:
        self._expected[message_id] = delegation_id

    def claim(self, message_id: str, *, default: str | None) -> str | None:
        return self._expected.pop(message_id, default)
