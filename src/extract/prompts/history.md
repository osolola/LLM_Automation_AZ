<<COMMON>>

Task: transcribe every history data point below. Each `ATTRIBUTE_INSTANCE` holds one `HISTORY_DATA_POINT`, in source order.

- parameter: `<instance NAME>.<FIELD>` (for example `A_PV.CV`).
- enabled, compression_enabled: booleans from ENABLED and COMPRESSION_ENABLED.
- sample_period_seconds: SAMPLE_PERIOD_SECONDS. record_at_least_every_minutes: RECORD_AT_LEAST_EVERY_MINUTES. deviation_limit: DEVIATION_LIMIT_FOR_COMPRESSION (a number).
- data_characteristic: DATA_CHARACTERISTIC exactly as written (for example `CONTINUOUS`). data_representation: DATA_REPRESENTATION exactly as written.
- provenance.block_path: `HISTORY/<instance NAME>`.

Chunk `HISTORY`:
```
<<CHUNK>>
```

Return JSON matching this JSON Schema:
<<SCHEMA>>
