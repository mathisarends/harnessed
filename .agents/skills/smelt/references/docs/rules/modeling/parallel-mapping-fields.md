# modeling/parallel-mapping-fields

Mapping fields of one class share a key and are changed by the same methods.

- **Category:** modeling
- **Activation:** explicit — Enable by rule setting or --select.
- **Severity when active:** hint
- **Automatic fix:** none; repair by hand
- **Guide:** Store values that share a key and change together as one record per key, not in parallel mappings
- **Smell:** A later change updates one mapping and leaves a stale entry in the other.
- **No smell:** Keep independent caches and secondary indexes in separate mappings.
- **Fix:** Store one record per key in a single mapping.

## Why

A registry that stores a device in _devices and its source in _device_entries has to keep both mappings in step. A later change that updates one of them leaves a stale entry behind. This opt-in design review needs two facts. One method uses the fields with the same key: a name bound once in the method, in self._x[key], get(key), pop(key), setdefault(key, ...) or as the key of a loop over self._x.items(). And every method outside __init__ and __post_init__ that changes one field changes the others in the same ways, which are setting a key, setdefault, removing a key, update, clear and replacing the mapping. A branch of such a method may still change only one of them. The fields are annotated as a dict or Mapping in the class body or on self, also through a project alias. Each group of fields is reported once, at its first declaration. Fields that change differently, such as a cache and its requests in flight or a table of locks filled with setdefault, fields that no method changes, keys with the same spelling but separate bindings, other receivers than self and tests are not reported. The rule does not see changes made from another class and cannot prove that the fields form one record.

## Bad

```python
class Entity:
    def __init__(self) -> None:
        self.values: dict[str, object] = {}
        self.updated_at: dict[str, datetime] = {}

    def merge(self, payload: Mapping[str, object], at: datetime) -> None:
        for key, value in payload.items():
            self.values[key] = value
            self.updated_at[key] = at
```

## Good

```python
@dataclass(frozen=True, slots=True)
class Reading:
    value: object
    updated_at: datetime

class Entity:
    def __init__(self) -> None:
        self.readings: dict[str, Reading] = {}

    def merge(self, payload: Mapping[str, object], at: datetime) -> None:
        for key, value in payload.items():
            self.readings[key] = Reading(value, at)
```

## How to fix

Review whether the entries share a lifetime. If they do, store one record per key in a single mapping and update every reader and writer in the same change. Keep the behavior for missing keys, the order of updates and any cleanup of removed entries. Move only the reported fields: whether another mapping with the same keys belongs to the record is a separate decision. Independent caches and secondary indexes may stay separate with a reasoned suppression. No automatic rewrite is performed.

## Config

- `rules`
- `overrides`

Explain it in the terminal with `smelt explain modeling/parallel-mapping-fields`.
