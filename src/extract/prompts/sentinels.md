<<COMMON>>

Task: transcribe the sentinel monitor links below. The blocks are named `FAIL_MONITOR/SENTINEL_ENG/SM_DESC_nn`, `SM_CND_nn` and `SM_FAIL_nn`; the three with the same nn describe one sentinel, `SM_nn`. Return one object per nn that appears, in order of nn.

- slot: `SM_nn`, for example `SM_01`.
- monitored: the REF value of `SM_DESC_nn`, for example `/EM_AGIT`.
- condition_ref: the REF value of `SM_CND_nn`, for example `//#EM_AGIT#/FAILURE`.
- failed_ref: the REF value of `SM_FAIL_nn`, or null if there is none for that nn.
- configured: false if condition_ref contains `#DUMMY#`, otherwise true.
- provenance.block_path: `SENTINELS/SM_nn`.

Chunk `SENTINELS`:
```
<<CHUNK>>
```

Return JSON matching this JSON Schema:
<<SCHEMA>>
