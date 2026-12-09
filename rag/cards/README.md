# Java migration rule cards

Store one independently reviewed migration rule per YAML file named
`rc-NNN.yaml`. Use `_template.yaml` for every new card. Keep a rule card atomic
so its symptom, cause, fix, example, pitfalls, and sources stay together.

Cards `rc-002` through `rc-011` use the official Java and Maven sources linked
in each card. Their advice is intentionally conditional: verify the project's
actual packages, POM, toolchains, plugin versions, and runtime before applying
a change. The cards do not prescribe unverified dependency coordinates or a
universal Surefire version threshold.

Before a card is used by the retrieval index, verify each technical claim and
source URL against an authoritative document. `UNVERIFIED` text is a research
note, not a ready-to-retrieve migration instruction. Record only facts
actually checked; do not infer an artifact version from another card.

## Current card inventory

- `rc-001`: JAXB removal from JDK 11; dependency coordinates remain marked
  unverified in that original card.
- `rc-002`: JAX-WS/SAAJ/CORBA and related Java EE module removals.
- `rc-003`: strong encapsulation of JDK internals in JDK 17.
- `rc-004`: obsolete `--illegal-access` launcher option in JDK 17.
- `rc-005`: explicit Java target with Maven Compiler Plugin `release`.
- `rc-006`: verify and record the JVM used by Surefire tests.
- `rc-007`: Nashorn JavaScript engine and `jjs` removal in JDK 15.
- `rc-008`: Pack200 tools and APIs removed in JDK 14.
- `rc-009`: CMS garbage collector removal in JDK 14.
- `rc-010`: `jdeps` analysis for static references to internal JDK APIs.
- `rc-011`: CLDR locale data becoming the default in JDK 9.
