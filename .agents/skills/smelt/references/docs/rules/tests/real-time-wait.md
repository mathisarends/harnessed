# tests/real-time-wait

A test or fixture sleeps for a fixed time.

- **Category:** tests
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** warning
- **Automatic fix:** none; repair by hand
- **Guide:** Wait for an event, future or queue, or inject a clock; do not sleep
- **Smell:** The sleep gives background work time to finish, or lets a real timeout expire.
- **No smell:** A suite against a real device, browser or recording may need time to pass; exempt its directory with one reasoned ignore entry instead of a suppression for each sleep.
- **Fix:** Wait for an event, future or queue the code signals, or inject a clock; a shorter sleep is not a fix.

## Why

A fixed sleep guesses how long the code needs. Too short, the test fails on a loaded machine; long enough, every run pays for it. The review recognizes time.sleep and awaited asyncio.sleep, anyio.sleep and trio.sleep, including import aliases, in tests, pytest fixtures, unittest and xunit setup functions, and in same-file helpers that a test calls, awaits or passes to asyncio.run. sleep(0) only yields and is allowed. So are sleeps that simulate something slow: in nested functions and lambdas handed to the code under test, in methods other than tests and setup functions, in coroutines passed to create_task or wait_for, and inside pytest.raises or assertRaises, where the expected error interrupts them. Tests that use trio's autojump_clock or mock_clock skip the time and are not reported. A sleep in a loop that waits for a state is not reported, because such loops mostly wait for a browser, server or database that sends no signal: a while loop whose condition reads a state, and an endless while loop or a loop over range, itertools.count or itertools.repeat that a branch or a successful try leaves with break or return. A sleep in a loop with a fixed count or duration and no conditional exit is reported. Helpers in other files, further helper calls and durations that are zero only at run time are not inferred.

## Bad

```python
async def test_publishes_the_order():
    bus = Bus()
    received = []
    bus.subscribe(received.append)
    await bus.publish('order-1')
    await asyncio.sleep(0.05)
    assert received == ['order-1']
```

## Good

```python
async def test_publishes_the_order():
    bus = Bus()
    received = asyncio.Queue()
    bus.subscribe(received.put_nowait)
    await bus.publish('order-1')
    async with asyncio.timeout(1):
        assert await received.get() == 'order-1'
```

## How to fix

Wait for an asyncio.Event, future, queue or task that the code signals, with a deadline around it. For code that waits by itself, inject a clock or a sleep function and advance it. A shorter sleep is not a fix: it makes the test less reliable.

## Config

- `rules`
- `tests.quality_exclude`

Explain it in the terminal with `smelt explain tests/real-time-wait`.
