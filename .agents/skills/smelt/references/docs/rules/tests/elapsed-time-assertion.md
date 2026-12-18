# tests/elapsed-time-assertion

A test asserts how long the code took.

- **Category:** tests
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** warning
- **Automatic fix:** none; repair by hand
- **Guide:** Assert events or call counts, not how long the code took
- **Smell:** The limit stands for a behaviour the test could check directly, such as caching, concurrency or an early return.
- **No smell:** A benchmark measures time on purpose; keep it in a separate suite that tests.quality_exclude lists, or give its suppression that reason.
- **Fix:** Assert the events or the number of calls that make the code fast; measure speed in a separate benchmark suite.

## Why

Run time depends on the machine and its load, so an upper limit fails at random and a lower limit makes every run wait. The review recognizes assert comparisons and unittest comparison assertions on the difference of two clock readings: time.time, monotonic, perf_counter and process_time with their _ns variants, timeit.default_timer, the asyncio loop's time, anyio and trio current_time, and datetime.now or utcnow. The readings and the difference can have names, be converted with arithmetic, round, int, float, abs or total_seconds, or come from a same-file helper that returns the time it measured. Comparing a reading with a deadline, such as assert monotonic() < deadline, is allowed, and so is comparing it with a timestamp the code recorded. Tests that patch or freeze the clock, or use trio's autojump_clock or mock_clock, are not reported. Timer objects, durations the code reports about itself, readings kept in containers and helpers in other files are not inferred.

## Bad

```python
async def test_loads_pages_in_parallel():
    start = perf_counter()
    await load(['a', 'b', 'c'])
    assert perf_counter() - start < 0.2
```

## Good

```python
async def test_loads_pages_in_parallel():
    client = FakeClient(release_after=3)
    async with asyncio.timeout(1):
        await load(['a', 'b', 'c'], client)
    assert client.most_open_requests == 3
```

## How to fix

Assert what makes the code fast or slow: the number of calls, the order of events, or that work overlaps. Inject a clock to check a delay. Move real speed measurements to a separate benchmark suite. A wider limit is not a fix.

## Config

- `rules`
- `tests.quality_exclude`

Explain it in the terminal with `smelt explain tests/elapsed-time-assertion`.
