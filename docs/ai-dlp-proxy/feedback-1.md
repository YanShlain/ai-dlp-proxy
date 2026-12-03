Question: rounds/3/review.md finding 1 (JSON body with bare NaN/Infinity skips JSON decoding). Options: (1) parse NaN/Infinity and scan the decoded strings like any JSON (block -> 403; redaction needed -> re-encode fails -> existing 400; clean/log -> forward unchanged), or (2) always reject such bodies with 400.

User's answer, verbatim:

Parse and scan
