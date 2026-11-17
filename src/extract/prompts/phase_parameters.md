<<COMMON>>

Task: transcribe every phase parameter below, in source order. Each `BATCH_PHASE_PARAMETER` block is one parameter. Ignore any `BATCH_MESSAGE` block.

- name: the NAME attribute. type: the TYPE attribute. direction: the DIRECTION attribute. group: the GROUP property.
- description: the DESCRIPTION property, or null when the parameter has none.
- provenance.block_path: `PHASE_PARAMETERS/<name>`.

Chunk `PHASE_PARAMETERS`:
```
<<CHUNK>>
```

Return JSON matching this JSON Schema:
<<SCHEMA>>
