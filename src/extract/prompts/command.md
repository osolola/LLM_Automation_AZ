<<COMMON>>

Task: transcribe one command composite (a sequential function chart) into one Command object.

The command-set enumeration, as extracted earlier: <<ENUMERATION>>

- block: the NAME of the FUNCTION_BLOCK on the first line (for example `COMMAND_00002`).
- enum_value: the integer formed by the trailing digits of block (COMMAND_00002 gives 2). name: look that integer up in the enumeration above and copy the name exactly (for value 2, the name listed against 2). The name comes ONLY from that enumeration: never from a DESCRIPTION, a step name or the text of the composite.
- enabled_default: the CV of the `ATTRIBUTE_INSTANCE NAME="ENABLED"` inside the resolved definition, as a boolean.
- steps: one per `STEP`, in source order. name = STEP NAME, description = DESCRIPTION, is_initial = true only when the STEP NAME equals the `INITIAL_STEP` property of the SFC_ALGORITHM.
- actions: one per `ACTION` in the step, in source order, including the one named `EXIT`. The `EXIT` action is an ordinary action: fill in all its fields like the others. id = ACTION NAME, description = DESCRIPTION, qualifier = QUALIFIER, expression = EXPRESSION, confirm_expression = the CONFIRM_EXPRESSION string, delay_expression = the DELAY_EXPRESSION string. If the action has these properties you must return them; use null only when the property is not there (a plain numeric DELAY_TIME is not a delay_expression: use null). An expression keeps everything inside its quotes, including `(* ... *)` comments, even when a comment comes first or last. Never drop or shorten a comment.
- transitions: one per `TRANSITION`, in source order: name, description, expression = EXPRESSION.
- provenance.block_path: command `<block>`, step `<block>/<step name>`, action `<block>/<step name>/<action id>`, transition `<block>/<transition name>`.

Chunk `<<CHUNK_ID>>` (the FUNCTION_BLOCK, followed by the definition it points at):
```
<<CHUNK>>
```

Return JSON matching this JSON Schema:
<<SCHEMA>>
