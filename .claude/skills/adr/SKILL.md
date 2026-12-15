---
name: adr
description: Record an architecture or design decision as an ADR (Architecture Decision Record) in docs/decisions/. Use when a significant technical choice is made, revisited or reversed — compute platform, OS, frameworks (e.g. ROS 2 or not), languages, the Pi⇄ESP32 protocol format, power architecture, how work is split between the Pi, the ESP32 and the server — or when the user asks to write down a decision or to explain why something was chosen.
---

# Recording a decision (ADR)

1. Decide where it belongs: a decision that spans the project's repositories (a protocol between them, identity, languages) goes to ai-platform's `docs/decisions/`, with its own `adr` checklist (ai-platform ADR-0001). The robot's own decisions come here.
2. Read `docs/decisions/README.md` to get the next number and check for related ADRs.
3. Copy `docs/decisions/0000-template.md` to `docs/decisions/NNNN-short-title.md` (four digits, kebab-case).
4. Fill in Context → Decision → Alternatives considered (with why each was rejected) → Consequences (positive and negative) → References. Keep it short; include numbers and sources where available.
5. Status: `Proposed` while under discussion, `Accepted` only once the people responsible for the decision have explicitly agreed. Never accept a decision on your own. The Status line says only that, who agreed and when, and later whether the ADR is superseded: any other change goes in the lines of step 6.
6. **Never rewrite an accepted ADR's text.** A later change takes one of three forms, each recorded in the ADR's header and named in its row in `docs/decisions/README.md`. Each repository marks only its own ADRs: when an ADR of ai-platform amends or supersedes one here, this one gains its `Amended by:` line or its `Superseded by` status here, and the ai-platform ADR names this one there, as that repository's rule says: each by a pull request in its own repository.
   - **Superseded:** a decision changed or reversed, wholly or in part, takes a new ADR, whose `Supersedes:` line names the old one, and which of its decisions when not all. The old one's status becomes `Superseded by NNNN`, or names the part, as ADR-0008's does: `Accepted; point 3, the binary audio frames, superseded by 0009`.
   - **Amended by a new ADR:** a new decision that adds to one that still stands, such as a case that it left open or an exception to one of its rules, or that changes some of its details, without replacing it. The new ADR has an `Amends:` line that names the older one and what changes there, and the older one gains an `Amended by:` line that says the same, as ADR-0018 amends ADR-0012 and ADR-0013. adr-tools links the two alike, with `adr new -l "5:Amends:Amended by"`.
   - **Revised:** a detail of a decision that stands changes, with no new decision: a value or a rule that it quotes from a protocol's new minor, or a refinement accepted after a review. The ADR gains a dated note in its `Revised:` line, `YYYY-MM-DD, for <the version or the review>: what changes`, and the dev log's entry of that date says more. The text that the note changes stays as it was. More than a detail is a new decision, which takes a new ADR.

   A link whose target has moved may be pointed at its new place, which changes nothing that the ADR says. A `Proposed` ADR is simply edited.
7. Add a row to the table in `docs/decisions/README.md`, and change the row of each ADR that the new one amends or supersedes.
8. Commit with the scope `docs`, e.g. `docs(decisions): add ADR-0004 on ROS 2`.
