<<COMMON>>

Task: transcribe the class header below into one ClassMetadata object.

- name, category: the NAME and CATEGORY attributes on the MODULE_CLASS line.
- last_modified_by: the `user=` value on the header line. last_modified_at: the date-time inside the comment after `time=` (for example `29-Aug-2025 07:56:50`), without quotes or comment markers.
- description, period (integer), type, sub_type, primary_control_display, instrument_area_display, detail_display, electronic_signature_policy: the DESCRIPTION, PERIOD, TYPE, SUB_TYPE, PRIMARY_CONTROL_DISPLAY, INSTRUMENT_AREA_DISPLAY, DETAIL_DISPLAY and ELECTRONIC_SIGNATURE_POLICY properties. An empty string stays an empty string.
- nvm: the NVM property as a boolean.
- provenance.block_path: `HEADER`.

Chunk `HEADER`:
```
<<CHUNK>>
```

Return JSON matching this JSON Schema:
<<SCHEMA>>
