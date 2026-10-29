<<COMMON>>

Task: transcribe ONE branch of the failure logic. Code has already split the logic into branches and worked out how each one is reached; you only copy three pieces of text out of this branch.

This is branch <<ORDER>> of <<TOTAL>>, in evaluation order. It is only reached when these enclosing conditions hold (already determined, for context only, do not return them): <<VIA>>

The source text of this branch's IF and THEN part (quotes appear as written in the expression):
```
<<CHUNK>>
```

Return three strings:
- condition: the text between `IF` and `THEN`, exactly as written. Whitespace between lines may be collapsed to single spaces.
- fail_value: the right-hand side of `FAIL :=`, without the trailing semicolon. Example: `'_EM_FAILURES:Device Failure'`.
- failure_text: the right-hand side of the assignment to `'^/FAILURE.CV'`, without the trailing semicolon, exactly as written, including its quotes and any `+` joins. Example: for `'^/FAILURE.CV' := "Too slow";` return `"Too slow"` (a JSON string containing the quote characters). Return an empty string only if there is no such assignment in this text.
- provenance.block_path: not needed here.

Return JSON matching this JSON Schema:
<<SCHEMA>>
