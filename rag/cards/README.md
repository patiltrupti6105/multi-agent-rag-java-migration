# Java migration rule cards

Store one independently reviewed migration rule per YAML file named
`rc-NNN.yaml`. Use `_template.yaml` for every new card. Keep a rule card atomic
so its symptom, cause, fix, example, pitfalls, and sources stay together.

Cards `rc-001` through `rc-025` link to official Java or Maven sources. Their
advice is intentionally conditional: verify the project's actual packages,
POM, toolchains, plugin versions, and runtime before applying a change. The
cards do not prescribe unverified dependency coordinates or a universal
Surefire version threshold.

Before a card is used by the retrieval index, verify each technical claim and
source URL against an authoritative document. `UNVERIFIED` text is a research
note, not a ready-to-retrieve migration instruction. Record only facts
actually checked; do not infer an artifact version from another card.

## Current card inventory

- `rc-001`: JAXB removal from JDK 11; migration guidance avoids prescribing
  project-specific dependency coordinates.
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
- `rc-012`: Java version-string format changes.
- `rc-013`: JDK/JRE runtime image layout and the missing separate JRE in JDK 11+.
- `rc-014`: class loader implementation changes in JDK 9+.
- `rc-015`: removal of `rt.jar`/`tools.jar` and JRT resource URLs.
- `rc-016`: removal of the extension mechanism.
- `rc-017`: removal of endorsed standards override configuration.
- `rc-018`: Java deployment technologies removed in JDK 11.
- `rc-019`: removal of launch-time JRE version selection.
- `rc-020`: underscore-only identifiers becoming illegal in JDK 9.
- `rc-021`: regular-expression nested character-class behavior change.
- `rc-022`: Security Manager deprecation for removal in JDK 17.
- `rc-023`: G1 becoming the default garbage collector in JDK 9.
- `rc-024`: removed garbage-collector combinations and options.
- `rc-025`: unified garbage-collection logging changes.
