User's change request, verbatim:

send the Content-Type fix and the missing decisions through the factory as a change request

---
Reference context (added by the orchestrator; the user's words above are the request):

Part A, "the Content-Type fix": rounds/7/review.md, Critical logic 1 and Gate review item 4.
A JSON body labelled `text/plain`, or sent with two `Content-Type` headers
(`application/json, text/plain`), is text-scanned, so a `@`-escaped email passes even
under `email: block` (reproduced by the reviewer). The review offers two hardenings:
(1) try `json.loads` whenever the body starts with `{` or `[`, whatever the header says;
(2) reject a repeated Content-Type header with 400.
Which one (or both) the user wants was not stated.

Part B, "the missing decisions": rounds/7/review.md asks that these user decisions be
recorded in requirements.md's Change log and in design.md (A7, Body handling). The questions
and the user's answers, verbatim:

1. Round 2. Question: rounds/2/review.md required change 1 offers two fixes for the JSON
   re-encode / deep-nesting fallback: (1) reject with 400, or (2) keep the JSON scan's counts.
   User's answer, verbatim: "Reject with 400"

2. Round 3 (already in feedback-1.md). Question: rounds/3/review.md finding 1 (JSON body with
   bare NaN/Infinity skips JSON decoding). Options: (1) parse NaN/Infinity and scan the decoded
   strings like any JSON, or (2) always reject such bodies with 400.
   User's answer, verbatim: "Parse and scan"

3. Round 6. Question: should round 7 also fix the BOM/charset nit from rounds/6/review.md?
   Proposal shown to the user: decode JSON bodies with `utf-8-sig` (strips a UTF-8 BOM) so they
   get the full JSON scan; JSON declared in UTF-16 or any other charset gets 400.
   User's answer, verbatim: "Yes, include it"

All three are already implemented (round 7 gate PASS); only the documents are missing them.
