# Java migration rule cards

Store one independently reviewed migration rule per YAML file named
`rc-NNN.yaml`. Use `_template.yaml` for every new card. Keep a rule card atomic
so its symptom, cause, fix, example, pitfalls, and sources stay together.

Before a card is used by the future retrieval index, verify each technical
claim and source URL against an authoritative document. `UNVERIFIED` text is a
research note, not a ready-to-retrieve migration instruction. Record only
facts actually checked; do not infer an artifact version from another card.

Suggested topics from the project blueprint include removed Java EE/CORBA
modules, strong encapsulation, internal JDK APIs, bytecode-tool compatibility,
older Maven compiler/Surefire plugins, and deprecated or removed APIs. These
are topic prompts only; no additional cards have been asserted here.
