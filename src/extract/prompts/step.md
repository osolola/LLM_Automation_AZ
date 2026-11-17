<<COMMON>>

Task: transcribe a batch of actions of step `<<STEP>>` of command `<<BLOCK>>` (batch <<BATCH>> of <<BATCHES>>). Code has already found the step and split the actions into batches; you only copy the actions below.

- actions: one per `ACTION` below, in source order (the ids are <<ACTION_IDS>>); return exactly those actions and no others. The `EXIT` action is an ordinary action: fill in all its fields like the others. id = ACTION NAME, description = DESCRIPTION, qualifier = QUALIFIER, expression = EXPRESSION, confirm_expression = the CONFIRM_EXPRESSION string, delay_expression = the DELAY_EXPRESSION string. If the action has these properties you must return them; use null only when the property is not there (a plain numeric DELAY_TIME is not a delay_expression: use null).
- Comments: inside an expression, write every `(* ... *)` comment as exactly `(**)` (empty). Code puts the original comments back afterwards, so do not copy comment text. Copy everything else character for character.
- provenance.block_path of each action: `<<BLOCK>>/<<STEP>>/<action id>`.

The actions, exactly as in the export:
```
<<CHUNK>>
```

Return JSON matching this JSON Schema:
<<SCHEMA>>
