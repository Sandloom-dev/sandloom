### Fixed

- `sandloom add consumer` now refuses `--field name:type` when `type` differs from the producer's annotation (naming the producer's type) instead of writing a mismatched view field that fails SANDLOOM-C025 on `sandloom generate`.
- `sandloom add consumer` now reads literal defaults from `Field(default=...)` (and positional `Field(...)`) on a producer event class instead of refusing the channel as having a computed default.
- For a hand-written exported event schema, `sandloom add consumer` now writes optional properties without a `default` key as `T | None = None` (importing `T` and generating a valid sample value in the scaffolded test) and accepts JSON integer defaults on `number` properties as `float` literals.
