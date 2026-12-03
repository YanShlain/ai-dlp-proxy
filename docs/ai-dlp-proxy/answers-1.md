Answer to questions about the Functional requirements:

1. YAML
2. reject impossible numbers. Add a section to the dedicated document what is SSN, and what are the valid numbers including link to the some official web site.
3. This is a security gate, if I understand correctly we should not forward anything unscanned. Hence the decision is to reject body larger than the scan limit (default limit 10 MB) with a HTTP 413 error code. Add the max limit configurable. 
4. We need to scan everything
5. request bodies only. 
6. the proxy won't start until every type is listed. a missing file is a startup error, so the proxy never runs without a policy.
7. put the type list inside an Anthropic-style error envelope
8. scan the decoded string


Answer to Non-functional requirements question:
N4. Its out of the scope in this stage
N5. No performance tests at this stage
