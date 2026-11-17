<<COMMON>>

Task: transcribe the transitions of command `<<BLOCK>>` and its default enabled setting.

- enabled_default: the CV of the `ATTRIBUTE_INSTANCE NAME="ENABLED"` below, as a boolean.
- transitions: one per `TRANSITION`, in source order: name, description = DESCRIPTION, expression = EXPRESSION copied character for character.
- provenance.block_path of each transition: `<<BLOCK>>/<transition name>`.

The enabled setting and the transitions, exactly as in the export:
```
<<CHUNK>>
```

Return JSON matching this JSON Schema:
<<SCHEMA>>
