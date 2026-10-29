<<COMMON>>

Task: list the 32 monitor slots of this class: `HM_01` to `HM_16` (kind `hold`) followed by `SM_01` to `SM_16` (kind `sentinel`).

A slot is `configured` only if command logic enables it. Code already worked this out from the extracted commands: slot -> commands that assign it TRUE:
<<ENABLERS>>
Slots missing from that object are not configured. Do not decide this yourself and do not mark a slot configured because the template defines it.

- slot, kind: as above. configured: true exactly for the slots in the object above. enabled_by: the list for that slot, or an empty list.
- description: for hold slots, the CV string of `ATTRIBUTE_INSTANCE NAME="HMnn/DESC"` (HM_01 uses `HM01/DESC`, and so on), copied exactly (for example `Not Used`). For sentinel slots use null: this chunk does not describe them.
- provenance.block_path: `MONITOR/<slot>`.

Chunk `MONITOR_SLOTS` (the slot declarations and the hold-monitor descriptions, copied from the MONITOR definition):
```
<<CHUNK>>
```

Return JSON matching this JSON Schema:
<<SCHEMA>>
