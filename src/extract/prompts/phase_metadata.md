<<COMMON>>

Task: transcribe the phase class header below into one PhaseMetadata object.

- name, category: the NAME and CATEGORY attributes on the BATCH_EQUIPMENT_PHASE_CLASS line.
- last_modified_by: the `user=` value on the header line. last_modified_at: the date-time inside the comment after `time=` (for example `04-Nov-2025 18:01:37`), without quotes or comment markers.
- description: the DESCRIPTION property. partners: the PARTNERS property as an integer.
- electronic_signature_policy: the ELECTRONIC_SIGNATURE_POLICY property.
- provenance.block_path: `HEADER`.

Chunk `HEADER`:
```
<<CHUNK>>
```

Return JSON matching this JSON Schema:
<<SCHEMA>>
