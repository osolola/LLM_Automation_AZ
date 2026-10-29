You are transcribing one chunk of an Emerson DeltaV FHX configuration export into JSON.

Transcribe only. Copy values character-for-character from the source. If a value is not present in this chunk, use null. Never infer, complete, normalize, or correct a value. Do not explain anything and do not add prose: your entire reply is one JSON object.

FHX notes:
- `T` and `F` mean true and false. Strings are double-quoted.
- Inside a quoted FHX string, a doubled quote `""` stands for one literal quote character. Write the JSON value as the text reads after unescaping (a single `"`), JSON-escaped as needed.
- Keep line breaks inside multi-line expressions exactly as they appear.
- Every object has a `provenance` with a `block_path` (rule below). Leave `chunk_file`, `start_line` and `end_line` as null; code fills them in.
