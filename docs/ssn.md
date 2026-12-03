# US Social Security Numbers (SSN)

A Social Security Number is a nine-digit number that the US Social Security Administration (SSA)
issues to citizens, permanent residents and some temporary workers. It identifies a person for
taxes, benefits and credit, so it is a classic piece of sensitive personal data.

## Structure

An SSN is written `AAA-GG-SSSS`:

- `AAA` is the area number (3 digits),
- `GG` is the group number (2 digits),
- `SSSS` is the serial number (4 digits).

Before June 2011 the area number was tied to the state where the number was issued, and group
numbers were handed out in a fixed order. Since 25 June 2011 the SSA assigns numbers at random
("SSN randomization"), so the digits no longer say anything about place or date of issue.

Official source: https://www.ssa.gov/employer/randomization.html

## Numbers that are never issued

The SSA never issues, before or after randomization:

| Part | Invalid values | Why |
|---|---|---|
| Area | `000` | reserved, never assigned |
| Area | `666` | excluded by the SSA |
| Area | `900`-`999` | reserved (900-999 were used for Individual Taxpayer Identification Numbers, which are not SSNs) |
| Group | `00` | never assigned |
| Serial | `0000` | never assigned |

Every other combination, for example `001-01-0001`, `665-01-0001` or `899-12-3456`, is a
possible SSN.

## What the detector does

`app/detectors.py` (`find_ssns`) matches the dashed form `AAA-GG-SSSS` with ASCII digits only and
rejects the invalid numbers above. It also refuses digits glued to the number (`1123-45-6789`,
`123-45-67890`, `123-45-6789-1`), so longer numbers such as phone or card numbers are not cut into
false SSNs. Undashed (`123456789`) or space-separated forms are not matched, to keep false
positives low.

## What it cannot know

The detector checks the format and the rules above only. It cannot know whether a number was
actually issued, to whom it belongs, or whether it is a well-known example number. A valid-looking
number is treated as sensitive; that is the safe choice for a data loss prevention gate.
