<<COMMON>>

Task: transcribe the hold conditions below. There is one hold condition per `HMnn/T_EXPRESSION` block (nn = 01 to 16), in source order. The `CND_DESC/T_EXPRESSION` block holds the descriptions.

- slot: `HM_nn`, for example `HM_01` for the block named `HM01/T_EXPRESSION`.
- description: the text assigned to `'^/HMnn/DESC.CV'` in the CND_DESC block (for example `Module Ownership Lost` or `Not Used`), without the quotes around it.
- expression: the EXPRESSION of the `HMnn/T_EXPRESSION` block, copied character for character, line breaks included.
- configured: true unless the expression is only the constant `FALSE`.
- provenance.block_path: `HOLD_CONDITIONS/HMnn`, for example `HOLD_CONDITIONS/HM01`.

Chunk `HOLD_CONDITIONS`:
```
<<CHUNK>>
```

Return JSON matching this JSON Schema:
<<SCHEMA>>
