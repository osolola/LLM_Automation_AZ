<<COMMON>>

Task: transcribe every alarm below. Each `ATTRIBUTE_INSTANCE` in the chunk is one alarm, in source order.

- parameter: the instance NAME. priority: PRIORITY_NAME. alarm_type: ATYP. enabled: ENAB as a boolean. alm_attr: ALMATTR.
- param1: the PARAM1 string, param2: the PARAM2 string. Copy them whenever they are non-empty, even when they look like a parameter path (for example `PARAM1="ABC/DEF"` gives `"param1": "ABC/DEF"`). Use null only when PARAM1 or PARAM2 is absent or is an empty string.
- exposed: the `EXPOSE` property of the instance as a boolean; false when it is absent.
- provenance.block_path: `ALARMS/<parameter>`.

Chunk `ALARMS`:
```
<<CHUNK>>
```

Return JSON matching this JSON Schema:
<<SCHEMA>>
