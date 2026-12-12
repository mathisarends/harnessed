from .contracts import FilesystemBackend, SearchResult


async def search_files(
    fs: FilesystemBackend, query: str, *, pattern: str = "**/*", limit: int = 100
) -> SearchResult:
    """Implement the bounded literal-search contract using individual filesystem calls.

    Remote backends should implement grep in their runtime to avoid round trips
    per file. This fallback propagates read errors except invalid UTF-8.
    """
    if not query or not 1 <= limit <= 500:
        raise ValueError("Search requires a non-empty query and a limit in [1, 500]")
    hits: list[str] = []
    notes: list[str] = []
    scanned = 0
    paths = await fs.glob(pattern, limit=1001)
    if len(paths) > 1000:
        notes.append("Path limit reached; narrow the glob pattern to search further.")
    for path in paths[:1000]:
        if (await fs.stat(path)).is_dir:
            continue
        try:
            text = await fs.read(path, limit=200_001)
        except UnicodeError:
            continue
        scanned += 1
        if len(text) > 200_000:
            notes.append(f"{path.as_posix()}: only the first 200000 characters were searched.")
        for number, line in enumerate(text[:200_000].splitlines(), 1):
            if query in line:
                preview = line[:1000] + (" [line truncated]" if len(line) > 1000 else "")
                hits.append(f"{path.as_posix()}:{number}: {preview}")
                if len(hits) == limit:
                    notes.append("Match limit reached; narrow the query or pattern.")
                    return SearchResult(tuple(hits), scanned, tuple(notes))
    return SearchResult(tuple(hits), scanned, tuple(notes))
